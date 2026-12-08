"""Construction projects of the state register of expertise conclusions (ЕГРЗ, egrz.ru): reading a row of its open data
export, the developer, events and the project store.

No API for reading the register is confirmed (the site works on an internal backend without terms of use, the API
description on gge.ru was not readable), so rows come from the open data CSV that the analyst downloads on the portal and uploads as an import (imports.py, template format 'egrz').
One conclusion is one event: positive or negative of a company only when the developer is a legal entity with an INN and
the object is not housing, otherwise context. A conclusion joins a project: the same developer, place and object. The first
conclusion of a project adds a 'registered' event, each later one a 'repeat' event, a changed conclusion a 'changed' one;
these follow the conclusions when they move or change order. Of entrepreneurs and private persons only the kind is kept:
no name, INN or OGRNIP, and their names in the object text are replaced."""
import re
from dataclasses import dataclass
from datetime import date, datetime, timezone

from sqlalchemy import delete, func, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert

from . import land
from .common import TZ, valid_ogrn
from .database import (ConstructionConclusionRecord, ConstructionEventRecord, ConstructionProjectRecord, EventRecord,
                       EventTypeRecord)
from .events import escape_like, folded, iso, register_details, sha256, upsert_events
from .focus import valid_inn
from .geo import canonical_municipality
from .schemas import (ConstructionConclusion, ConstructionEvent, ConstructionProject, ConstructionProjectDetail,
                      ConstructionProjectPage)
from .service import NotFound
from .sources.base import EventItem

REGION = '66'
REGISTRY_URL = 'https://egrz.ru/organisation/reestr/latest'
# Card of a conclusion: the portal's route takes the conclusion number (checked 08.12.2026).
CARD_URL = 'https://egrz.ru/organisation/reestr/detail/'
# Conclusion number since 2018: region-form-result-object-sequence-year, «66-2-1-3-061702-2026». Form 1 state, 2 non-state;
# result 1 positive, 2 negative; object 1 surveys, 2 project documentation, 3 both.
NUMBER_RE = re.compile(r'([0-9]{2})-([12])-([12])-([123])-([0-9]{4,7})-([0-9]{4})')
ANY_NUMBER_RE = re.compile(r'(?<![0-9-])[0-9]{2}-[12]-[12]-[123]-[0-9]{4,7}-[0-9]{4}(?![0-9])')
NO_DATA = {'нет данных', 'нет', '-', '—', 'не указано', 'отсутствует'}
RESULTS = {'positive': 'Положительное', 'negative': 'Отрицательное'}
FORMS = {'state': 'Государственная', 'non_state': 'Негосударственная'}
OBJECTS = {'surveys': 'Результаты инженерных изысканий', 'documentation': 'Проектная документация',
           'documentation_and_surveys': 'Проектная документация и результаты инженерных изысканий'}
DEVELOPERS = {'legal': 'Юрлицо', 'public': 'Орган власти или учреждение', 'entrepreneur': 'ИП (имя и реквизиты не хранятся)',
              'person': 'Физлицо (данные не хранятся)', 'unknown': 'Не указан'}
ENTREPRENEUR_MARK = '[индивидуальный предприниматель]'
PERSON_MARK = '[физическое лицо]'
STAGES = {'result': 'Заключение', 'registered': 'Новый объект', 'repeat': 'Повторная экспертиза', 'changed': 'Изменение сведений'}
# Conclusion fields whose change in the register is a 'changed' event, with their titles.
TRACKED = {'result': 'результат', 'issued_on': 'дата заключения', 'expertise_form': 'форма экспертизы',
           'expertise_object': 'объект экспертизы', 'object_name': 'наименование объекта', 'address': 'адрес',
           'functional_purpose': 'назначение', 'work_type': 'вид работ', 'developer_kind': 'застройщик',
           'developer_name': 'застройщик', 'developer_inn': 'ИНН застройщика', 'customer_inn': 'технический заказчик',
           'technical_error': 'исправление технической ошибки'}
FIELDS = ('registry_id', 'issued_on', 'registered_on', 'result', 'expertise_form', 'expertise_object', 'object_name', 'address',
          'municipality', 'cadastral_number', 'functional_purpose', 'object_class', 'work_type', 'developer_kind', 'developer_name',
          'developer_inn', 'developer_ogrn', 'customer_name', 'customer_inn', 'expert_name', 'expert_inn', 'budget_code',
          'technical_error', 'referenced_numbers')
DAYS = ('issued_on', 'registered_on')
# The export ends with a one-cell line «Дата и время генерации файла: 08.12.2026 19:04:59».
FOOTER_RE = re.compile(r'^\s*дата\s+и\s+время\s+генерации\s+файла\s*:', re.I)


# ---------------------------------------------------------------- columns of the open data export


@dataclass(frozen=True)
class Column:
    name: str
    title: str
    limit: int
    help: str
    aliases: tuple = ()


