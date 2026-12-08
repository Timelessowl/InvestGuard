"""Important organisations from the ministry list: CSV parsing, name keys, atomic import, marks for cards and events.

The list is confidential. Names and INNs never go to logs, error messages, product analytics, the assistant, the AI
pipeline or the CSV export: errors carry a line number and a reason, logs carry counters only."""
import codecs
import csv
import hashlib
import io
import logging
import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import delete, func, insert, select, text
from sqlalchemy.exc import SQLAlchemyError

from .common import TZ
from .database import ROOT, CandidateRecord, EventRecord, EventTypeRecord, WatchlistImportRecord, WatchlistOrgRecord
from .focus import valid_inn

log = logging.getLogger(__name__)
LOCK_ID = 1847305
MAX_BYTES = 2 * 1024 * 1024
MAX_REJECTED = 200
HEADER_SEARCH_ROWS = 10
EVENT_DAYS = 90
RECENT_EVENTS = 5
DELIMITERS = (';', '\t', ',')
DELIMITER_NAMES = {';': 'semicolon', '\t': 'tab', ',': 'comma'}
NAME_HEADERS = ('наименование организации', 'наименование', 'организация', 'название организации', 'название')
NUMBER_HEADERS = ('№', '№ п/п', 'n', 'n п/п', 'no', 'номер')
# Latin letters that look like Cyrillic ones ("OOO", "AO" typed in Latin), compared after lower().
LOOKALIKES = str.maketrans('aceopxykmthb', 'асеорхукмтнв')
LEGAL_FORMS = (
    'общество с ограниченной ответственностью', 'публичное акционерное общество', 'непубличное акционерное общество',
    'открытое акционерное общество', 'закрытое акционерное общество', 'акционерное общество',
    'федеральное государственное унитарное предприятие', 'государственное унитарное предприятие',
    'муниципальное унитарное предприятие', 'индивидуальный предприниматель', 'производственный кооператив',
    'ооо', 'пао', 'нао', 'оао', 'зао', 'ао', 'фгуп', 'гуп', 'муп', 'ип', 'пк', 'тоо')
LEGAL = '(?:' + '|'.join(re.escape(f) for f in LEGAL_FORMS) + ')'
LEGAL_RE = re.compile(r'(?<!\w)' + LEGAL + r'(?!\w)')
LEADING_LEGAL_RE = re.compile(r'^(?:' + LEGAL + r'(?: |$))+')
TRAILING_LEGAL_RE = re.compile(r'(?:(?:^| )' + LEGAL + r')+$')
# Brackets that start with a legal form name the parent company: «АО «Х» (ПАО «Y»)», also unclosed.
PARENT_RE = re.compile(r'\(\s*' + LEGAL + r'(?!\w)[^()]*(?:\)|$)')
BRANCH_RE = re.compile(r'(?<!\w)филиал\w*')
# «» and „ always open; straight and English quotes open at the start of a word and close after it.
OPENING_QUOTES, CLOSING_QUOTES, EITHER_QUOTES = '«„', '»', '"“”'
INVISIBLE_RE = re.compile(r'[\u200b\u200c\u200d\u2060\ufeff]')
LIST_NO_RE = re.compile(r'[0-9]+')  # ASCII digits: «5¹» and «①» pass str.isdigit(), but not int()


class WatchlistError(ValueError):
    """The whole file is not accepted; the message has no cell values."""


class RowError(ValueError):
    pass


@dataclass
class Org:
    inn: str
    name: str
    section: str | None
    list_no: str | None
    name_key: str
    line: int


@dataclass
class Parsed:
    orgs: list = field(default_factory=list)
    rejected: list = field(default_factory=list)  # (line, reason)
    total: int = 0
    encoding: str = 'utf-8'
    delimiter: str = ';'


def digest(data):
    return hashlib.sha256(data).hexdigest()


def clean(value, limit=500):
    value = INVISIBLE_RE.sub('', str(value or '')).replace('\xa0', ' ')
    return ' '.join(value.split())[:limit]


def header_key(value):
    return clean(value, 200).lower().replace('ё', 'е')


