"""CSV imports from regional organisations: templates, parsing, validation by event type, staging and confirmation.

A file is parsed and checked row by row into import_batches/import_rows. Nothing reaches source_events until an
analyst confirms the batch; then the valid rows go there in one transaction as one source run, and the worker links
them to cards by the usual rules (linking.py, policies in seed/event_types.json). Reading the CSV (encodings,
delimiters, INN cells saved by Excel) is shared with the important organisations list (watchlist.py).

A template of format 'egrz' takes the open data export of the expertise register as the portal gives it: its own columns
(construction.COLUMNS), columns it does not need are skipped unread, one row is one conclusion (construction.check_row)."""
import csv
import io
import json
import logging
import math
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import unquote, urlsplit, urlunsplit
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, StringConstraints
from sqlalchemy import delete, func, insert, select, text

from . import construction, watchlist
from .common import TZ, display_date, valid_ogrn
from .database import ROOT, EventRecord, EventTypeRecord, ImportBatchRecord, ImportRowRecord, SourceRecord
from .events import content_hash, dedup_key, norm_number, sanitize, upsert_events
from .geo import canonical_municipality
from .service import Conflict, NotFound
from .sources.base import EventItem, env_int
from .sources.runner import ensure_state, finish_run, source_lock, start_run
from .vacancies.model import EMAIL_RE, municipality_from_address

log = logging.getLogger(__name__)
LOCK_NS = 1847320
CONFIG_PATH = ROOT / 'seed/import_templates.json'
EARLIEST = date(2000, 1, 1)
CADASTRAL_RE = re.compile(r'^[0-9]{2}:[0-9]{2}:[0-9]{6,7}:[0-9]+$')
# Headers that name a person or a contact: such columns are refused, not silently dropped.
PERSONAL_RE = re.compile(r'фио|ф\.\s*и\.\s*о|фамили|(^|\W)имя(\W|$)|отчеств|телефон|(^|\W)тел(\W|$)|phone|e-?mail|эл\w*\.?\s*почт|'
                         r'паспорт|снилс|рождени|контактн|surname|first.?name|last.?name|fio', re.I)
EXAMPLE_PREFIX = 'ПРИМЕР'
EXAMPLE_ERROR = 'строка-пример из шаблона: удалите её перед загрузкой'
STATUS_TEXT = {'validated': 'ждёт подтверждения', 'confirmed': 'уже загружен', 'cancelled': 'отменён', 'failed': 'не принят'}
# Applications of private persons are not loaded, and nothing but the row number and the reason is kept of them.
PERSON_INN = 'ИНН из 12 цифр без ОГРНИП: похоже на заявку физлица, такие строки не загружаются (у ИП укажите ОГРНИП)'
PERSON_NAME = ('нет ИНН и ОГРН, а в названии нет формы организации (ООО, АО, ИП, МУП…): похоже на заявку физлица, '
               'такие строки не загружаются')
PERSON_ERRORS = (PERSON_INN, PERSON_NAME)
ORG_FORM_RE = re.compile(
    r'(^|[^\w])(ооо|оао|зао|пао|нао|ао|ип|муп|гуп|фгуп|гбу|гау|гку|мбу|мау|мку|мбоу|мадоу|фгбу|фгау|фку|фбу|ано|нко|тсж|тсн|снт|'
    r'спк|пк|кфх|гк)([^\w]|$)|(^|[^\w])(обществ|товариществ|кооператив|предприяти|предпринимател|учреждени|фонд|корпораци|'
    r'ассоциаци|союз|партнерств|администраци|министерств|департамент|комитет|управлени|холдинг)')
# Contacts in free text. Phones: +7 or 8 and ten digits, a city code in brackets, a local number with dashes, digits after
# «тел.»; names: «Фамилия И. О.», «И. О. Фамилия», a full name with a patronymic, a name after «контакт», «представитель».
PHONE_RES = (
    re.compile(r'(?<![\w+])(?:\+\s*7|[78])[\s-]*\(?\d{3}\)?[\s-]*\d{3}[\s-]*\d{2}[\s-]*\d{2}(?!\d)'),
    re.compile(r'\(\d{3,5}\)[\s-]*\d{1,3}[\s-]?\d{2}[\s-]?\d{2}(?!\d)'),
    re.compile(r'(?<![\w№-])(?<!№\s)\d{1,3}-\d{2}-\d{2}(?![\w-])'),
)
PHONE_AFTER_WORD_RE = re.compile(r'(?i:(\b(?:тел|телефон\w*)\.?\s*:?\s*))\+?\d[\d\s()-]{3,}\d')
PHONE_EXTENSION_RE = re.compile(r'(\[телефон\])\s*,?\s*(?i:доб|доп)\.?\s*\d{1,6}')
NAME = r'[А-ЯЁ][а-яё]+(?:-[А-ЯЁ][а-яё]+)?'
PATRONYMIC = r'[А-ЯЁ][а-яё]+(?:вич|вна|ична|чна|оглы|кызы)'
NAME_RES = (
    re.compile(rf'\b{NAME}\s+{NAME}\s+{PATRONYMIC}\b'),
    re.compile(rf'\b{NAME}\s+{PATRONYMIC}(?:\s+{NAME})?\b'),
    re.compile(rf'\b{NAME}\s+[А-ЯЁ]\.\s?[А-ЯЁ]\.'),
    re.compile(rf'\b[А-ЯЁ]\.\s?[А-ЯЁ]\.\s?{NAME}\b'),
)
NAME_AFTER_WORD_RE = re.compile(rf'(?i:(\b(?:контакт\w*(?:\s+лиц\w*)?|представител\w*|ответственн\w*(?:\s+лиц\w*)?|исполнител\w*)\s*:?\s*))'
                                rf'(?:{NAME}|[А-ЯЁ]\.)(?:\s?(?:{NAME}|[А-ЯЁ]\.)){{0,2}}')
MARKS = ('[телефон]', '[e-mail]', '[ФИО]')
URL_CONTACT_RE = re.compile(r'(^|[&;])(phone|tel|mobile|e-?mail|mail|fio|contact)[\w-]*=', re.I)
# Another subject of Russia at the start of an address or in the municipality column.
REGION_WORD_RE = re.compile(r'(^|\W)(област[ьи]|обл|край|кр|республик[аи]|респ)(\W|$)|автономн\w*\s+округ')
FEDERAL_CITY_RE = re.compile(r'(г\.?\s*|город\s+)?(москва|санкт-петербург|севастополь)')
OUT_OF_REGION = 'загружаются только объекты Свердловской области'


