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
LEGAL_RE = re.compile(r'(?<!\w)(' + '|'.join(re.escape(f) for f in LEGAL_FORMS) + r')(?!\w)')
BRANCH_RE = re.compile(r'(?<!\w)филиал\w*')
OWN_NAME_RE = re.compile(r'\s*[«"“„]\s*(.+?)\s*[»"”“]')
INVISIBLE_RE = re.compile(r'[\u200b\u200c\u200d\u2060\ufeff]')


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
            return data.decode('utf-16'), 'utf-16'
        except UnicodeDecodeError:
            raise WatchlistError('Файл не читается как UTF-16: сохраните его как CSV в UTF-8.') from None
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


def find_header(content):
    """(delimiter, header record index, columns): the first delimiter whose leading records contain the INN header."""
    for delimiter in DELIMITERS:
        reader = csv.reader(io.StringIO(content, newline=''), delimiter=delimiter)
        try:
            for index, row in enumerate(reader):
                if index >= HEADER_SEARCH_ROWS:
                    break
                columns = columns_of(row)
                if columns is not None and len(row) > 1:
                    return delimiter, index, columns
        except csv.Error:
            continue
    raise WatchlistError('Не найден заголовок с колонкой «ИНН». Ожидается CSV с колонками «№;Раздел;Наименование организации;ИНН», '
                         'разделитель «;», «,» или табуляция.')


def cell(cells, position, limit=500):
    return cells[position][:limit] if position is not None and position < len(cells) else ''


def inn_value(raw):
    """INN from a cell as Excel may have saved it; RowError with a reason otherwise. The value never goes to the reason."""
    value = raw.strip().lstrip("'").replace(' ', '')
    if not value:
        raise RowError('нет ИНН')
    if re.fullmatch(r'[0-9]+\.0+', value):
        value = value.split('.')[0]  # a numeric cell saved by Excel with a trailing .0
    if re.fullmatch(r'[0-9]+([.,][0-9]+)?[eE]\+?[0-9]+', value):
        raise RowError('ИНН в экспоненциальной записи: сохраните колонку ИНН в Excel как текст')
    if not re.fullmatch(r'[0-9]+', value):
        if len(re.findall(r'[0-9]{10,12}', value)) > 1:
            raise RowError('несколько ИНН в одной ячейке: разнесите их по отдельным строкам')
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
    a name continues the previous row (merged cells in Excel). A repeated INN keeps its first row."""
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
            line = reader.line_num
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


def drop_parentheses(value):
    """Text in brackets, usually the parent company: «АО «Х» (ПАО «Y»)»."""
    while True:
        shorter = re.sub(r'\([^()]*\)', ' ', value)
        if shorter == value:
            return re.sub(r'\([^)]*$', ' ', value)
        value = shorter


def name_key(name):
    """Normalised company name for exact matching: case, ё, Latin look-alike letters, quotes, legal forms, text in
    brackets and extra spaces do not matter. A branch is keyed by its own quoted name («Филиал «Z» АО «W»» → z),
    otherwise by its parent («Свердловский филиал ПАО «W»» → w). No fuzzy matching: equal keys or nothing."""
    value = INVISIBLE_RE.sub('', name or '').lower().replace('ё', 'е').translate(LOOKALIKES).replace('\xa0', ' ')
    value = drop_parentheses(value)
    branch = BRANCH_RE.search(value)
    if branch:
        rest = value[branch.end():]
        own = OWN_NAME_RE.match(rest)
        if own:
            value = own.group(1)
        else:
            parent = LEGAL_RE.search(rest)
            value = rest[parent.start():] if parent else rest
    value = re.sub(r'[«»"\'“”„‘’`]', ' ', value)
    value = LEGAL_RE.sub(' ', value)
    value = re.sub(r'[\W_]+', ' ', value)
    return ' '.join(value.split())[:500]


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


def index(db):
    """(by INN, by name key) over the list; a key shared by several INNs points to the first of them."""
    rows = db.execute(select(WatchlistOrgRecord.inn, WatchlistOrgRecord.name, WatchlistOrgRecord.section, WatchlistOrgRecord.list_no,
                             WatchlistOrgRecord.name_key)).all()
    rows.sort(key=order)
    by_inn, by_key = {}, {}
    for row in rows:
        by_inn[row.inn] = row
        if row.name_key:
            by_key.setdefault(row.name_key, []).append(row)
    return by_inn, by_key


def order(row):
    number = row.list_no or ''
    return (int(number) if number.isdigit() else 10 ** 9, number, row.name.lower(), row.inn)


def match(inn, company, by_inn, by_key):
    """(orgs, 'inn' | 'name'): by the card's INN; by name only for cards without an INN, since a different INN means
    a different legal entity with the same name."""
    if inn:
        return ([by_inn[inn]], 'inn') if inn in by_inn else ([], None)
    orgs = by_key.get(name_key(company)) if company else None
    return (orgs, 'name') if orgs else ([], None)


def annotate(db, payloads):
    """Cards for the API with the optional `watchlist` mark; the stored payload is not touched."""
    by_inn, by_key = index(db)
    result = []
    for payload in payloads:
        orgs, kind = match(payload.get('inn'), payload.get('company'), by_inn, by_key) if by_inn else ([], None)
        mark = {'name': orgs[0].name, 'section': orgs[0].section, 'match': kind} if orgs else None
        result.append({**payload, 'watchlist': mark})
    return result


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
                           CandidateRecord.inn_key).order_by(CandidateRecord.number)
        for number, company, status, inn in db.execute(statement):
            orgs, kind = match(inn, company, by_inn, by_key)
            for org in orgs:
                cards.setdefault(org.inn, []).append({'id': f'INV-{number:04d}', 'company': company or '', 'status': status or 'new',
                                                      'match': kind})
    items = []
    for org in by_inn.values():
        items.append({'inn': org.inn, 'name': org.name, 'section': org.section, 'listNo': org.list_no,
                      'activeVacancies': vacancies.get(org.inn, 0), 'signals': signals.get(org.inn, []),
                      'events90d': totals.get(org.inn, 0), 'recentEvents': recent.get(org.inn, []), 'cards': cards.get(org.inn, []),
                      'lastEventDate': iso(last.get(org.inn))})
    summary = {'total': len(items), 'withVacancies': sum(1 for i in items if i['activeVacancies']),
               'withSignals': sum(1 for i in items if i['signals']), 'withEvents': sum(1 for i in items if i['events90d']),
               'withCards': sum(1 for i in items if i['cards'])}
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