COLUMNS = (
    Column('registry_id', 'Идентификатор', 100, 'Идентификатор записи в реестре.'),
    Column('number', 'Номер заключения экспертизы', 100, 'Номер вида 66-2-1-3-012345-2026: по нему повторная загрузка обновляет '
                                                          'заключение, а не создаёт новое.', ('Номер заключения',)),
    Column('issued_on', 'Дата заключения экспертизы', 40, 'ДД.ММ.ГГГГ.', ('Дата заключения',)),
    Column('result', 'Результат проведенной экспертизы (положительное или отрицательное заключение экспертизы)', 100,
           'Положительное или отрицательное заключение.', ('Результат экспертизы', 'Результат')),
    Column('expertise_form', 'Форма экспертизы (государственная, негосударственная)', 100, 'Государственная или негосударственная.',
           ('Форма экспертизы',)),
    Column('expertise_object', 'Сведения об объекте экспертиз (проектная документация и(или) результаты инженерных изысканий)', 200,
           'Проектная документация, результаты инженерных изысканий или и то и другое.', ('Объект экспертизы',)),
    Column('region', 'Субъект РФ', 100, 'Загружаются только заключения Свердловской области.'),
    Column('region_code', 'Код субъекта РФ', 10, 'Код 66.'),
    Column('object', 'Наименование и адрес (местоположение) объекта капитального строительства, применительно к которому '
                     'подготовлена проектная документация', 4000, 'Наименование объекта, затем «Почтовый адрес: …».',
           ('Наименование и адрес объекта', 'Объект капитального строительства')),
    Column('functional_purpose', 'Функциональное назначение объекта', 500, 'Код и название по классификатору объектов.'),
    Column('budget_code', 'Уникальный код ОКС, присвоенный ГИИС «Электронный бюджет»', 100, 'Есть у объектов бюджетных инвестиций.'),
    Column('expert_org', 'Сведения об экспертной организации', 4000, 'Название и реквизиты экспертной организации.'),
    Column('expert_inn', 'ИНН экспертной организации', 30, 'ИНН экспертной организации.'),
    Column('developer', 'Сведения о застройщике, обеспечившем подготовку проектной документации', 4000,
           'Название и реквизиты застройщика: «ООО «…» (ОГРН: …, ИНН: …, …)». У ИП и физлиц сохраняется только вид лица.'),
    Column('preparer', 'Лицо, обеспечившее подготовку проектной документации в случаях, предусмотренных частями 1.1-1.3 статьи 48 '
                       'Градостроительного кодекса Российской Федерации', 4000, 'Используется, когда застройщик не указан.'),
    Column('customer', 'Сведения о техническом заказчике, обеспечившем подготовку проектной документации', 4000,
           'Технический заказчик: сохраняется только юрлицо.'),
    Column('technical_error', 'Сведения об исправлении технической ошибки в заключении экспертизы', 2000,
           'Исправление технической ошибки: при повторной загрузке даёт событие изменения сведений.'),
    Column('registered_on', 'Дата включения сведений в реестр', 40, 'ДД.ММ.ГГГГ.'),
    Column('work_type', 'Вид работ', 300, 'Строительство, реконструкция, капитальный ремонт…'),
)
COLUMN_INDEX = {c.name: c for c in COLUMNS}
# Without these the file is not an export of the register.
REQUIRED_COLUMNS = ('number', 'issued_on', 'object', 'developer')
ORG_COLUMNS = ('developer', 'preparer', 'customer')


def header_name(value):
    """Header cell folded for matching: case, ё, quotes, dashes and spaces do not matter."""
    value = str(value or '').replace('﻿', '').lower().replace('ё', 'е')
    value = re.sub(r'[«»"\'“”„]', '', value)
    value = re.sub(r'[‐-―−]', '-', value)
    return ' '.join(value.split())


def aliases():
    found = {}
    for column in COLUMNS:
        for name in (column.name, column.title, *column.aliases):
            found[header_name(name)] = column.name
    return found


# ---------------------------------------------------------------- cells


def fold(value):
    return re.sub(r'\s+', ' ', str(value or '').lower().replace('ё', 'е')).strip()


def cell(value, limit=1000):
    value = ' '.join(str(value or '').split())
    return None if not value or fold(value) in NO_DATA else value[:limit]


def parse_day(value):
    value = re.sub(r'[ T]\d{1,2}:\d{2}(:\d{2})?.*$', '', str(value or '').strip())
    for pattern in ('%d.%m.%Y', '%Y-%m-%d'):
        try:
            return datetime.strptime(value, pattern).date()
        except ValueError:
            continue
    raise ValueError(value)


def is_footer(cells):
    """The service line at the end of the export: only its first cell is filled."""
    return bool(cells) and bool(FOOTER_RE.match(cells[0] or '')) and not any(cells[1:])


def conclusion_url(number):
    """Card of the conclusion on the portal, for numbers of the current format only."""
    return CARD_URL + number if NUMBER_RE.fullmatch(number or '') else None


def normal_number(value):
    value = re.sub(r'\s+', '', str(value or '')).lstrip('№').upper()
    return value or None


def number_parts(number):
    """(region, form, result, object) of a number in the current format, None for an older one."""
    match = NUMBER_RE.fullmatch(number or '')
    if not match:
        return None
    region, form, result, kind = match.group(1, 2, 3, 4)
    return (region, 'state' if form == '1' else 'non_state', 'positive' if result == '1' else 'negative',
            {'1': 'surveys', '2': 'documentation', '3': 'documentation_and_surveys'}[kind])


def result_of(value):
    key = fold(value)
    if 'отрицат' in key:
        return 'negative'
    if 'положит' in key:
        return 'positive'
    return None


def form_of(value):
    key = fold(value)
    if 'негосударств' in key:
        return 'non_state'
    if 'государств' in key:
        return 'state'
    return None


def object_of(value):
    key = fold(value)
    documentation, surveys = 'проектн' in key, 'изыскан' in key
    if documentation and surveys:
        return 'documentation_and_surveys'
    if documentation:
        return 'documentation'
    if surveys:
        return 'surveys'
    return None


def region_of(values, number):
    code = (values.get('region_code') or '').strip()
    if not code:
        found = re.search(r'-\s*([0-9]{2})\s*$', values.get('region') or '')
        code = found.group(1) if found else ''
    parts = number_parts(number)
    return code or (parts[0] if parts else None)


# ---------------------------------------------------------------- object, place and class