@dataclass(frozen=True)
class Column:
    name: str
    title: str
    limit: int
    help: str


COLUMNS = (
    Column('external_id', 'Номер записи', 200, 'Номер заявки, договора или документа в системе организации. Повторная загрузка с тем же номером '
                                               'и типом события обновляет событие, а не создаёт новое.'),
    Column('event_type', 'Тип события', 100, 'Код типа из списка шаблона или его название.'),
    Column('company_name', 'Компания', 500, 'Заявитель: организация или ИП. Заявки физических лиц не загружаются: строка без ИНН и ОГРН '
                                            'принимается, только если в названии есть форма организации (ООО, АО, ИП, МУП…).'),
    Column('inn', 'ИНН', 30, '10 цифр у организации, 12 у ИП (вместе с ОГРНИП); контрольная сумма проверяется.'),
    Column('ogrn', 'ОГРН', 30, '13 цифр, у ИП — ОГРНИП из 15 цифр.'),
    Column('municipality', 'Муниципалитет', 200, 'Муниципалитет Свердловской области; если пусто, ищется в адресе.'),
    Column('address', 'Адрес объекта', 1000, 'Адрес объекта или площадки.'),
    Column('cadastral_number', 'Кадастровый номер', 100, 'Формат 66:41:0000000:123, один номер в строке.'),
    Column('event_date', 'Дата события', 40, 'ДД.ММ.ГГГГ или ГГГГ-ММ-ДД: выдача ТУ, договор, отказ, подключение. У заявки можно оставить '
                                             'пустой — возьмётся дата заявки.'),
    Column('application_date', 'Дата заявки', 40, 'Дата подачи заявки.'),
    Column('status', 'Статус', 200, 'Текущий статус в системе организации.'),
    Column('requested_value', 'Запрашиваемое значение', 50, 'Мощность, нагрузка или площадь: число, запятая допустима.'),
    Column('value_unit', 'Единица', 50, 'Единица из списка шаблона.'),
    Column('description', 'Описание', 2000, 'Суть заявки, причина отказа или приостановки, вид документа. Без ФИО, телефонов и e-mail.'),
    Column('source_url', 'Ссылка', 2000, 'Ссылка на запись в системе организации, только http(s).'),
)
EXTRA_COLUMNS = {
    'planned_date': Column('planned_date', 'Плановая дата подключения', 40, 'Срок подключения по договору или ТУ, может быть в будущем.'),
    'resource': Column('resource', 'Ресурс', 50, 'Для событий присоединения: электроснабжение, газоснабжение, водоснабжение или '
                                                  'теплоснабжение. Можно не заполнять, если ресурс ясен из единицы (кВт, Гкал/ч).'),
}
ALL_COLUMNS = {c.name: c for c in (*COLUMNS, *EXTRA_COLUMNS.values())}
DATE_COLUMNS = ('event_date', 'application_date', 'planned_date')
FREE_TEXT = ('company_name', 'address', 'status', 'description')
# Names are looked for only where a contact person may be mentioned: company names of sole traders hold a name by design.
NAME_TEXT = ('status', 'description')
ColumnName = Literal['external_id', 'event_type', 'company_name', 'inn', 'ogrn', 'municipality', 'address', 'cadastral_number',
                     'event_date', 'application_date', 'status', 'requested_value', 'value_unit', 'description', 'source_url',
                     'planned_date', 'resource']


class ImportFileError(ValueError):
    """The whole file is not accepted; the message names columns or a line, never cell values."""


class EventRule(BaseModel):
    model_config = ConfigDict(extra='forbid')
    # Every group needs at least one filled column: [["inn", "ogrn"], ["event_date"]].
    requires: list[list[ColumnName]] = Field(default_factory=list)
    recommends: list[ColumnName] = Field(default_factory=list)
    description: str | None = None  # what the description column means for this type, e.g. «Причина отказа»
    units: list[str] | None = None  # units this type allows, within the template's; None — any of the template's
    resource: bool = False  # the event is about a supplied resource: units follow it, the title names it


class Template(BaseModel):
    model_config = ConfigDict(extra='forbid')
    code: Annotated[str, StringConstraints(pattern=r'^[a-z][a-z0-9_]{1,31}$')]
    title: str
    organisations: str
    # events: our columns, a row is any event of the template's types; egrz: the expertise register export as it is
    format: Literal['events', 'egrz'] = 'events'
    resource: str | None = None
    resourceTitle: str | None = None
    resourceAliases: list[str] = Field(default_factory=list)  # other spellings of the resource in the «resource» column
    units: list[str] = Field(default_factory=list)
    eventTypes: list[str] = Field(min_length=1)
    extraColumns: list[Literal['planned_date', 'resource']] = Field(default_factory=list)
    requireExternalId: bool = False
    example: list[dict[str, str]] = Field(default_factory=list)  # keys: columns of the template

    def columns(self):
        if self.format == 'egrz':
            return dict(construction.COLUMN_INDEX)
        return {**{c.name: c for c in COLUMNS}, **{name: EXTRA_COLUMNS[name] for name in self.extraColumns}}


class Config(BaseModel):
    model_config = ConfigDict(extra='forbid')
    rules: dict[str, EventRule]
    templates: list[Template] = Field(min_length=1)
    _examples: frozenset = PrivateAttr(default=frozenset())

    def model_post_init(self, context):
        # INN, OGRN and cadastral numbers of the synthetic example rows: such a row is refused whatever its external_id.
        self._examples = frozenset(value.replace(' ', '') for template in self.templates for row in template.example
                                   for name in ('inn', 'ogrn', 'cadastral_number') if (value := row.get(name)))
        self._examples |= {value for template in self.templates if template.format == 'egrz' for row in template.example
                           for value in construction.identifiers(row)}

    def find(self, code):
        return next((t for t in self.templates if t.code == code), None)

    def is_example(self, *values):
        return any(value in self._examples for value in values if value)

    def resources(self):
        """Resource code → the template that defines it (title, aliases, units)."""
        found = {}
        for template in self.templates:
            if template.resource:
                found.setdefault(template.resource, template)
        return found

    def resource_of(self, value):
        key = fold(value)
        for code, template in self.resources().items():
            if key in {fold(code), fold(template.resourceTitle or ''), *(fold(alias) for alias in template.resourceAliases)}:
                return code
        return None

    def units_for(self, template, rule, resource=None):
        """Units a row of this type may use in this template: the template's, narrowed by the type and its resource."""
        units = list(template.units)
        if rule and rule.units is not None:
            units = [unit for unit in units if unit in rule.units]
        if rule and rule.resource:
            pool = self.resources()
            allowed = pool[resource].units if resource in pool else [unit for t in pool.values() for unit in t.units]
            units = [unit for unit in units if unit in allowed]
        return units