def decode(data):
    """(text, encoding): UTF-8 with or without BOM, UTF-16 with BOM (Excel «Unicode text»), otherwise Windows-1251."""
    if data.startswith(b'PK\x03\x04') or data.startswith(b'\xd0\xcf\x11\xe0'):
        raise WatchlistError('Это файл Excel, а не CSV: сохраните его как «CSV (разделитель — точка с запятой)».')
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        try:
            content = data.decode('utf-16')
        except UnicodeDecodeError:
            raise WatchlistError('Файл не читается как UTF-16: сохраните его как CSV в UTF-8.') from None
        if '\x00' in content:  # PostgreSQL text cannot hold NUL
            raise WatchlistError('Файл не похож на текстовый CSV.')
        return content, 'utf-16'
    if b'\x00' in data:
        raise WatchlistError('Файл не похож на текстовый CSV.')
    try:
        return data.decode('utf-8-sig'), 'utf-8'
    except UnicodeDecodeError:
        pass
    try:
        return data.decode('cp1251'), 'cp1251'
    except UnicodeDecodeError:
        raise WatchlistError('Не удалось прочитать файл: ожидается CSV в UTF-8 или Windows-1251.') from None


@dataclass
class Columns:
    inn: int
    name: int | None
    section: int | None
    number: int | None


def columns_of(row):
    """Column indexes by header names; None when the row is not the header (no INN column)."""
    keys = [header_key(cell) for cell in row]

    def find(names, prefix=None):
        for name in names:
            if name in keys:
                return keys.index(name)
        return next((i for i, key in enumerate(keys) if prefix and re.match(prefix, key)), None)
    inn = find(('инн',), r'инн(\s|$)')
    if inn is None:
        return None
    return Columns(inn=inn, name=find(NAME_HEADERS, r'(наименование|организация)\b'), section=find(('раздел',), r'раздел\b'),
                   number=find(NUMBER_HEADERS))


def locate_header(content, header_of):
    """(delimiter, header record index, columns): the first delimiter whose leading records hold a row that header_of()
    recognises (returns not None); None when there is no such row. Shared with other CSV uploads (app/imports.py)."""
    for delimiter in DELIMITERS:
        reader = csv.reader(io.StringIO(content, newline=''), delimiter=delimiter)
        try:
            for index, row in enumerate(reader):
                if index >= HEADER_SEARCH_ROWS:
                    break
                columns = header_of(row)
                if columns is not None and len(row) > 1:
                    return delimiter, index, columns
        except csv.Error:
            continue
    return None


def find_header(content):
    """(delimiter, header record index, columns): the first delimiter whose leading records contain the INN header."""
    found = locate_header(content, columns_of)
    if found is None:
        raise WatchlistError('Не найден заголовок с колонкой «ИНН». Ожидается CSV с колонками «№;Раздел;Наименование организации;ИНН», '
                             'разделитель «;», «,» или табуляция.')
    return found


def cell(cells, position, limit=500):
    return cells[position][:limit] if position is not None and position < len(cells) else ''


def inn_value(raw):
    """INN from a cell as Excel may have saved it; RowError with a reason otherwise. The value never goes to the reason."""
    # Before spaces go: two INNs split by a space or a line break would otherwise merge into one long number.
    if len(re.findall(r'(?<![0-9])[0-9]{10,12}(?![0-9])', raw)) > 1:
        raise RowError('несколько ИНН в одной ячейке: разнесите их по отдельным строкам')
    value = raw.strip().lstrip("'").replace(' ', '')
    if not value:
        raise RowError('нет ИНН')
    if re.fullmatch(r'[0-9]+\.0+', value):
        value = value.split('.')[0]  # a numeric cell saved by Excel with a trailing .0
    if re.fullmatch(r'[0-9]+([.,][0-9]+)?[eE]\+?[0-9]+', value):
        raise RowError('ИНН в экспоненциальной записи: сохраните колонку ИНН в Excel как текст')
    if not re.fullmatch(r'[0-9]+', value):
        raise RowError('ИНН должен состоять только из цифр')
    if len(value) not in (10, 12):
        raise RowError('ИНН должен состоять из 10 или 12 цифр (если Excel убрал ведущий ноль, сохраните колонку как текст)')
    if not value.strip('0'):
        raise RowError('ИНН из одних нулей')  # a placeholder: the checksum of zeros is valid
    if not valid_inn(value):
        raise RowError('не сходится контрольная сумма ИНН')
    return value