ADDRESS_SPLIT_RE = re.compile(r',?\s*почтовый\s+адрес\s*:\s*', re.I)
OKTMO_RE = re.compile(r'\(\s*код\s+октмо\s*:?\s*[0-9]*\s*\)', re.I)
OBJECT_PREFIX_RE = re.compile(r'^(?:корректировк\w*(?:\s+проектн\w*\s+документаци\w*)?(?:\s+(?:по\s+)?объект\w*)?\s*:?\s*)')
# Words of the construction classifier the land use keywords do not know. Housing first: «жилой комплекс со встроенными
# помещениями общественного назначения» is housing.
EXTRA_CLASSES = (
    ('residential', r'многоквартирн|(?<!не)жил\w*\s+(?:дом|комплекс|квартал|застройк|здани|групп|район)|\bмкд\b|\bижс\b|общежити|'
                    r'индивидуальн\w*\s+жил'),
    ('industrial', r'производств|\bцех|завод|фабрик|склад|логистическ|промышлен'),
    ('infrastructure', r'\bдорог|\bулиц|\bмост|путепровод|тротуар|водопровод|водоотведен|канализац|газопровод|газоснабжен|'
                       r'теплосет|теплов\w*\s+сет|тепломагистрал|электросет|линии?\s+электропередач|\bлэп\b|\bкабельн|подстанц|'
                       r'котельн|очистн|полигон|сет\w*\s+(?:водо|тепло|газо|электро|инженерн)'),
    ('social', r'\bшкол|детск\w*\s+сад|\bсад\w*\s+на\s+\d+|поликлиник|больниц|фельдшерск|амбулатор|спортивн|бассейн|'
               r'\bклуб|библиотек|\bмузе|культурн\w*\s+наслед|храм|церк'),
    ('commercial', r'торгов|магазин|офис|гостиниц|бизнес-центр|автосалон|автосервис|автозаправ|\bазс\b'),
)


def split_object(value):
    """(name, address) of the object cell «Name, Почтовый адрес: 'Address'»."""
    value = cell(value, 4000)
    if not value:
        return None, None
    parts = ADDRESS_SPLIT_RE.split(value, maxsplit=1)
    name = parts[0].strip(' ,.')
    address = parts[1].strip(' \'"«»') if len(parts) > 1 else None
    return (name or None), (address or None)


def plain_address(address):
    """Address with «(Код ОКТМО: …)» marks turned into commas, the way land.municipality_from reads addresses."""
    return re.sub(r'\s*,\s*,', ',', OKTMO_RE.sub(', ', address or '')).strip(' ,')


def municipality_of(address, name=None):
    """Reference municipality of the object: by its address, then the part before the ОКТМО mark, then its name."""
    for text in (address, name):
        if not text:
            continue
        found = land.municipality_from(plain_address(text))
        if found:
            return found
        before = OKTMO_RE.split(text)[0] if OKTMO_RE.search(text) else ''
        last = before.split(',')[-1].strip() if before else ''
        known = canonical_municipality(re.sub(r'^(?:г\.?\s*|город\s+)', '', last)) if last else None
        if known:
            return known
    return None


def other_region(address):
    """Another subject named at the start of the address, else None."""
    for part in (address or '').split(','):
        key = fold(part)
        if not key or re.fullmatch(r'[0-9]{6}|россия|российская федерация|рф', key):
            continue
        if 'свердловск' in key:
            return None
        return part.strip() if re.search(r'(^|\W)(област[ьи]|обл|край|республик[аи]|автономн\w*\s+округ)(\W|$)|^(г\.?\s*)?(москва|санкт-петербург)$',
                                         key) else None
    return None


def object_class(purpose, name):
    """Class of the land use reference (industrial, commercial, residential…): the purpose by the classifier first, then the
    object name; within one text the keyword that comes first wins."""
    config = land.load_config()
    patterns = [(code, re.compile(pattern)) for code, pattern in EXTRA_CLASSES]
    patterns += [(c.code, re.compile('|'.join(f'(?:{k})' for k in c.keywords))) for c in config.classes if c.keywords]
    for value in (re.sub(r'^[0-9.]+\s*', '', purpose or ''), name):
        key = land.fold(value)
        if not key:
            continue
        best = None
        for code, pattern in patterns:
            match = pattern.search(key)
            if match and (best is None or match.start() < best[0]):
                best = (match.start(), code)
        if best:
            return best[1]
    return land.UNKNOWN


def scored(object_class_code):
    return land.load_config().scored(object_class_code)


# ---------------------------------------------------------------- organisations


@dataclass(frozen=True)
class Org:
    kind: str  # legal | public | entrepreneur | person | unknown
    name: str | None = None
    inn: str | None = None
    ogrn: str | None = None

    def stored(self):
        """The cell as it is kept in the import rows: a legal entity with its INN and OGRN, of others only the kind."""
        if self.kind == 'entrepreneur':
            return ENTREPRENEUR_MARK
        if self.kind == 'person':
            return PERSON_MARK
        requisites = ', '.join(f'{label}: {value}' for label, value in (('ОГРН', self.ogrn), ('ИНН', self.inn)) if value)
        return f'{self.name} ({requisites})' if requisites else (self.name or '')


ENTREPRENEUR_RE = re.compile(r'^(?:ип\b|индивидуальн\w*\s+предпринимател)', re.I)
# A legal form or a word that only an organisation has in its name: a noun, not an adjective of a street («Кооперативная»).
LEGAL_WORDS_RE = re.compile(
    r'(^|[^\w])(ооо|оао|зао|пао|нао|ао|муп|гуп|фгуп|гбу|гау|гку|мбу|мау|мку|фгбу|фгау|фгку|фку|фбу|ано|нко|тсж|тсн|снт|гк|мбоу|'
    r'маоу|мбдоу|мадоу|мкоу|мкдоу|гбоу|гаоу|гбуз|гауз)([^\w]|$)|(^|[^\w])(обществ|товариществ|кооператив|предприяти|учреждени|'
    r'корпораци|ассоциаци|партнерств|администраци|министерств|департамент|комитет|управлени|дирекци|агентств|фонд|холдинг|'
    r'университет|институт|академи|колледж|епархи|организаци|компани)(?:а|о|у|е|я|и|ю|й|ом|ем|ой|ей|ам|ям|ами|ями|ах|ях|ов)?(?!\w)')
# A commercial organisation by its legal form: never a public body or an institution, whatever its name says.
COMMERCIAL_RE = re.compile(
    r'(^|[^\w])(ооо|оао|зао|пао|нао|ао)([^\w]|$)|обществ\w*\s+с\s+ограниченн\w*\s+ответственност|акционерн\w*\s+обществ|'
    r'(?:полн|коммандитн|хозяйственн)\w*\s+(?:товариществ|обществ)')