_cache = {}


def load_config(path=None):
    """Templates and per-type rules; a template naming an unknown event type, or an import source naming an unknown
    template, is a configuration error."""
    path = Path(path or CONFIG_PATH)
    stamp = path.stat().st_mtime_ns
    if _cache.get(path, (None,))[0] == stamp:
        return _cache[path][1]
    config = Config.model_validate_json(path.read_text())
    types = {t['code'] for t in json.loads((ROOT / 'seed/event_types.json').read_text())}
    codes = [t.code for t in config.templates]
    if len(set(codes)) != len(codes):
        raise ValueError('import_templates.json: повторяется код шаблона')
    units = {unit for template in config.templates for unit in template.units}
    for code, rule in config.rules.items():
        if code not in types:
            raise ValueError(f'import_templates.json: правило для неизвестного типа события {code}')
        if rule.units is not None and not set(rule.units) <= units:
            raise ValueError(f'import_templates.json: у правила {code} единица не из шаблонов')
    for template in config.templates:
        if template.format == 'egrz':
            unknown = sorted(set(template.eventTypes) - types)
            if unknown or template.units or template.resource or template.extraColumns:
                raise ValueError(f'import_templates.json: шаблон {template.code} формата egrz — только типы событий из справочника, '
                                 'без единиц, ресурса и дополнительных колонок')
            extra = {name for row in template.example for name in row} - set(template.columns())
            if extra:
                raise ValueError(f'import_templates.json: в примере шаблона {template.code} лишние колонки {sorted(extra)}')
            continue
        if not template.units:
            raise ValueError(f'import_templates.json: у шаблона {template.code} нет единиц')
        if template.resource and not template.resourceTitle:
            raise ValueError(f'import_templates.json: у шаблона {template.code} нет resourceTitle')
        for code in template.eventTypes:
            rule = config.rules.get(code)
            if rule is None:
                raise ValueError(f'import_templates.json: у типа {code} шаблона {template.code} нет правила')
            if not config.units_for(template, rule, template.resource):
                raise ValueError(f'import_templates.json: у типа {code} шаблона {template.code} не остаётся допустимых единиц')
            if rule.resource and not template.resource and 'resource' not in template.extraColumns:
                raise ValueError(f'import_templates.json: шаблону {template.code} нужна колонка resource для типа {code}')
        extra = {name for row in template.example for name in row} - set(template.columns())
        if extra:
            raise ValueError(f'import_templates.json: в примере шаблона {template.code} лишние колонки {sorted(extra)}')
    for source in json.loads((ROOT / 'seed/sources.json').read_text()):
        if accepts_files(source):
            allowed = (source.get('options') or {}).get('templates')
            if not allowed or any(code not in codes for code in allowed):
                raise ValueError(f'sources.json: у источника {source["id"]} нет шаблонов импорта или шаблон неизвестен')
    _cache[path] = (stamp, config)
    return config


def max_bytes():
    return env_int('IMPORT_MAX_BYTES', 5 * 1024 * 1024)


def max_rows():
    return env_int('IMPORT_MAX_ROWS', 20000)


def size_label(limit):
    return f'{limit / 1048576:.3g} МБ' if limit >= 1048576 else f'{math.ceil(limit / 1024)} КБ'


def accepts_files(payload):
    """Import sources and the sources collected on schedule that also take their export as a file (ЕГРЗ)."""
    return payload.get('kind') == 'import' or bool(source_templates(payload))


def source_templates(payload):
    return list((payload.get('options') or {}).get('templates') or [])


def type_titles(db):
    return dict(db.execute(select(EventTypeRecord.code, EventTypeRecord.title)).all())


def fold(value):
    return value.strip().lower().replace('ё', 'е')


# ---------------------------------------------------------------- parsing


@dataclass
class Row:
    line: int
    data: dict
    errors: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    item: EventItem | None = None
    status: str = 'error'
    action: str | None = None
    key: str | None = None
    digest: str | None = None


@dataclass
class ParsedFile:
    rows: list
    encoding: str
    delimiter: str
    missing: list


def aliases(template=None):
    """Header cell → column: by code (inn) or title (ИНН), case and ё do not matter."""
    if template is not None and template.format == 'egrz':
        return construction.aliases()
    found = {}
    for column in ALL_COLUMNS.values():
        found[watchlist.header_key(column.name)] = column.name
        found[watchlist.header_key(column.title)] = column.name
    return found


def quoted(names):
    return ', '.join(f'«{name}»' for name in names[:10]) + (f' и ещё {len(names) - 10}' if len(names) > 10 else '')


def header_of(template):
    """Header cell → its key for aliases(template)."""
    return construction.header_name if template.format == 'egrz' else watchlist.header_key


def read_header(header, template):
    """{column: position} and missing template columns; unknown, personal and repeated columns refuse the file. The register
    export has many columns the template does not need: they are skipped unread, so nothing of them is stored."""
    allowed = template.columns()
    known, header_key = aliases(template), header_of(template)
    positions, unknown, personal, repeated = {}, [], [], []
    for position, cell in enumerate(header):
        key = header_key(cell)
        if not key:
            continue
        name = known.get(key)
        if template.format == 'egrz' and name is None:
            continue
        if name is None or name not in allowed:
            (personal if PERSONAL_RE.search(key) else unknown).append(watchlist.clean(cell, 60))
        elif name in positions:
            repeated.append(name)
        else:
            positions[name] = position
    if personal:
        raise ImportFileError(f'Колонки {quoted(personal)} похожи на персональные данные: шаблон их не принимает. '
                              'Удалите эти колонки и загрузите файл снова.')
    if unknown:
        raise ImportFileError(f'Незнакомые колонки: {quoted(unknown)}. Шаблон «{template.title}» принимает: {", ".join(allowed)}.')
    if repeated:
        raise ImportFileError(f'Колонка {quoted(repeated)} встречается дважды.')
    if template.format == 'egrz':
        absent = [construction.COLUMN_INDEX[name].title for name in construction.REQUIRED_COLUMNS if name not in positions]
        if absent:
            raise ImportFileError(f'Нет колонок {quoted(absent)}: это не выгрузка ЕГРЗ в формате открытых данных. Скачайте её на '
                                  'портале кнопкой «Скачать в формате открытых данных» и загрузите без изменений.')
    return positions, [name for name in allowed if name not in positions]