def parse(data):
    """Parsed list from CSV bytes. Rows are matched by header names, not positions. Empty rows and caption rows
    (a single text cell) are skipped; a caption sets the section of the rows below it. A row without a section or
    a name continues the previous row (merged cells in Excel). A repeated INN keeps its first row. Line numbers are
    Excel row numbers: records are counted, so a line break inside a cell does not shift them."""
    content, encoding = decode(data)
    delimiter, header_index, columns = find_header(content)
    if columns.name is None:
        raise WatchlistError('Не найдена колонка с наименованием: «Наименование организации», «Наименование» или «Организация».')
    result = Parsed(encoding=encoding, delimiter=DELIMITER_NAMES[delimiter])
    reader = csv.reader(io.StringIO(content, newline=''), delimiter=delimiter)
    seen, section, previous = {}, None, None  # previous: (name, number) of the last row with a name
    try:
        for index, row in enumerate(reader):
            if index <= header_index:
                continue
            line = index + 1
            cells = [clean(value) for value in row]
            raw_inn, name, number = (cell(cells, columns.inn), cell(cells, columns.name), cell(cells, columns.number, 20))
            if not raw_inn and not name:
                texts = [value for value in cells if value and not re.fullmatch(r'[0-9.\s]+', value)]
                if cell(cells, columns.section, 200) or len(texts) == 1:
                    section = cell(cells, columns.section, 200) or texts[0][:200]
                continue
            section = cell(cells, columns.section, 200) or section
            if not name and previous is not None and (not number or number == previous[1]):
                name, number = previous[0], number or previous[1]
            if name:
                previous = (name, number)
            result.total += 1
            try:
                inn = inn_value(raw_inn)
                if not name:
                    raise RowError('нет наименования организации')
                if inn in seen:
                    raise RowError(f'ИНН повторяет строку {seen[inn]}')
            except RowError as error:
                result.rejected.append((line, str(error)))
                continue
            seen[inn] = line
            result.orgs.append(Org(inn=inn, name=name, section=section, list_no=number or None, name_key=name_key(name), line=line))
    except csv.Error as error:
        raise WatchlistError(f'Файл не разбирается как CSV около строки {reader.line_num}: проверьте кавычки.') from error
    if not result.orgs:
        reasons = '; '.join(f'строка {line}: {reason}' for line, reason in result.rejected[:3])
        raise WatchlistError('В файле нет ни одной организации с верным ИНН, список не изменён' + (f' ({reasons}).' if reasons else '.'))
    return result


def drop_parent(value):
    """Brackets that start with a legal form, the parent company: «АО «Х» (ПАО «Y»)». Other brackets stay, since
    «МУП «Водоканал» (г. Тестовск)» and «МУП «Водоканал» (г. Примерный)» are different organisations."""
    while True:
        shorter = PARENT_RE.sub(' ', value)
        if shorter == value:
            return value
        value = shorter


def quoted_pieces(value):
    """[(text, in quotes)]: the firm name in quotes and the text around it; «» and „“ may nest."""
    pieces, current, depth, opened = [], '', 0, False
    for position, char in enumerate(value):
        before = value[position - 1] if position else ' '
        if char in OPENING_QUOTES or (char in EITHER_QUOTES and (before.isspace() or before == '(' or opened)):
            opening = True
        elif char in CLOSING_QUOTES or char in EITHER_QUOTES:
            opening = False
        else:
            current += char
            opened = False
            continue
        pieces.append((current, depth > 0))
        current, opened = '', opening
        depth = depth + 1 if opening else max(depth - 1, 0)
    pieces.append((current, depth > 0))
    return pieces


def words(value):
    return ' '.join(re.sub(r'[\W_]+', ' ', value).split())


def plain_key(value):
    """Legal forms go outside quotes only, so «ООО «ПК Тест»» keeps «пк»; a name without quotes loses them at its edges."""
    pieces = quoted_pieces(value)
    if any(quoted for _, quoted in pieces):
        return words(' '.join(text if quoted else LEGAL_RE.sub(' ', text) for text, quoted in pieces))
    return TRAILING_LEGAL_RE.sub('', LEADING_LEGAL_RE.sub('', words(value))).strip()