QUOTED_RE = re.compile(r'[«"“„].*[»"”]')
FULL_NAME_RE = re.compile(r'^[^\W\d_]+(?:-[^\W\d_]+)?\s+[^\W\d_]+\s+[^\W\d_]+(?:вич|вна|ична|чна|оглы|кызы)$')
# Names in the object text and the technical error fix: an entrepreneur after «ИП» (also a bare surname), a full name in
# capitals; the other forms are replaced by imports.scrub_text.
ENTREPRENEUR_TEXT_MARK = '[ИП]'
ENTREPRENEUR_NAME_RE = re.compile(
    r'(?<![\w\[])(?i:ип|и\.\s?п\.|индивидуальн\w*\s+предпринимател\w*|глав\w*\s+(?:кфх|к\(ф\)х|крестьянск\w*\s+\(?фермерск\w*\)?'
    r'\s+хозяйств\w*))\s*:?\s+(?:\[ФИО\]|[«"]?[А-ЯЁа-яё]+(?:-[А-ЯЁа-яё]+)?[»"]?(?:\s*[А-ЯЁ]\.\s?(?:[А-ЯЁ]\.)?|'
    r'\s+[А-ЯЁа-яё]+\s+[А-ЯЁа-яё]+(?i:вич|вна|ична|чна|оглы|кызы)(?!\w))?)')
UPPER_NAME_RE = re.compile(r'(?<!\w)[А-ЯЁ]{2,}(?:-[А-ЯЁ]{2,})?\s+[А-ЯЁ]{2,}\s+[А-ЯЁ]{2,}(?:ВИЧ|ВНА|ИЧНА|ЧНА|ОГЛЫ|КЫЗЫ)(?!\w)')
PERSONAL_MARKS = ('[телефон]', '[e-mail]', '[ФИО]', ENTREPRENEUR_TEXT_MARK)
TEXT_TITLES = {'object': 'Наименование объекта', 'technical_error': 'Исправление технической ошибки'}
PUBLIC_RE = re.compile(
    r'(^|[^\w])(гку|мку|фку|фгку|гбу|мбу|фгбу|гау|мау|фгау|фбу|мбоу|маоу|мбдоу|мадоу|мкоу|мкдоу|гбоу|гаоу|гбуз|гауз)([^\w]|$)|'
    r'учреждени|администраци|министерств|департамент|^комитет|управлени\w*\s+(?:капитального|строительства|архитектур|'
    r'образовани|жилищн|городского)|федеральн\w*\s+агентств|органы?\s+местного\s+самоуправлени|муниципальн\w*\s+образовани|'
    r'^фонд\s+(?:развития|содействия|капитального)|региональн\w*\s+фонд|дирекци\w*\s+(?:единого|заказчика|капитального)')
REQUISITES_RE = re.compile(r'\((?=\s*(?:огрн|огрнип|инн|кпп|снилс|октмо)\s*:)', re.I)


def requisites_block(value):
    """(name, requisites) of «Name (ОГРН: …, ИНН: …, …, АДРЕС: … (Код ОКТМО: …) …)»; only the first organisation counts."""
    match = REQUISITES_RE.search(value)
    if not match:
        return value.strip(), ''
    depth, end = 0, len(value)
    for position in range(match.start(), len(value)):
        if value[position] == '(':
            depth += 1
        elif value[position] == ')':
            depth -= 1
            if depth == 0:
                end = position
                break
    return value[:match.start()].strip(' ,;'), value[match.start() + 1:end]


def parse_org(value):
    """Org of a cell of the export or of its stored form; None when the cell is empty or «Нет данных»."""
    value = cell(value, 4000)
    if not value:
        return None
    if value == ENTREPRENEUR_MARK:
        return Org('entrepreneur')
    if value == PERSON_MARK:
        return Org('person')
    name, requisites = requisites_block(value)
    inn = re.search(r'(?:^|[^\w])инн\s*:\s*([0-9]{10,12})(?![0-9])', requisites, re.I)
    ogrn = re.search(r'(?:^|[^\w])огрн\s*:\s*([0-9]{13})(?![0-9])', requisites, re.I)
    key = fold(name)
    if ENTREPRENEUR_RE.search(key) or (inn and len(inn.group(1)) == 12) or re.search(r'огрнип\s*:', requisites, re.I):
        return Org('entrepreneur')
    inn = inn.group(1) if inn and valid_inn(inn.group(1)) else None
    ogrn = ogrn.group(1) if ogrn and valid_ogrn(ogrn.group(1)) else None
    # The name without what may follow it (an address after a comma or in brackets).
    head = re.split(r'[,(]', key, maxsplit=1)[0].strip()
    words = head.split()
    named = bool(words) and FULL_NAME_RE.match(' '.join(words[:3])) and not LEGAL_WORDS_RE.search(words[0])
    if named or (not LEGAL_WORDS_RE.search(head) and not (inn or ogrn)):
        # Starts with a full name, or no legal form and no requisites: a private person, nothing of them is kept.
        return Org('person') if key else None
    commercial = COMMERCIAL_RE.search(QUOTED_RE.sub(' ', key))
    kind = 'legal' if commercial or not PUBLIC_RE.search(key) else 'public'
    return Org(kind, name=name[:500] or None, inn=inn, ogrn=ogrn)


def scrub_people(value, scrub_text):
    """Free text of the export with entrepreneurs' and persons' names, phones and e-mails replaced; idempotent."""
    value = ENTREPRENEUR_NAME_RE.sub(ENTREPRENEUR_TEXT_MARK, value)
    value = UPPER_NAME_RE.sub('[ФИО]', value)
    return scrub_text(value, names=True)