def scrub_text(value, names=False):
    """Free text with phones, e-mails and, when asked, personal names replaced by [телефон], [e-mail], [ФИО]."""
    value = EMAIL_RE.sub('[e-mail]', value)
    for pattern in PHONE_RES:
        value = pattern.sub('[телефон]', value)
    value = PHONE_AFTER_WORD_RE.sub(r'\1[телефон]', value)
    value = PHONE_EXTENSION_RE.sub(r'\1', value)
    if names:
        for pattern in NAME_RES:
            value = pattern.sub('[ФИО]', value)
        value = NAME_AFTER_WORD_RE.sub(r'\1[ФИО]', value)
    return value


def scrub_url(url):
    """A link that carries an e-mail or a contact parameter loses its query and fragment, or its path too when the
    e-mail is there."""
    def personal(text):
        text = unquote(text)
        return bool(EMAIL_RE.search(text) or URL_CONTACT_RE.search(text) or PHONE_RES[0].search(text))
    parts = urlsplit(url)
    if personal(parts.query) or personal(parts.fragment):
        parts = parts._replace(query='', fragment='')
    if EMAIL_RE.search(unquote(parts.path)):
        parts = parts._replace(path='/')
    return urlunsplit(parts)


def scrub_row(values):
    """Contacts are replaced in place before anything is stored. The note also stands for a value scrubbed earlier, so the
    same row checked again (at confirmation) keeps it."""
    warnings = []
    for name in FREE_TEXT:
        if values.get(name):
            values[name] = scrub_text(values[name], names=name in NAME_TEXT)
            if any(mark in values[name] for mark in MARKS):
                warnings.append(f'{ALL_COLUMNS[name].title}: телефон, e-mail или ФИО заменены, они не сохраняются')
    if values.get('external_id'):
        values['external_id'] = EMAIL_RE.sub('[e-mail]', values['external_id'])
    if values.get('source_url'):
        try:
            scrubbed = scrub_url(values['source_url'])
        except ValueError:
            scrubbed = values['source_url']  # not a link at all: the row check reports it
        if scrubbed != values['source_url']:
            values['source_url'] = scrubbed
            warnings.append('Ссылка: e-mail или телефон из ссылки не сохраняются')
    return warnings


def parse_file(data, template, empty_ok=False):
    """Rows of a CSV file with their cleaned values; the file as a whole fails with ImportFileError. empty_ok: a header
    without rows is an empty file, not an error (a day without records in the register)."""
    try:
        content, encoding = watchlist.decode(data)
    except watchlist.WatchlistError as error:
        raise ImportFileError(str(error)) from None
    known, header_key = aliases(template), header_of(template)
    marker = 'number' if template.format == 'egrz' else 'event_type'
    found = watchlist.locate_header(content, lambda row: row if marker in {known.get(header_key(c)) for c in row} else None)
    if found is None and template.format == 'egrz':
        raise ImportFileError('Не найден заголовок с колонкой «Номер заключения экспертизы». Загрузите выгрузку ЕГРЗ в формате '
                              'открытых данных (CSV) без изменений.')
    if found is None:
        raise ImportFileError('Не найден заголовок с колонкой event_type. Скачайте CSV-шаблон и заполните его: первая строка — '
                              'названия колонок, разделитель «;», «,» или табуляция.')
    delimiter, header_at, header = found
    positions, missing = read_header(header, template)
    used = set(positions.values())
    rows, limit = [], max_rows()
    reader = csv.reader(io.StringIO(content, newline=''), delimiter=delimiter)
    try:
        for index, record in enumerate(reader):
            if index <= header_at:
                continue
            cells = [watchlist.clean(value, 100_000) for value in record]
            if not any(cells) or (template.format == 'egrz' and construction.is_footer(cells)):
                continue
            if len(rows) >= limit:
                raise ImportFileError(f'В файле больше {limit} строк с данными: разделите его на части.')
            values = {name: cells[position] for name, position in positions.items() if position < len(cells) and cells[position]}
            row = Row(line=index + 1, data=values)
            if template.format == 'events' and any(cell for position, cell in enumerate(cells) if position not in used):
                row.errors.append('значения вне колонок шаблона (лишний разделитель или колонка без заголовка)')
            rows.append(row)
    except csv.Error as error:
        raise ImportFileError(f'Файл не разбирается как CSV около строки {reader.line_num}: проверьте кавычки.') from error
    if not rows and not empty_ok:
        raise ImportFileError('После заголовка нет ни одной строки с данными.')
    return ParsedFile(rows=rows, encoding=encoding, delimiter=watchlist.DELIMITER_NAMES[delimiter], missing=missing)


# ---------------------------------------------------------------- one row


def parse_day(value):
    # Excel may add a time to a date cell: «01.10.2026 0:00».
    value = re.sub(r'[ T]\d{1,2}:\d{2}(:\d{2})?$', '', value.strip())
    for pattern in ('%Y-%m-%d', '%d.%m.%Y'):
        try:
            return datetime.strptime(value, pattern).date()
        except ValueError:
            continue
    raise ValueError(value)


def ogrn_value(raw):
    value = raw.strip().lstrip("'").replace(' ', '')
    if re.fullmatch(r'[0-9]+\.0+', value):
        value = value.split('.')[0]
    if re.fullmatch(r'[0-9]+([.,][0-9]+)?[eE]\+?[0-9]+', value):
        raise watchlist.RowError('ОГРН в экспоненциальной записи: сохраните колонку ОГРН в Excel как текст')
    if not re.fullmatch(r'[0-9]{13}|[0-9]{15}', value):
        raise watchlist.RowError('ОГРН должен состоять из 13 цифр (у ИП — 15)')
    if not valid_ogrn(value):
        raise watchlist.RowError('не сходится контрольная сумма ОГРН')
    return value


def unit_key(value):
    value = value.lower().replace('ё', 'е').replace('³', '3').replace('²', '2')
    value = re.sub(r'куб\.?\s*м', 'м3', value)
    value = re.sub(r'кв\.?\s*м', 'м2', value)
    value = value.replace('сутки', 'сут').replace('час', 'ч')
    return re.sub(r'[\s.]', '', value)


def unit_of(value, units):
    return next((unit for unit in units if unit_key(unit) == unit_key(value)), None)