def name_key(name):
    """Normalised company name for exact matching: case, ё, Latin look-alike letters, quotes, legal forms outside
    quotes, the parent company in brackets and extra spaces do not matter. A branch with its own name is keyed by that
    name together with its parent («Филиал «Z» АО «W»» → филиал z w), so it never matches a company called «Z»;
    a branch without its own name is keyed by its parent («Свердловский филиал ПАО «W»» → w). No fuzzy matching:
    equal keys or nothing."""
    value = INVISIBLE_RE.sub('', name or '').lower().replace('ё', 'е').translate(LOOKALIKES).replace('\xa0', ' ')
    value = drop_parent(value)
    branch = BRANCH_RE.search(value)
    if branch:
        rest = value[branch.end():]
        if re.match(r'\s*[' + OPENING_QUOTES + EITHER_QUOTES + ']', rest):
            own = plain_key(rest)
            return f'филиал {own}'[:500] if own else ''
        parent = LEGAL_RE.search(rest)
        value = rest[parent.start():] if parent else rest
    return plain_key(value)[:500]


def lock(db):
    db.execute(text('SELECT pg_advisory_xact_lock(:id)'), {'id': LOCK_ID})


def journal(db, source, total=0, accepted=0, rejected=0, sha=None):
    record = WatchlistImportRecord(imported_at=datetime.now(timezone.utc), source=source, rows_total=total, rows_accepted=accepted,
                                   rows_rejected=rejected, sha256=sha)
    db.add(record)
    db.flush()
    return record


def import_csv(db, data, source='upload', parsed=None):
    """Replaces the whole list in one transaction and records the import; returns the report. Commits."""
    parsed = parsed or parse(data)
    lock(db)
    previous = db.scalar(select(func.count()).select_from(WatchlistOrgRecord))
    db.execute(delete(WatchlistOrgRecord))
    db.execute(insert(WatchlistOrgRecord), [{'inn': o.inn, 'name': o.name, 'section': o.section, 'list_no': o.list_no,
                                              'name_key': o.name_key} for o in parsed.orgs])
    record = journal(db, source, parsed.total, len(parsed.orgs), len(parsed.rejected), digest(data))
    db.commit()
    return {'rowsTotal': parsed.total, 'rowsAccepted': len(parsed.orgs), 'rowsRejected': len(parsed.rejected),
            'organisations': len({organisation(o) for o in parsed.orgs}),
            'rejected': [{'line': line, 'reason': reason} for line, reason in parsed.rejected[:MAX_REJECTED]],
            'sections': len({o.section for o in parsed.orgs if o.section}), 'previous': previous, 'encoding': parsed.encoding,
            'delimiter': parsed.delimiter, 'importedAt': record.imported_at.isoformat()}


def clear(db):
    lock(db)
    removed = db.execute(delete(WatchlistOrgRecord)).rowcount
    journal(db, 'clear')
    db.commit()
    return {'removed': removed}


# Per process: the file digest that was rejected and the last problem reported, so a tick does not repeat warnings.
_file_state = {}


def repository_root():
    """Git work tree around the backend, or the backend folder itself in a container."""
    for folder in (ROOT, *ROOT.parents):
        if (folder / '.git').exists():
            return folder
    return ROOT


def warn_once(path, problem, *args):
    if _file_state.get(path, {}).get('problem') != problem:
        log.warning(problem, *args)
    _file_state[path] = {**_file_state.get(path, {}), 'problem': problem}


def sync_file(sessions, path=None):
    """Re-reads WATCHLIST_PATH when its sha256 differs from the last import from the file. An upload or a clear in the
    interface stays until the file changes. Never raises; logs counters and reasons only, not the path or content."""
    path = (path if path is not None else os.environ.get('WATCHLIST_PATH', '')).strip()
    if not path:
        return None
    try:
        file = Path(path).expanduser().resolve()
        if file.is_relative_to(repository_root()):
            warn_once(path, 'WATCHLIST_PATH points inside the repository: move the list outside it, the file is not read')
            return None
        if not file.is_file():
            warn_once(path, 'WATCHLIST_PATH is set, but the file is missing: the important organisations list is not updated')
            return None
        if file.stat().st_size > MAX_BYTES:
            warn_once(path, 'Watchlist file is larger than %s bytes: not read', MAX_BYTES)
            return None
        data = file.read_bytes()
        sha = digest(data)
        if _file_state.get(path, {}).get('rejected') == sha:
            return None
        with sessions() as db:
            lock(db)
            last = db.scalar(select(WatchlistImportRecord.sha256).where(WatchlistImportRecord.source == 'file')
                             .order_by(WatchlistImportRecord.id.desc()).limit(1))
            if last == sha:
                db.rollback()
                _file_state[path] = {}
                return None
            try:
                parsed = parse(data)
            except WatchlistError as error:
                db.rollback()
                _file_state[path] = {'rejected': sha}
                log.warning('Watchlist file rejected: %s', error)
                return None
            report = import_csv(db, data, 'file', parsed)
        _file_state[path] = {}
        log.info('Watchlist loaded from file: %s accepted, %s rejected, %s before', report['rowsAccepted'], report['rowsRejected'],
                 report['previous'])
        return report
    except Exception as error:  # noqa: BLE001 - a broken list must not stop the API or the worker; type only, no values
        warn_once(path, 'Watchlist file sync failed: %s', type(error).__name__)
        return None