def scrub_values(values, scrub_text):
    """Cells of a row before anything is stored: organisations shortened to name and requisites, of entrepreneurs and persons
    only the kind; names, phones and e-mails replaced in the object text and the technical error fix. Same cells scrubbed
    again stay the same, with the same notes."""
    warnings = []
    for name in ORG_COLUMNS:
        if name not in values:
            continue
        org = parse_org(values[name])
        if org is None:
            del values[name]
            continue
        values[name] = org.stored()
        if org.kind in ('entrepreneur', 'person') and name != 'customer':
            warnings.append(f'{COLUMN_INDEX[name].title[:40]}…: {DEVELOPERS[org.kind]}')
    if values.get('expert_org'):
        # Kept in the same form as the other organisations: checked again at confirmation it reads the same.
        org = parse_org(values['expert_org'])
        values['expert_org'] = org.stored() if org and org.kind in ('legal', 'public') and org.name else ''
        if not values['expert_org']:
            del values['expert_org']
    for name, title in TEXT_TITLES.items():
        if values.get(name):
            values[name] = scrub_people(values[name], scrub_text)
            if any(mark in values[name] for mark in PERSONAL_MARKS):
                warnings.append(f'{title}: ФИО, телефоны и e-mail заменены, они не сохраняются')
    return warnings


def identifiers(values):
    """INN and OGRN of a row's organisations: synthetic example rows are recognised by them."""
    return [value for name in (*ORG_COLUMNS, 'expert_inn') for value in re.findall(r'[0-9]{10,15}', values.get(name) or '')]


# ---------------------------------------------------------------- one row


def check_row(values, titles, today=None):
    """(EventItem or None, errors, warnings) for the scrubbed cells of one row of the export."""
    today = today or datetime.now(TZ).date()
    errors, warnings = [], []
    for name, value in values.items():
        column = COLUMN_INDEX.get(name)
        if column and len(value) > column.limit:
            errors.append(f'{column.title[:60]}: длиннее {column.limit} символов')
    number = normal_number(values.get('number'))
    if not number:
        errors.append('нет номера заключения экспертизы')
    elif not re.fullmatch(r'[0-9A-ZА-Я][0-9A-ZА-Я./-]{4,60}', number):
        errors.append('номер заключения не похож на номер ЕГРЗ (вида 66-2-1-3-012345-2026)')
    parts = number_parts(number)
    region = region_of(values, number)
    if region and region != REGION:
        errors.append(f'заключение другого региона (код {region[:4]}): загружаются только объекты Свердловской области')
    days = {}
    for name in DAYS:
        if not values.get(name):
            continue
        try:
            day = parse_day(values[name])
        except ValueError:
            (errors if name == 'issued_on' else warnings).append(f'{COLUMN_INDEX[name].title}: дата не в формате ДД.ММ.ГГГГ')
            continue
        if day < date(2000, 1, 1) or day > today:
            (errors if name == 'issued_on' else warnings).append(f'{COLUMN_INDEX[name].title}: дата раньше 2000 года или в будущем')
        else:
            days[name] = day
    if not values.get('issued_on'):
        errors.append('нет даты заключения экспертизы')
    result = result_of(values.get('result')) or (parts[2] if parts else None)
    if result is None:
        errors.append('не указан результат экспертизы (положительное или отрицательное заключение)')
    elif parts and values.get('result') and result_of(values['result']) != parts[2]:
        warnings.append('результат в номере заключения и в колонке результата различаются: взят из колонки')
    form = form_of(values.get('expertise_form')) or (parts[1] if parts else None)
    kind = object_of(values.get('expertise_object')) or (parts[3] if parts else None)
    name, address = split_object(values.get('object'))
    if not name:
        errors.append('нет наименования объекта')
    place = other_region(plain_address(address))
    if place:
        errors.append(f'объект в другом регионе ({place[:60]}): загружаются только объекты Свердловской области')
    municipality = municipality_of(address, name)
    known_place = bool(municipality) and canonical_municipality(municipality) == municipality
    if address and not municipality:
        warnings.append('муниципалитет по адресу не определён')
    elif municipality and not known_place:
        warnings.append(f'муниципалитет «{municipality[:60]}» не найден в справочнике области: событие уйдёт на ручную проверку')
    purpose = cell(values.get('functional_purpose'), 500)
    klass = object_class(purpose, name)
    developer = parse_org(values.get('developer')) or parse_org(values.get('preparer')) or Org('unknown')
    customer = parse_org(values.get('customer'))
    if customer and customer.kind not in ('legal', 'public'):
        customer = None
    expert = parse_org(values.get('expert_org'))
    expert_inn = re.sub(r'\D', '', values.get('expert_inn') or '') or (expert.inn if expert else None)
    if errors:
        return None, errors, warnings
    linkable = developer.kind == 'legal' and bool(developer.inn) and scored(klass)
    reason = None
    if not scored(klass):
        reason = 'жилая застройка'
    elif developer.kind == 'public':
        reason = 'застройщик — орган власти или учреждение'
    elif developer.kind in ('entrepreneur', 'person'):
        reason = 'застройщик — ИП или физлицо'
    elif not developer.inn:
        reason = 'нет ИНН застройщика'
    if reason:
        warnings.append(f'событие контекстное ({reason}): с компанией не связывается')
    if linkable:
        code = 'project_expertise' if result == 'positive' else 'project_expertise_negative'
    else:
        code = 'project_expertise_context'
    own = developer if developer.kind in ('legal', 'public') else Org(developer.kind)
    technical_error = cell(values.get('technical_error'), 2000)
    referenced = sorted({n for n in ANY_NUMBER_RE.findall(' '.join(filter(None, (technical_error, values.get('object'))))) if n != number})
    conclusion = {
        'number': number, 'registry_id': cell(values.get('registry_id'), 100), 'issued_on': iso(days.get('issued_on')),
        'registered_on': iso(days.get('registered_on')), 'result': result, 'expertise_form': form, 'expertise_object': kind,
        'object_name': name[:1000], 'address': (address or '')[:1000] or None, 'municipality': municipality,
        'cadastral_number': land.cadastral_in(values.get('object')), 'functional_purpose': purpose, 'object_class': klass,
        'work_type': cell(values.get('work_type'), 300), 'developer_kind': own.kind, 'developer_name': own.name,
        'developer_inn': own.inn if own.inn and len(own.inn) == 10 else None, 'developer_ogrn': own.ogrn,
        'customer_name': customer.name if customer else None,
        'customer_inn': customer.inn if customer and customer.inn and len(customer.inn) == 10 else None,
        'expert_name': expert.name if expert and expert.kind in ('legal', 'public') else None,
        'expert_inn': expert_inn if valid_inn(expert_inn) else None,
        'budget_code': cell(values.get('budget_code'), 100), 'technical_error': technical_error, 'referenced_numbers': referenced}
    form_title = {'state': 'государственной', 'non_state': 'негосударственной'}.get(form, '')
    title = f'{RESULTS[result]} заключение {form_title + " " if form_title else ""}экспертизы: {name}'
    metrics = tuple({'name': key, 'title': title_, 'value': value} for key, title_, value in (
        ('registered_on', 'Включено в реестр', iso(days.get('registered_on'))),
        ('expertise_object', 'Объект экспертизы', OBJECTS.get(kind)), ('object_class', 'Назначение', land.load_config().class_title(klass)))
        if value)
    raw = {'template': 'egrz', **{key: value for key, value in conclusion.items() if value not in (None, [])},
           **({'context': reason} if reason else {})}
    item = EventItem(event_type=code, title=title[:500], external_id=number, company_name=own.name, inn=own.inn, ogrn=own.ogrn,
                     municipality=municipality, address=address, cadastral_number=conclusion['cadastral_number'],
                     location_precision='municipality' if known_place else None, event_date=days.get('issued_on'),
                     status=f'{RESULTS[result]} заключение', metrics=metrics, url=conclusion_url(number), raw=raw,
                     details_kind='construction', details=conclusion)
    return item, errors, warnings