def resolve_type(value, template, titles):
    key = fold(value)
    return next((code for code in template.eventTypes if key in (code, fold(titles.get(code, code)))), None)


def number_value(raw):
    """Decimal of a cell: digits with one «,» or «.», spaces between groups; at most six decimal places are kept."""
    number = re.sub(r'[\s  ]', '', raw).replace(',', '.')
    if re.fullmatch(r'[+-]?[0-9]*\.?[0-9]+[eE][+-]?[0-9]+', number):
        raise watchlist.RowError('запрашиваемое значение в экспоненциальной записи: сохраните колонку в Excel как число')
    if not re.fullmatch(r'[+-]?([0-9]+(\.[0-9]*)?|\.[0-9]+)', number):
        raise watchlist.RowError('запрашиваемое значение не является числом')
    value = Decimal(number)
    if value.as_tuple().exponent < -6 and abs(value) < 10 ** 12:
        value = value.quantize(Decimal('0.000001'))
    return value


def other_region(value):
    """Another subject of Russia that an address or a place starts with («Челябинская область, г. Копейск»), else None."""
    for part in (value or '').split(','):
        key = fold(part)
        if not key or re.fullmatch(r'[0-9]{6}|россия|российская федерация|рф', key):
            continue
        if 'свердловск' in key:
            return None
        return part.strip() if REGION_WORD_RE.search(key) or FEDERAL_CITY_RE.fullmatch(key) else None
    return None


def check_row(values, template, config, titles, today=None):
    """(EventItem or None, errors, warnings) for the cleaned values of one row; all problems are reported together.
    The event keeps normalised values in raw, so the same record saved with other formatting is not a change."""
    if template.format == 'egrz':
        return check_egrz(values, config, titles, today)
    today = today or datetime.now(TZ).date()
    columns = template.columns()
    errors, warnings = [], []
    for name, value in values.items():
        if name in columns and len(value) > columns[name].limit:
            errors.append(f'{columns[name].title}: длиннее {columns[name].limit} символов')
    code = None
    if not values.get('event_type'):
        errors.append('не указан тип события (event_type)')
    else:
        code = resolve_type(values['event_type'], template, titles)
        if code is None:
            errors.append(f'тип события «{values["event_type"][:60]}» не входит в шаблон «{template.title}»')
    rule = config.rules.get(code) if code else None
    external_id = values.get('external_id')
    inn = ogrn = None
    if values.get('inn'):
        try:
            inn = watchlist.inn_value(values['inn'])
        except watchlist.RowError as error:
            errors.append(str(error))
    if values.get('ogrn'):
        try:
            ogrn = ogrn_value(values['ogrn'])
        except watchlist.RowError as error:
            errors.append(str(error))
    cadastral = (values.get('cadastral_number') or '').replace(' ', '') or None
    # A synthetic example row left in the file is refused whatever else is in it, even with its number cleared.
    if (external_id or '').upper().startswith(EXAMPLE_PREFIX) or config.is_example(inn, ogrn, cadastral):
        return None, [EXAMPLE_ERROR], []
    if template.requireExternalId and not external_id:
        errors.append('нет номера записи (external_id): без него повторная загрузка создаст дубли')
    if inn and ogrn and (len(inn) == 10) != (len(ogrn) == 13):
        errors.append('ИНН и ОГРН разных видов лиц: у организации ИНН из 10 цифр и ОГРН из 13, у ИП — 12 и 15')
    if inn and len(inn) == 12 and not values.get('ogrn'):
        errors.append(PERSON_INN)
    company = values.get('company_name')
    if company and not values.get('inn') and not values.get('ogrn') and not ORG_FORM_RE.search(fold(company)):
        errors.append(PERSON_NAME)
    region = other_region(values.get('municipality')) or other_region(values.get('address'))
    if region:
        errors.append(f'объект в другом регионе ({region[:60]}): {OUT_OF_REGION}')
    municipality, known_place = None, False
    if values.get('municipality'):
        municipality = canonical_municipality(values['municipality'])
        known_place = municipality is not None
        if not known_place:
            municipality = values['municipality']
            warnings.append(f'муниципалитет «{municipality[:60]}» не найден в справочнике области: событие уйдёт на ручную проверку')
    elif values.get('address'):
        found = municipality_from_address(values['address'])
        if found and canonical_municipality(found) == found:
            municipality, known_place = found, True
            warnings.append(f'муниципалитет определён по адресу: {found}')
        elif found:
            # Kept as written: linking then sends the event to manual review instead of trusting the INN alone.
            municipality = found
            warnings.append(f'муниципалитет «{found[:60]}» из адреса не найден в справочнике области: событие уйдёт на ручную проверку')
    if cadastral and not CADASTRAL_RE.match(cadastral):
        errors.append('кадастровый номер не в формате 66:41:0000000:123 (один номер в строке)')
    elif cadastral and not cadastral.startswith('66:'):
        errors.append(f'кадастровый номер другого региона ({cadastral[:2]}, а не 66): {OUT_OF_REGION}')
    days = {}
    for name in DATE_COLUMNS:
        if name not in columns or not values.get(name):
            continue
        title = columns[name].title
        try:
            day = parse_day(values[name])
        except ValueError:
            errors.append(f'{title}: дата не в формате ДД.ММ.ГГГГ или ГГГГ-ММ-ДД')
            continue
        if day < EARLIEST:
            errors.append(f'{title}: дата раньше 2000 года')
        elif name != 'planned_date' and day > today:
            errors.append(f'{title}: дата в будущем')
        else:
            days[name] = day
    if 'application_date' in days and 'event_date' in days and days['application_date'] > days['event_date']:
        errors.append('дата заявки позже даты события')
    value = None
    if values.get('requested_value'):
        try:
            value = number_value(values['requested_value'])
        except watchlist.RowError as error:
            errors.append(str(error))
        else:
            if value <= 0:
                errors.append('запрашиваемое значение должно быть больше нуля')
            elif value >= 10 ** 12:
                errors.append('запрашиваемое значение слишком велико')
    # The resource: fixed by the template, or named in the «resource» column, or clear from the unit.
    resource, resource_known = template.resource, True
    if rule and rule.resource and not resource and values.get('resource'):
        resource = config.resource_of(values['resource'])
        if resource is None:
            resource_known = False
            names = ', '.join(t.resourceTitle for t in config.resources().values())
            errors.append(f'ресурс «{values["resource"][:40]}» не распознан: допустимы {names}')
    elif values.get('resource') and not (rule and rule.resource):
        warnings.append('ресурс указывается только для событий присоединения: не учитывается')
    units = config.units_for(template, rule, resource)
    unit = None
    if values.get('value_unit'):
        unit = unit_of(values['value_unit'], units)
        if unit is None:
            errors.append(f'единица «{values["value_unit"][:20]}» не подходит: допустимы {", ".join(units)}')
        elif not values.get('requested_value'):
            warnings.append('единица указана без значения')
    elif values.get('requested_value'):
        if len(units) == 1:
            unit = units[0]
        else:
            errors.append(f'не указана единица значения: {", ".join(units)}')
    if rule and rule.resource and not resource and resource_known:
        pool = config.resources()
        matches = [code for code, t in pool.items() if unit in t.units]
        if unit and len(matches) == 1:
            resource = matches[0]
        else:
            names = ', '.join(t.resourceTitle for t in pool.values())
            errors.append(f'не указан ресурс (колонка «Ресурс»): {names}' + (f'; по единице {unit} его не определить' if unit else ''))
    url = values.get('source_url')
    if url:
        scheme = re.fullmatch(r'(https?)(://\S+)', url, re.I)
        if scheme:
            url = scheme.group(1).lower() + scheme.group(2)
        else:
            errors.append('ссылка должна начинаться с http:// или https://')
    if rule:
        for group in rule.requires:
            available = [name for name in group if name in columns]
            if available and not any(values.get(name) for name in available):
                errors.append('нужно заполнить: ' + ' или '.join(columns[name].title for name in available))
        for name in rule.recommends:
            if name in columns and not values.get(name):
                warnings.append('не заполнено: ' + (rule.description if name == 'description' and rule.description else columns[name].title))
    if errors:
        return None, errors, warnings
    if not inn:
        warnings.append('нет ИНН: событие не привяжется к карточке автоматически, его разберёт аналитик')
    resource_title = config.resources()[resource].resourceTitle if rule.resource and resource else None
    title = titles.get(code, code) + (f' ({resource_title})' if resource_title else '')
    if values.get('description'):
        title += f'. {rule.description}: {values["description"]}' if rule.description else f': {values["description"]}'
    metrics = tuple({'name': name, 'title': columns[name].title, 'value': days[name].isoformat()}
                    for name in ('application_date', 'planned_date') if name in days)
    normal = {'external_id': external_id, 'event_type': code, 'company_name': values.get('company_name'), 'inn': inn, 'ogrn': ogrn,
              'municipality': municipality, 'address': values.get('address'), 'cadastral_number': cadastral,
              **{name: day.isoformat() for name, day in days.items()}, 'status': values.get('status'),
              'requested_value': norm_number(value), 'value_unit': unit if value is not None else None,
              'description': values.get('description'), 'source_url': url}
    raw = {'template': template.code, **({'resource': resource} if rule.resource and resource else {}),
           **{name: item for name, item in normal.items() if item is not None}}
    item = EventItem(event_type=code, title=title[:500], external_id=f'{code}:{external_id}' if external_id else None,
                     company_name=values.get('company_name'), inn=inn, ogrn=ogrn, municipality=municipality, address=values.get('address'),
                     cadastral_number=cadastral, location_precision='municipality' if known_place else None,
                     event_date=days.get('event_date') or days.get('application_date'), status=values.get('status'), value=value,
                     value_unit=unit if value is not None else None, metrics=metrics, url=url, raw=raw)
    return item, errors, warnings