def organisation(row):
    """Who a list row belongs to: one number in a section may cover several INNs of one organisation; a row without
    a number is an organisation of its own name."""
    if row.list_no:
        return ('no', row.section or '', row.list_no)
    return ('name', row.section or '', ' '.join(row.name.lower().split()))


def index(db):
    """(by INN, by name key) over the list in list order. A name key shared by different organisations matches
    nothing: the name alone cannot tell which of them a card is about."""
    rows = db.execute(select(WatchlistOrgRecord.inn, WatchlistOrgRecord.name, WatchlistOrgRecord.section, WatchlistOrgRecord.list_no,
                             WatchlistOrgRecord.name_key)).all()
    rows.sort(key=order)
    by_inn, by_key = {}, {}
    for row in rows:
        by_inn[row.inn] = row
        if row.name_key:
            by_key.setdefault(row.name_key, []).append(row)
    return by_inn, {key: group for key, group in by_key.items() if len({organisation(row) for row in group}) == 1}


def order(row):
    number = LIST_NO_RE.match(row.list_no or '')
    return (int(number.group()) if number else 10 ** 9, row.list_no or '', row.name.lower(), row.inn)


def match(inn, company, by_inn, by_key):
    """(orgs, 'inn' | 'name'): by the card's INN; by name only for cards without an INN, since a different INN means
    a different legal entity with the same name. Several orgs by name are INNs of one organisation."""
    if inn:
        return ([by_inn[inn]], 'inn') if inn in by_inn else ([], None)
    orgs = by_key.get(name_key(company)) if company else None
    return (orgs, 'name') if orgs else ([], None)


def annotate(db, payloads):
    """Cards for the API with the optional `watchlist` mark; the stored payload is not touched. A broken list costs
    the marks, not the cards: the queue keeps working."""
    try:
        by_inn, by_key = index(db)
        found = [match(p.get('inn'), p.get('company'), by_inn, by_key) if by_inn else ([], None) for p in payloads]
    except SQLAlchemyError:
        raise
    except Exception as error:  # noqa: BLE001 - type only: a message or a traceback may carry list values
        log.warning('Watchlist marks skipped: %s', type(error).__name__)
        found = [([], None)] * len(payloads)
    return [{**payload, 'watchlist': {'name': orgs[0].name, 'section': orgs[0].section, 'match': kind} if orgs else None}
            for payload, (orgs, kind) in zip(payloads, found)]


def listed_inns(db, inns):
    inns = {inn for inn in inns if inn}
    if not inns:
        return set()
    return set(db.scalars(select(WatchlistOrgRecord.inn).where(WatchlistOrgRecord.inn.in_(inns))))


def iso(value):
    return value.isoformat() if value else None