# ---------------------------------------------------------------- store (details writers)


def object_key(name):
    key = fold(name)
    key = OBJECT_PREFIX_RE.sub('', key)
    return re.sub(r'[\W_]+', ' ', key).strip()


def address_key(address):
    return re.sub(r'[\W_]+', ' ', fold(plain_address(address))).strip()


def project_key(conclusion):
    """Same developer, place and object. An organisation is known by its INN, else its name, its object by the name within
    the municipality. Of entrepreneurs and persons no name is kept, so theirs are grouped only on one plot (cadastral number)
    or at one address with the same object name; without a place each conclusion is an object of its own."""
    name = object_key(conclusion.get('object_name'))
    if conclusion.get('developer_inn') or conclusion.get('developer_name'):
        who = 'inn:' + conclusion['developer_inn'] if conclusion.get('developer_inn') else 'name:' + object_key(conclusion['developer_name'])
        return sha256({'developer': who, 'municipality': fold(conclusion.get('municipality')), 'object': name})[:32]
    place = conclusion.get('cadastral_number') or address_key(conclusion.get('address'))
    if not place:
        return sha256({'number': conclusion['number']})[:32]
    return sha256({'developer': conclusion.get('developer_kind') or 'unknown', 'place': place, 'object': name})[:32]


def column_value(name, value):
    if name in DAYS:
        return land.as_day(value)
    if name == 'referenced_numbers':
        return list(value or [])
    return value


def state_of(record):
    return {name: (iso(getattr(record, name)) if name in DAYS else getattr(record, name)) for name in TRACKED}


def order_key(record):
    return (record.issued_on or date.max, record.number)


def recompute(db, project):
    """Counters and the description of a project from its conclusions; the latest conclusion describes it. A project left
    without conclusions is removed. Returns the conclusions in order."""
    records = sorted(db.scalars(select(ConstructionConclusionRecord).where(ConstructionConclusionRecord.project_id == project.id)
                                .execution_options(populate_existing=True)), key=order_key)
    if not records:
        db.delete(project)
        db.flush()
        return []
    latest = records[-1]
    project.conclusions = len(records)
    days = [r.issued_on for r in records if r.issued_on]
    project.first_conclusion_on, project.last_conclusion_on = (min(days), max(days)) if days else (None, None)
    project.latest_number, project.latest_result = latest.number, latest.result
    for name in ('object_name', 'address', 'municipality', 'functional_purpose', 'object_class', 'work_type', 'developer_kind',
                 'developer_name', 'developer_inn', 'developer_ogrn'):
        setattr(project, name, getattr(latest, name))
    project.updated_at = datetime.now(timezone.utc)
    return records


def derived_item(code, title, external_id, record, day, details):
    own = record.developer_kind in ('legal', 'public')
    return EventItem(event_type=code, title=title[:500], external_id=external_id, company_name=record.developer_name if own else None,
                     inn=record.developer_inn if own else None, ogrn=record.developer_ogrn if own else None,
                     municipality=record.municipality, address=record.address, cadastral_number=record.cadastral_number,
                     location_precision='municipality' if record.municipality and canonical_municipality(record.municipality)
                     == record.municipality else None, event_date=day, status=STAGES[details['stage']],
                     url=conclusion_url(record.number), raw={'template': 'egrz', 'number': record.number, 'stage': details['stage']},
                     details_kind='construction_link', details=details)


def retract(db, source_id, external_ids):
    """Removes project events that no longer hold. They are context events derived from the conclusions, never linked to
    cards, and come back as new ones when they hold again."""
    db.execute(delete(EventRecord).where(EventRecord.source_id == source_id,
                                         EventRecord.dedup_key.in_(['id:' + value for value in external_ids])))