def check_egrz(values, config, titles, today=None):
    """A row of the expertise register export; synthetic example rows are refused."""
    if (values.get('number') or '').strip().upper().startswith(EXAMPLE_PREFIX) or config.is_example(*construction.identifiers(values)):
        return None, [EXAMPLE_ERROR], []
    return construction.check_row(values, titles, today)


def check_rows(rows, template, config, titles, today=None):
    """Scrubs contacts and checks each row; of a private person's application only the row number and the reason stay."""
    for row in rows:
        notes = construction.scrub_values(row.data, scrub_text) if template.format == 'egrz' else scrub_row(row.data)
        item, errors, warnings = check_row(row.data, template, config, titles, today)
        personal = [error for error in errors if error in PERSON_ERRORS]
        if personal:
            row.data, row.errors, row.warnings, row.item = {}, personal, [], None
            continue
        row.errors += errors
        row.warnings += notes + warnings
        row.item = None if row.errors else item


def classify(db, source_id, rows):
    """Valid, error or duplicate: a repeat inside the file or an event already loaded with the same content. A row that
    changes an event loaded earlier is valid with action 'update'."""
    first = {}
    for row in rows:
        if row.item is None:
            row.status = 'error'
            continue
        item = sanitize(row.item)
        row.key, row.digest = dedup_key(item), content_hash(item)
        earlier = first.get(row.key)
        if earlier is None:
            first[row.key] = row
            row.status = 'valid'
        elif earlier.digest == row.digest:
            row.status = 'duplicate'
            row.warnings.append(f'повторяет строку {earlier.line}')
        else:
            row.status, row.item = 'error', None
            row.errors.append(f'тот же номер записи и тип события, что в строке {earlier.line}, но другие данные')
    keys, existing = list(first), {}
    for start in range(0, len(keys), 1000):
        existing.update({key: (digest, event_id) for key, digest, event_id in db.execute(
            select(EventRecord.dedup_key, EventRecord.content_hash, EventRecord.id)
            .where(EventRecord.source_id == source_id, EventRecord.dedup_key.in_(keys[start:start + 1000])))})
    for key, row in first.items():
        if key not in existing:
            row.action = 'insert'
        elif existing[key][0] == row.digest:
            row.status = 'duplicate'
            row.warnings.append(f'уже загружено ранее: событие №{existing[key][1]}')
        else:
            row.action = 'update'


# ---------------------------------------------------------------- batches


def iso(value):
    return value.isoformat() if value else None


def clean_filename(name):
    name = re.split(r'[\\/]', name or '')[-1]
    name = re.sub(r'[\x00-\x1f\x7f]', '', name).strip()
    return name[:200] or None


def source_names(db):
    return {r.id: r.payload.get('name', r.id) for r in db.scalars(select(SourceRecord))}