def overview(db):
    """Everything known about the listed organisations, in a fixed number of queries whatever the list size."""
    from .vacancies import SIGNAL_SOURCE
    by_inn, by_key = index(db)
    inns = list(by_inn)
    titles = dict(db.execute(select(EventTypeRecord.code, EventTypeRecord.title)).all())
    vacancies, signals, recent, totals, last = {}, {}, {}, {}, {}
    if inns:
        vacancies = dict(db.execute(text(
            'SELECT v.inn, count(*) FROM vacancy_employers v JOIN vacancy_details d ON d.employer_key = v.employer_key '
            'WHERE v.inn = ANY(:inns) AND d.closed_at IS NULL AND d.duplicate_of IS NULL GROUP BY v.inn'), {'inns': inns}).all())
        for event in db.scalars(select(EventRecord).where(EventRecord.source_id == SIGNAL_SOURCE, EventRecord.inn.in_(inns),
                                                          EventRecord.status.is_distinct_from('ended'))
                                .order_by(EventRecord.event_date.desc().nulls_last(), EventRecord.id.desc())):
            signals.setdefault(event.inn, []).append(brief(event, titles))
        since = datetime.now(TZ).date() - timedelta(days=EVENT_DAYS)
        # Vacancies and hiring signals have their own columns; the rest are other events of the last 90 days.
        rows = db.execute(text(
            'SELECT * FROM (SELECT e.id, e.inn, e.source_id, e.event_type, e.title, e.municipality, e.event_date, '
            'row_number() OVER (PARTITION BY e.inn ORDER BY e.event_date DESC NULLS LAST, e.id DESC) AS position, '
            'count(*) OVER (PARTITION BY e.inn) AS total FROM source_events e '
            'WHERE e.inn = ANY(:inns) AND e.source_id <> :signals AND e.duplicate_of IS NULL '
            'AND NOT EXISTS (SELECT 1 FROM vacancy_details d WHERE d.event_id = e.id) '
            "AND coalesce(e.event_date, (e.collected_at AT TIME ZONE 'Asia/Yekaterinburg')::date) >= :since) recent "
            'WHERE position <= :limit'), {'inns': inns, 'signals': SIGNAL_SOURCE, 'since': since, 'limit': RECENT_EVENTS})
        for row in rows:
            totals[row.inn] = row.total
            recent.setdefault(row.inn, []).append({**brief(row, titles), 'sourceId': row.source_id})
        last = dict(db.execute(text(
            "SELECT inn, max(coalesce(event_date, (collected_at AT TIME ZONE 'Asia/Yekaterinburg')::date)) FROM source_events "
            'WHERE inn = ANY(:inns) GROUP BY inn'), {'inns': inns}).all())
    cards = {}
    if inns:
        statement = select(CandidateRecord.number, CandidateRecord.payload['company'].astext, CandidateRecord.payload['status'].astext,
                           CandidateRecord.inn_key).where(CandidateRecord.merged_into.is_(None)).order_by(CandidateRecord.number)
        for number, company, status, inn in db.execute(statement):
            orgs, kind = match(inn, company, by_inn, by_key)
            for org in orgs:
                cards.setdefault(org.inn, []).append({'id': f'INV-{number:04d}', 'company': company or '', 'status': status or 'new',
                                                      'match': kind})
    items, ids = [], {}
    for org in by_inn.values():
        items.append({'inn': org.inn, 'orgId': ids.setdefault(organisation(org), len(ids) + 1), 'name': org.name, 'section': org.section,
                      'listNo': org.list_no, 'activeVacancies': vacancies.get(org.inn, 0), 'signals': signals.get(org.inn, []),
                      'events90d': totals.get(org.inn, 0), 'recentEvents': recent.get(org.inn, []), 'cards': cards.get(org.inn, []),
                      'lastEventDate': iso(last.get(org.inn))})

    def organisations(field=None):
        # One row per INN, counters per organisation: two INNs of one organisation and its card count once.
        return len({i['orgId'] for i in items if field is None or i[field]})
    summary = {'total': organisations(), 'inns': len(items), 'withVacancies': organisations('activeVacancies'),
               'withSignals': organisations('signals'), 'withEvents': organisations('events90d'), 'withCards': organisations('cards')}
    sections = sorted({i['section'] for i in items if i['section']}, key=str.lower)
    return {'items': items, 'summary': summary, 'sections': sections, 'eventDays': EVENT_DAYS, 'lastImport': last_import(db)}


def brief(event, titles):
    return {'id': event.id, 'type': event.event_type, 'typeTitle': titles.get(event.event_type, event.event_type), 'title': event.title,
            'municipality': event.municipality, 'eventDate': iso(event.event_date)}


def last_import(db):
    record = db.scalar(select(WatchlistImportRecord).order_by(WatchlistImportRecord.id.desc()).limit(1))
    if record is None:
        return None
    return {'importedAt': record.imported_at.isoformat(), 'source': record.source, 'rowsTotal': record.rows_total,
            'rowsAccepted': record.rows_accepted, 'rowsRejected': record.rows_rejected}