def rebuild(db, source_id, project, current=None):
    """The project's own events from its conclusions in order: 'registered' for the first, 'repeat' for each later one, and
    the repeat flags. A conclusion that became the first loses its repeat event, a project left without conclusions is removed
    with its 'registered' event. Returns the items to upsert; `current` is the conclusion just saved."""
    key = project.project_key
    records = recompute(db, project)
    if not records:
        retract(db, source_id, [f'project:{key}:registered'])
        return []
    first = records[0]
    items = [derived_item('construction_project_registered', f'Новый объект в реестре экспертизы: {first.object_name}',
                          f'project:{key}:registered', first, first.issued_on,
                          {'project_id': project.id, 'conclusion_id': first.id, 'stage': 'registered'})]
    if first.is_repeat:
        retract(db, source_id, [f'{first.number}:repeat'])
        first.is_repeat = False
    for item in records[1:]:
        if not item.is_repeat or item.id == current:
            items.append(derived_item('project_expertise_repeat', f'Повторная экспертиза объекта ({RESULTS[item.result].lower()} '
                                      f'заключение {item.number}): {item.object_name}', f'{item.number}:repeat', item, item.issued_on,
                                      {'project_id': project.id, 'conclusion_id': item.id, 'stage': 'repeat'}))
        item.is_repeat = True
    return items


def save_conclusion(db, event_id, details):
    """Called by events.upsert_events for a new or changed conclusion event: stores the conclusion, finds or creates its
    project and adds the project's events (new object, repeat expertise, changed data) through upsert_events."""
    source_id = db.scalar(select(EventRecord.source_id).where(EventRecord.id == event_id))
    values = {name: column_value(name, details.get(name)) for name in FIELDS}
    number = details['number']
    record = db.scalar(select(ConstructionConclusionRecord).filter_by(source_id=source_id, number=number).with_for_update()
                       .execution_options(populate_existing=True))
    before = state_of(record) if record else None
    project = None
    if values['referenced_numbers']:
        project_id = db.scalar(select(ConstructionConclusionRecord.project_id).where(
            ConstructionConclusionRecord.source_id == source_id, ConstructionConclusionRecord.number.in_(values['referenced_numbers']))
            .order_by(ConstructionConclusionRecord.issued_on).limit(1))
        project = db.get(ConstructionProjectRecord, project_id) if project_id else None
    if project is None:
        key = project_key(details)
        db.execute(insert(ConstructionProjectRecord).values(source_id=source_id, project_key=key, object_name=values['object_name'] or '')
                   .on_conflict_do_nothing(index_elements=['source_id', 'project_key']))
        project = db.scalar(select(ConstructionProjectRecord).filter_by(source_id=source_id, project_key=key).with_for_update()
                            .execution_options(populate_existing=True))
    previous_project = record.project_id if record else None
    now = datetime.now(timezone.utc)
    if record is None:
        record = ConstructionConclusionRecord(source_id=source_id, number=number, project_id=project.id, **values)
        db.add(record)
    else:
        for name, value in values.items():
            setattr(record, name, value)
        record.project_id, record.updated_at = project.id, now
    db.flush()
    db.execute(insert(ConstructionEventRecord).values(event_id=event_id, project_id=project.id, conclusion_id=record.id, stage='result')
               .on_conflict_do_update(index_elements=['event_id'], set_={'project_id': project.id, 'conclusion_id': record.id,
                                                                         'stage': 'result'}))
    items = []
    if previous_project and previous_project != project.id:
        # Another object now (its name, place or developer corrected): the conclusion's events follow it, the old object
        # is rebuilt without it.
        db.execute(update(ConstructionEventRecord).where(ConstructionEventRecord.conclusion_id == record.id,
                                                         ConstructionEventRecord.stage != 'registered').values(project_id=project.id))
        old = db.get(ConstructionProjectRecord, previous_project)
        if old is not None:
            items += rebuild(db, source_id, old)
    items += rebuild(db, source_id, project, record.id)
    after = state_of(record)
    if before is not None and before != after:
        changed = sorted({TRACKED[name] for name in TRACKED if before.get(name) != after.get(name)})
        digest = sha256(after)[:12]
        items.append(derived_item('construction_project_changed', f'Изменены сведения о заключении {number} '
                                  f'({", ".join(changed)}): {record.object_name}', f'{number}:changed:{digest}', record,
                                  datetime.now(TZ).date(), {'project_id': project.id, 'conclusion_id': record.id, 'stage': 'changed',
                                                            'fields': changed}))
    db.flush()
    upsert_events(db, source_id, items)


def save_link(db, event_id, details):
    """Ties a project event (new object, repeat, change) to its project and conclusion."""
    values = {'project_id': int(details['project_id']), 'conclusion_id': details.get('conclusion_id'), 'stage': details['stage']}
    if not db.get(ConstructionProjectRecord, values['project_id']):
        return
    db.execute(insert(ConstructionEventRecord).values(event_id=event_id, **values)
               .on_conflict_do_update(index_elements=['event_id'], set_=values))


register_details('construction', save_conclusion)
register_details('construction_link', save_link)


# ---------------------------------------------------------------- API


def class_title(code):
    return land.load_config().class_title(code)


def project_out(record):
    return ConstructionProject(
        id=record.id, sourceId=record.source_id, objectName=record.object_name, address=record.address, municipality=record.municipality,
        functionalPurpose=record.functional_purpose, objectClass=record.object_class, objectClassTitle=class_title(record.object_class),
        scored=scored(record.object_class), workType=record.work_type, developerKind=record.developer_kind,
        developerKindTitle=DEVELOPERS.get(record.developer_kind, record.developer_kind), developerName=record.developer_name,
        developerInn=record.developer_inn, developerOgrn=record.developer_ogrn, conclusionCount=record.conclusions,
        firstConclusionOn=iso(record.first_conclusion_on), lastConclusionOn=iso(record.last_conclusion_on),
        latestNumber=record.latest_number, latestResult=record.latest_result,
        latestResultTitle=RESULTS.get(record.latest_result) if record.latest_result else None,
        firstSeenAt=iso(record.first_seen_at), updatedAt=iso(record.updated_at))