def batch_out(batch, names, config):
    template = config.find(batch.template)
    return {'id': batch.id, 'sourceId': batch.source_id, 'sourceName': names.get(batch.source_id, batch.source_id),
            'template': batch.template, 'templateTitle': template.title if template else batch.template, 'filename': batch.filename,
            'sizeBytes': batch.size_bytes, 'sha256': batch.sha256, 'encoding': batch.encoding, 'delimiter': batch.delimiter,
            'missingColumns': list(batch.missing_columns or []), 'uploadedAt': batch.uploaded_at.isoformat(), 'status': batch.status,
            'error': batch.error, 'totalRows': batch.total_rows, 'validRows': batch.valid_rows, 'errorRows': batch.error_rows,
            'duplicateRows': batch.duplicate_rows, 'updateRows': batch.update_rows, 'warningRows': batch.warning_rows,
            'inserted': batch.inserted, 'updated': batch.updated, 'unchanged': batch.unchanged,
            'confirmedAt': iso(batch.confirmed_at), 'cancelledAt': iso(batch.cancelled_at)}


def list_batches(db, limit=20, source_id=None):
    statement = select(ImportBatchRecord).order_by(ImportBatchRecord.uploaded_at.desc(), ImportBatchRecord.id).limit(max(1, min(limit, 100)))
    if source_id:
        statement = statement.where(ImportBatchRecord.source_id == source_id)
    names, config = source_names(db), load_config()
    return [batch_out(batch, names, config) for batch in db.scalars(statement)]


ROW_FILTERS = ('all', 'errors', 'valid', 'duplicates', 'warnings', 'none')


def batch_detail(db, batch_id, rows='all', limit=100, offset=0, reused=False):
    batch = db.get(ImportBatchRecord, str(batch_id), populate_existing=True)
    if batch is None:
        raise NotFound('Импорт не найден.')
    conditions = [ImportRowRecord.batch_id == batch.id]
    if rows == 'errors':
        conditions.append(ImportRowRecord.status == 'error')
    elif rows == 'valid':
        conditions.append(ImportRowRecord.status == 'valid')
    elif rows == 'duplicates':
        conditions.append(ImportRowRecord.status == 'duplicate')
    elif rows == 'warnings':
        conditions += [ImportRowRecord.status == 'valid', func.jsonb_array_length(ImportRowRecord.warnings) > 0]
    items, total = [], 0
    if rows != 'none':
        total = db.scalar(select(func.count()).select_from(ImportRowRecord).where(*conditions))
        items = [{'row': r.row_number, 'status': r.status, 'action': r.action, 'errors': r.errors or [], 'warnings': r.warnings or [],
                  'data': r.data} for r in db.scalars(select(ImportRowRecord).where(*conditions).order_by(ImportRowRecord.row_number)
                                                      .limit(max(1, min(limit, 500))).offset(max(0, offset)))]
    return {**batch_out(batch, source_names(db), load_config()), 'reused': reused, 'rows': items, 'rowsTotal': total, 'rowsFilter': rows}


def count_rows(db, batch):
    """Batch counters from its stored rows."""
    db.flush()
    valid = ImportRowRecord.status == 'valid'
    (batch.total_rows, batch.valid_rows, batch.error_rows, batch.duplicate_rows, batch.update_rows,
     batch.warning_rows) = db.execute(select(
        func.count(), func.count().filter(valid), func.count().filter(ImportRowRecord.status == 'error'),
        func.count().filter(ImportRowRecord.status == 'duplicate'), func.count().filter(valid, ImportRowRecord.action == 'update'),
        func.count().filter(valid, func.jsonb_array_length(ImportRowRecord.warnings) > 0))
        .where(ImportRowRecord.batch_id == batch.id)).one()


def refresh(db, batch, template, config):
    """Checks the rows of a batch that waits for confirmation again: by the current rules and against the events loaded
    since the upload. A row that no longer passes becomes an error, duplicates and updates are found anew, the counters
    follow. Returns the items to load; the caller commits."""
    records = list(db.scalars(select(ImportRowRecord).where(ImportRowRecord.batch_id == batch.id, ImportRowRecord.status != 'error')
                              .order_by(ImportRowRecord.row_number)))
    staged = [Row(line=r.row_number, data=dict(r.data)) for r in records]
    check_rows(staged, template, config, type_titles(db), batch.uploaded_at.astimezone(TZ).date())
    classify(db, batch.source_id, staged)
    for record, row in zip(records, staged):
        fresh = {'data': row.data, 'errors': row.errors, 'warnings': row.warnings, 'status': row.status, 'action': row.action,
                 'dedup_key': row.key}
        for name, value in fresh.items():
            if getattr(record, name) != value:
                setattr(record, name, value)
    count_rows(db, batch)
    return [row.item for row in staged if row.status == 'valid']


def upload(db, source_id, template_code, filename, data):
    """Parses and checks the file into a new batch. The same file for the same source and template, while its batch
    waits for confirmation, shows that batch checked again instead; a file loaded earlier makes a new batch, so it can
    bring back the data a later file changed. A file refused as a whole is recorded as failed and the error is raised.
    Commits."""
    source = db.get(SourceRecord, source_id)
    if source is None:
        raise NotFound('Источник не найден.')
    name = source.payload.get('name', source_id)
    config, allowed = load_config(), source_templates(source.payload)
    if not accepts_files(source.payload):
        raise Conflict(f'Источник «{name}» не принимает загрузку файлов: его данные собираются автоматически.')
    code = template_code or (allowed[0] if allowed else None)
    template = config.find(code) if code in allowed else None
    if template is None:
        raise Conflict(f'Шаблон «{code}» не подходит для источника «{name}»: допустимы {", ".join(allowed) or "—"}.')
    sha = watchlist.digest(data)
    db.execute(text('SELECT pg_advisory_xact_lock(:ns, hashtext(:key))'), {'ns': LOCK_NS, 'key': f'{source_id}|{code}|{sha}'})
    previous = db.scalar(select(ImportBatchRecord.id).where(
        ImportBatchRecord.source_id == source_id, ImportBatchRecord.template == code, ImportBatchRecord.sha256 == sha,
        ImportBatchRecord.status == 'validated').order_by(ImportBatchRecord.uploaded_at.desc()).limit(1))
    if previous:
        batch = locked_batch(db, previous)
        if batch.status == 'validated':
            refresh(db, batch, template, config)
            db.commit()
            return batch_detail(db, batch.id, reused=True)
    batch = ImportBatchRecord(id=str(uuid4()), source_id=source_id, template=code, filename=clean_filename(filename), sha256=sha,
                              size_bytes=len(data), uploaded_at=datetime.now(timezone.utc), missing_columns=[])
    try:
        parsed = parse_file(data, template)
    except ImportFileError as error:
        batch.status, batch.error = 'failed', str(error)[:1000]
        db.add(batch)
        db.commit()
        log.info('Import into %s refused: %s', source_id, batch.error)
        raise
    check_rows(parsed.rows, template, config, type_titles(db))
    classify(db, source_id, parsed.rows)
    batch.encoding, batch.delimiter, batch.missing_columns = parsed.encoding, parsed.delimiter, parsed.missing
    db.add(batch)
    db.flush()
    db.execute(insert(ImportRowRecord), [{'batch_id': batch.id, 'row_number': row.line, 'data': row.data, 'errors': row.errors,
                                          'warnings': row.warnings, 'status': row.status, 'action': row.action,
                                          'dedup_key': row.key} for row in parsed.rows])
    count_rows(db, batch)
    db.commit()
    log.info('Import %s into %s: %s rows, %s valid, %s errors, %s duplicates', batch.id, source_id, batch.total_rows, batch.valid_rows,
             batch.error_rows, batch.duplicate_rows)
    return batch_detail(db, batch.id)