def conclusion_out(record):
    return ConstructionConclusion(
        id=record.id, number=record.number, issuedOn=iso(record.issued_on), registeredOn=iso(record.registered_on), result=record.result,
        resultTitle=RESULTS.get(record.result, record.result), expertiseForm=record.expertise_form,
        expertiseFormTitle=FORMS.get(record.expertise_form), expertiseObject=record.expertise_object,
        expertiseObjectTitle=OBJECTS.get(record.expertise_object), objectName=record.object_name, address=record.address,
        municipality=record.municipality, cadastralNumber=record.cadastral_number, functionalPurpose=record.functional_purpose,
        objectClass=record.object_class, objectClassTitle=class_title(record.object_class), workType=record.work_type,
        developerKind=record.developer_kind, developerName=record.developer_name, developerInn=record.developer_inn,
        customerName=record.customer_name, customerInn=record.customer_inn, expertName=record.expert_name, expertInn=record.expert_inn,
        budgetCode=record.budget_code, technicalError=record.technical_error, isRepeat=record.is_repeat,
        url=conclusion_url(record.number), firstSeenAt=iso(record.first_seen_at), updatedAt=iso(record.updated_at))


def list_projects(db, object_class_code=None, result=None, municipality=None, q=None, scored_only=None, developer_inn=None,
                  repeat=None, source=None, limit=50, offset=0):
    conditions = []
    if object_class_code:
        conditions.append(ConstructionProjectRecord.object_class == object_class_code)
    if result:
        conditions.append(ConstructionProjectRecord.latest_result == result)
    if source:
        conditions.append(ConstructionProjectRecord.source_id == source)
    if developer_inn:
        conditions.append(ConstructionProjectRecord.developer_inn == developer_inn)
    if municipality:
        known = canonical_municipality(municipality)
        conditions.append(ConstructionProjectRecord.municipality == known if known else
                          folded(ConstructionProjectRecord.municipality).like(escape_like(fold(municipality))))
    if q:
        pattern = escape_like(fold(q))
        numbers = select(ConstructionConclusionRecord.project_id).where(ConstructionConclusionRecord.number.like(escape_like(q.strip())))
        conditions.append(or_(folded(ConstructionProjectRecord.object_name).like(pattern), folded(ConstructionProjectRecord.address).like(pattern),
                              folded(ConstructionProjectRecord.developer_name).like(pattern),
                              ConstructionProjectRecord.developer_inn == q.strip(), ConstructionProjectRecord.id.in_(numbers)))
    if scored_only is not None:
        unscored = [c.code for c in land.load_config().classes if not c.scored]
        conditions.append(ConstructionProjectRecord.object_class.not_in(unscored) if scored_only else
                          ConstructionProjectRecord.object_class.in_(unscored))
    if repeat is not None:
        conditions.append(ConstructionProjectRecord.conclusions > 1 if repeat else ConstructionProjectRecord.conclusions <= 1)
    limit = max(1, min(limit, 200))
    total = db.scalar(select(func.count()).select_from(ConstructionProjectRecord).where(*conditions))
    records = db.scalars(select(ConstructionProjectRecord).where(*conditions)
                         .order_by(ConstructionProjectRecord.last_conclusion_on.desc().nulls_last(), ConstructionProjectRecord.id.desc())
                         .limit(limit).offset(offset))
    return ConstructionProjectPage(items=[project_out(r) for r in records], total=total, limit=limit, offset=offset)


def project_events(db, project_id):
    titles = dict(db.execute(select(EventTypeRecord.code, EventTypeRecord.title)).all())
    rows = db.execute(select(EventRecord, ConstructionEventRecord.stage, ConstructionConclusionRecord.number)
                      .join(ConstructionEventRecord, ConstructionEventRecord.event_id == EventRecord.id)
                      .outerjoin(ConstructionConclusionRecord, ConstructionConclusionRecord.id == ConstructionEventRecord.conclusion_id)
                      .where(ConstructionEventRecord.project_id == project_id)
                      .order_by(EventRecord.event_date.asc().nulls_last(), EventRecord.id))
    return [ConstructionEvent(id=e.id, type=e.event_type, typeTitle=titles.get(e.event_type, e.event_type), stage=stage, title=e.title,
                              eventDate=iso(e.event_date), status=e.status, companyName=e.company_name, inn=e.inn,
                              processingStatus=e.processing_status, conclusionNumber=number) for e, stage, number in rows]


def get_project(db, project_id):
    record = db.get(ConstructionProjectRecord, project_id)
    if record is None:
        raise NotFound('Объект не найден.')
    conclusions = sorted(db.scalars(select(ConstructionConclusionRecord).where(ConstructionConclusionRecord.project_id == record.id)),
                         key=order_key)
    return ConstructionProjectDetail(**project_out(record).model_dump(), conclusions=[conclusion_out(c) for c in conclusions],
                                     events=project_events(db, record.id), registryUrl=REGISTRY_URL)


def project_for_event(db, event_id):
    record = db.scalar(select(ConstructionProjectRecord).join(ConstructionEventRecord, ConstructionEventRecord.project_id ==
                                                              ConstructionProjectRecord.id).where(ConstructionEventRecord.event_id == event_id))
    return project_out(record) if record else None


def construction_stats(db):
    """Per register source: objects, conclusions, positive and negative ones, objects with repeat expertise, housing, objects
    whose developer has an INN."""
    unscored = [c.code for c in land.load_config().classes if not c.scored]
    projects = {row[0]: row[1:] for row in db.execute(text(
        'SELECT source_id, count(*), count(*) FILTER (WHERE conclusions > 1), count(*) FILTER (WHERE object_class = ANY(:unscored)), '
        'count(*) FILTER (WHERE developer_inn IS NOT NULL) FROM construction_projects GROUP BY source_id'), {'unscored': unscored})}
    conclusions = {row[0]: row[1:] for row in db.execute(text(
        "SELECT source_id, count(*), count(*) FILTER (WHERE result = 'positive'), count(*) FILTER (WHERE result = 'negative') "
        'FROM construction_conclusions GROUP BY source_id'))}
    result = {}
    for source_id in {*projects, *conclusions}:
        count, repeats, residential, with_inn = projects.get(source_id, (0, 0, 0, 0))
        total, positive, negative = conclusions.get(source_id, (0, 0, 0))
        result[source_id] = {'projects': count, 'conclusions': total, 'positive': positive, 'negative': negative, 'repeats': repeats,
                             'residential': residential, 'withInn': with_inn}
    return result