def locked_batch(db, batch_id):
    batch = db.scalar(select(ImportBatchRecord).where(ImportBatchRecord.id == str(batch_id)).with_for_update()
                      .execution_options(populate_existing=True))
    if batch is None:
        raise NotFound('Импорт не найден.')
    return batch


def confirm(db, batch_id):
    """Valid rows go to source_events in one transaction, recorded as one source run; repeating is harmless. Commits."""
    batch = locked_batch(db, batch_id)
    if batch.status == 'confirmed':
        db.rollback()
        return batch_detail(db, batch_id)
    if batch.status != 'validated':
        raise Conflict(f'Импорт {STATUS_TEXT.get(batch.status, batch.status)}: подтверждать нечего.')
    source = db.get(SourceRecord, batch.source_id)
    config = load_config()
    template = config.find(batch.template)
    if source is None or template is None:
        raise Conflict('Источник или шаблон импорта больше не настроен: загрузить события некуда.')
    # Rows are checked again: the rules may have changed and other imports may have loaded the same records since.
    items = refresh(db, batch, template, config)
    if not items:
        db.commit()  # the preview shows the rows as they are now
        raise Conflict('В импорте нет строк для загрузки: все строки с ошибками или уже загружены.')
    with source_lock(db, batch.source_id) as locked:
        if not locked:
            raise Conflict('Источник сейчас обновляется: повторите подтверждение через минуту.')
        run = start_run(db, batch.source_id, 'manual')
        stats = upsert_events(db, batch.source_id, items)
        stats['fetched'] = len(items)
        finish_run(db, run, 'ok', stats)
        now = run.finished_at
        ensure_state(db, batch.source_id).last_success_at = now
        source = db.scalar(select(SourceRecord).where(SourceRecord.id == batch.source_id).with_for_update()
                           .execution_options(populate_existing=True))
        source.payload = {**source.payload, 'lastRun': display_date(now), 'lastRunAt': now.isoformat(), 'lastError': None, 'status': 'active'}
        batch.status, batch.confirmed_at, batch.run_id = 'confirmed', now, run.id
        batch.inserted, batch.updated, batch.unchanged = stats['inserted'], stats['updated'], stats['unchanged']
        db.commit()
    log.info('Import %s confirmed: %s new, %s updated, %s unchanged', batch_id, stats['inserted'], stats['updated'], stats['unchanged'])
    return batch_detail(db, batch_id)


def cancel(db, batch_id):
    """Drops a batch that waits for confirmation together with its staged rows. Commits."""
    batch = locked_batch(db, batch_id)
    if batch.status == 'cancelled':
        db.rollback()
        return batch_detail(db, batch_id)
    if batch.status != 'validated':
        raise Conflict(f'Импорт {STATUS_TEXT.get(batch.status, batch.status)}: отменить его нельзя.')
    batch.status, batch.cancelled_at = 'cancelled', datetime.now(timezone.utc)
    db.execute(delete(ImportRowRecord).where(ImportRowRecord.batch_id == batch.id))
    db.commit()
    return batch_detail(db, batch_id)


# ---------------------------------------------------------------- templates


def templates_info(db):
    config, titles = load_config(), type_titles(db)
    polarity = dict(db.execute(select(EventTypeRecord.code, EventTypeRecord.polarity)).all())
    sources = [r.payload for r in db.scalars(select(SourceRecord).order_by(SourceRecord.id)) if accepts_files(r.payload)]
    result = []
    for template in config.templates:
        # The register export is loaded as it is: its columns are checked by the header, the rules of 'events' rows do not apply.
        egrz = template.format == 'egrz'
        rules = {code: EventRule() if egrz else config.rules.get(code) or EventRule() for code in template.eventTypes}
        result.append({
            'code': template.code, 'title': template.title, 'organisations': template.organisations, 'resource': template.resource,
            'resourceTitle': template.resourceTitle, 'units': template.units, 'requireExternalId': template.requireExternalId,
            'format': template.format,
            'columns': [{'name': c.name, 'title': c.title, 'help': c.help} for c in template.columns().values()],
            'eventTypes': [{'code': code, 'title': titles.get(code, code), 'polarity': polarity.get(code, 'neutral'),
                            'requires': rules[code].requires, 'recommends': rules[code].recommends,
                            'description': rules[code].description,
                            'units': [] if egrz else config.units_for(template, rules[code], template.resource)}
                           for code in template.eventTypes],
            'sources': [{'id': s['id'], 'name': s.get('name', s['id'])} for s in sources if template.code in source_templates(s)],
            'downloadUrl': f'/api/imports/templates/{template.code}.csv'})
    return {'templates': result, 'maxBytes': max_bytes(), 'maxRows': max_rows()}


def template_csv(code):
    """Header of the template and its synthetic example rows: «;», UTF-8 with BOM and CRLF, as Excel saves CSV."""
    template = load_config().find(code)
    if template is None:
        raise NotFound('Шаблон импорта не найден.')
    columns = list(template.columns())
    output = io.StringIO(newline='')
    output.write('﻿')
    writer = csv.writer(output, delimiter=';', lineterminator='\r\n')
    # The register export is uploaded as the portal gives it: its template repeats the portal's headers.
    writer.writerow([template.columns()[name].title for name in columns] if template.format == 'egrz' else columns)
    for row in template.example:
        writer.writerow([row.get(name, '') for name in columns])
    return output.getvalue()
