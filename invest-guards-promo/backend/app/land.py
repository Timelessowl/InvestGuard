"""Land plots and real estate of public auctions: property types, land use classes by the Rosreestr classifier of permitted
use (ВРИ), municipality from an address, and the lot store fed by ГИС Торги events (sources/torgi.py).

A lot is one row of land_lots kept up to date by its events (publication, change, cancellation, result, contract), each
event is tied to it in land_lot_events. Residential lots (land_use_class 'residential') are stored but never produce
company events: they are context for the analyst, not investment signals."""
import os
import re
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr
from sqlalchemy import func, or_, select, text
from sqlalchemy.dialects.postgresql import insert

from .common import TZ
from .database import ROOT, EventRecord, EventTypeRecord, LandLotEventRecord, LandLotExclusionRecord, LandLotRecord
from .events import escape_like, folded, iso, register_details
from .geo import canonical_municipality, exact_municipality
from .schemas import LandLot, LandLotDetail, LandLotEvent, LandLotPage
from .service import NotFound

CONFIG_PATH = ROOT / 'seed/land_use_categories.json'
UNKNOWN = 'unknown'
UNKNOWN_TITLE = 'Назначение не указано'
CADASTRAL_RE = re.compile(r'(?<![\d:])(\d{2}:\d{2}:\d{6,7}:\d{1,9})(?![\d:])')
VRI_CODE_RE = re.compile(r'\d{1,2}(?:\.\d{1,2}){0,3}')
# ОКЕИ: м², тыс. м², га, км², м² общей площади
AREA_UNITS = {'055': Decimal(1), '058': Decimal(1000), '059': Decimal(10000), '061': Decimal(1_000_000), '081': Decimal(1)}
AREA_TEXT_RE = re.compile(r'площад\w*\s*(?:[-–:]|составляет)?\s*(\d[\d\s]*(?:[.,]\d+)?)\s*(кв\.?\s*м|м2|м²|кв\.?\s*метр|га\b|гектар)', re.I)
# finished: the protocol names no winner (no admitted participants or nobody bid); a winner of any kind is 'awarded'.
STATUS_TITLES = {'published': 'Опубликован', 'cancelled': 'Отменён', 'finished': 'Торги не состоялись',
                 'awarded': 'Определён победитель', 'contract': 'Заключён договор'}
STATUS_RANK = {'published': 0, 'cancelled': 1, 'finished': 2, 'awarded': 2, 'contract': 3}
STAGES = ('published', 'changed', 'cancelled', 'result', 'contract', 'participation')
LOT_FIELDS = ('notice_version', 'title', 'bidding_type_code', 'bidding_type', 'bidding_form', 'deal_type', 'property_type', 'category',
              'land_category', 'vri_code', 'vri_text', 'land_use_class', 'region_code', 'municipality', 'address', 'cadastral_number',
              'area_m2', 'start_price', 'price_unit', 'lease_years', 'organizer_code', 'organizer_name', 'organizer_inn', 'published_at',
              'bid_end_at', 'auction_at', 'url')
OUTCOME_FIELDS = ('winner_kind', 'winner_name', 'winner_inn', 'final_price', 'contract_number', 'contract_date', 'contract_price',
                  'auction_end_at')
NUMBERS = {'area_m2', 'start_price', 'lease_years', 'final_price', 'contract_price'}
MOMENTS = {'published_at', 'bid_end_at', 'auction_at', 'auction_end_at'}
LIMITS = {'title': 1000, 'address': 1000, 'vri_text': 500, 'organizer_name': 500, 'winner_name': 500, 'bidding_type': 300, 'url': 2000}
DEALS = {'sale', 'lease', 'development', 'concession', 'other'}  # the CHECK of land_lots.deal_type


# ---------------------------------------------------------------- configuration


class LandClass(BaseModel):
    model_config = ConfigDict(extra='forbid')
    code: str = Field(pattern=r'^[a-z_]{2,32}$')
    title: str
    scored: bool = True  # False: stored and shown, never an investment signal (residential)
    vri: list[str] = Field(default_factory=list)  # classifier code prefixes: '6' covers 6.0–6.12, '3.1' only 3.1.x
    keywords: list[str] = Field(default_factory=list)  # regular expressions over lowercase text with ё → е
    zones: list[str] = Field(default_factory=list)  # substrings of territorial zone codes of the source


class PropertyType(BaseModel):
    model_config = ConfigDict(extra='forbid')
    code: str = Field(pattern=r'^[a-z_]{2,32}$')
    title: str
    land: bool = False
    categories: list[str] = Field(min_length=1)  # property categories of ГИС Торги


class Config(BaseModel):
    model_config = ConfigDict(extra='forbid')
    classes: list[LandClass] = Field(min_length=1)
    propertyTypes: list[PropertyType] = Field(min_length=1)
    deals: dict[str, str]
    biddingDeals: dict[str, str] = Field(default_factory=dict)
    excludedBiddingTypes: list[str] = Field(default_factory=list)
    _patterns: list = PrivateAttr(default_factory=list)
    _categories: dict = PrivateAttr(default_factory=dict)
    _prefixes: list = PrivateAttr(default_factory=list)

    def model_post_init(self, context):
        self._patterns = [(c.code, re.compile('|'.join(f'(?:{k})' for k in c.keywords))) for c in self.classes if c.keywords]
        self._categories = {category: p.code for p in self.propertyTypes for category in p.categories}
        self._prefixes = sorted(((prefix.split('.'), c.code) for c in self.classes for prefix in c.vri), key=lambda item: -len(item[0]))

    def class_title(self, code):
        return next((c.title for c in self.classes if c.code == code), UNKNOWN_TITLE)

    def scored(self, code):
        return next((c.scored for c in self.classes if c.code == code), True)

    def property_type(self, category):
        return self._categories.get(str(category or '').strip())

    def property_title(self, code):
        return next((p.title for p in self.propertyTypes if p.code == code), 'Объект торгов')

    def is_land(self, code):
        return next((p.land for p in self.propertyTypes if p.code == code), False)

    def deal_title(self, code):
        return self.deals.get(code, self.deals.get('other', 'Торги'))

    def by_vri(self, code):
        found = VRI_CODE_RE.search(str(code or ''))
        if not found:
            return None
        parts = found.group(0).split('.')
        return next((klass for prefix, klass in self._prefixes if parts[:len(prefix)] == prefix), None)

    def by_text(self, value):
        """Class whose keyword appears first in the text, None when none does."""
        value = fold(value)
        if not value:
            return None
        best = None
        for code, pattern in self._patterns:
            match = pattern.search(value)
            if match and (best is None or match.start() < best[0]):
                best = (match.start(), code)
        return best[1] if best else None

    def by_zone(self, zones):
        for zone in zones:
            key = fold(zone)
            for land_class in self.classes:
                if key and any(part in key for part in land_class.zones):
                    return land_class.code
        return None


_cache = {}


def load_config(path=None):
    path = Path(path or os.environ.get('LAND_USE_CATEGORIES_PATH') or CONFIG_PATH)
    stamp = path.stat().st_mtime_ns
    if _cache.get(path, (None,))[0] == stamp:
        return _cache[path][1]
    config = Config.model_validate_json(path.read_text())
    codes = [c.code for c in config.classes]
    if len(set(codes)) != len(codes) or UNKNOWN in codes:
        raise ValueError('land_use_categories.json: классы повторяются или занят код unknown')
    if not any(not c.scored for c in config.classes):
        raise ValueError('land_use_categories.json: нужен класс жилой застройки со scored: false')
    categories = [category for p in config.propertyTypes for category in p.categories]
    if len(set(categories)) != len(categories):
        raise ValueError('land_use_categories.json: категория имущества указана у двух типов')
    if 'other' not in config.deals or not set(config.deals) <= DEALS or any(deal not in config.deals for deal in config.biddingDeals.values()):
        raise ValueError(f'land_use_categories.json: deals — только {", ".join(sorted(DEALS))} с обязательным other, '
                         'biddingDeals ссылается только на них')
    for land_class in config.classes:
        for keyword in land_class.keywords:
            re.compile(keyword)
    _cache[path] = (stamp, config)
    return config


# ---------------------------------------------------------------- classification


def fold(value):
    return re.sub(r'\s+', ' ', str(value or '').lower().replace('ё', 'е')).strip()


def classify(vri_code=None, primary=(), zones=(), secondary=(), citizens=False, config=None):
    """Land use class: the ВРИ code, then its text and the intended use, territorial zones, the lot name and description.
    A lot offered to citizens (ИЖС, ЛПХ, gardening) with nothing else known is residential; otherwise 'unknown'."""
    config = config or load_config()
    found = config.by_vri(vri_code)
    for value in primary:
        found = found or config.by_text(value)
    found = found or config.by_zone(zones)
    for value in secondary:
        found = found or config.by_text(value)
    if not found and citizens:
        found = next((c.code for c in config.classes if not c.scored), None)
    return found or UNKNOWN


def deal_type(bidding_code, contract_kind=None, texts=(), config=None):
    """sale | lease | development | concession | other: by the contract kind of the lot, the bidding type, the lot text."""
    config = config or load_config()
    for value in (contract_kind, *texts):
        key = fold(value)
        if not key:
            continue
        if 'аренд' in key:
            return 'lease'
        if 'купли' in key or 'продаж' in key or 'в собственность' in key:
            return 'sale'
        if 'концесс' in key or 'частного партн' in key:
            return 'concession'
        if 'безвозмездн' in key:
            return 'other'
    return config.biddingDeals.get(str(bidding_code or ''), 'other')


# Property that is not loaded even when a lot name looks like real estate: garages and parking places, flats, rooms and
# residential premises («нежилое помещение (гаражный бокс)» is a garage).
NOT_LOADED_RE = re.compile(r'гараж|машин\w*-?\s*мест|машиномест|парковочн\w* мест|квартир|\bкомнат|\bжил\w* помещ')


def property_from_text(value):
    """Property type named in a lot name, for results of lots never seen published; None when it is not real estate
    or is property that is not loaded (garages, flats, residential premises)."""
    key = fold(value)
    if re.search(r'земельн\w* участ|\bз/у\b|\bзу\b', key):
        return 'land'
    if NOT_LOADED_RE.search(key):
        return None
    if re.search(r'нежил\w* помещ', key):
        return 'premises'
    if re.search(r'незаверш', key):
        return 'unfinished'
    if re.search(r'имуществ\w* комплекс|недвижим\w* комплекс', key):
        return 'complex'
    if re.search(r'\bздани', key):
        return 'building'
    if re.search(r'\bсооружени', key):
        return 'structure'
    return None


def cadastral_in(*texts):
    """First cadastral number found in the texts, the region's own (66:) first."""
    found = [m for value in texts if value for m in CADASTRAL_RE.findall(str(value))]
    return next((m for m in found if m.startswith('66:')), found[0] if found else None)


def number(value):
    if value is None or value == '':
        return None
    try:
        result = Decimal(str(value).replace(' ', '').replace('\xa0', '').replace(',', '.'))
    except (InvalidOperation, ValueError):
        return None
    return result if result.is_finite() else None


def area_m2(value, okei=None, unit_name=None):
    amount = number(value)
    if amount is None or amount <= 0:
        return None
    factor = AREA_UNITS.get(str(okei or '055'))
    if factor is None and unit_name:
        name = fold(unit_name)
        factor = Decimal(10000) if 'гектар' in name else Decimal(1) if 'квадратн' in name and 'метр' in name else None
    return amount * factor if factor is not None else None


def area_in(*texts):
    """Area named in a lot text («общей площадью 2555 кв. метров», «площадью 4,2 га»), in square metres."""
    for value in texts:
        found = AREA_TEXT_RE.search(str(value or ''))
        if found:
            return area_m2(found.group(1), '059' if fold(found.group(2)).startswith('га') else '055')
    return None


# ---------------------------------------------------------------- municipality


REGION_PHRASE_RE = re.compile(r'российская\s+федерация|\bроссия\b|\bрф\b|свердловская\s+(?:обл\.?|область)|обл\.?\s*свердловская|'
                              r'\b\d{6}\b', re.I)
MUNICIPAL_RE = re.compile(r'(?:^|\s)(г\.\s*о\.|го|городской\s+округ|м\.\s*о\.|муниципальный\s+округ|м\.\s*р-н|муниципальный\s+район|'
                          r'р-н|район)(?=\s|$|\.)', re.I)
CITY_OKRUG_RE = re.compile(r'г\.\s*о\.|го|городской\s+округ', re.I)
# Городские округа named by an adjective of their centre. Only these: a district or okrug of the same stem around a town is
# another municipality (м.р-н Камышловский, Ирбитское и Алапаевское МО, Каменский и Красноуфимский округа).
CITY_OKRUGS = {
    'арамильский': 'Арамиль', 'асбестовский': 'Асбест', 'богдановичский': 'Богданович', 'верхнепышминский': 'Верхняя Пышма',
    'верхнесалдинский': 'Верхняя Салда', 'верхотурский': 'Верхотурье', 'ивдельский': 'Ивдель', 'камышловский': 'Камышлов',
    'качканарский': 'Качканар', 'кировградский': 'Кировград', 'краснотурьинский': 'Краснотурьинск', 'кушвинский': 'Кушва',
    'невьянский': 'Невьянск', 'нижнетуринский': 'Нижняя Тура', 'новоуральский': 'Новоуральск', 'ревдинский': 'Ревда',
    'режевской': 'Реж', 'североуральский': 'Североуральск', 'серовский': 'Серов', 'сухоложский': 'Сухой Лог',
    'сысертский': 'Сысерть', 'тавдинский': 'Тавда', 'талицкий': 'Талица', 'туринский': 'Туринск',
}
CITY_RE = re.compile(r'^(?:г\.\s*|г\s+|город\s+)(.+)$', re.I)
SETTLEMENT_RE = re.compile(r'^(?:г\.\s*п\.|с\.\s*п\.|городское\s+поселение|сельское\s+поселение|р\.\s*п\.|рп\.?|пгт\.?)\s*(.+)$', re.I)
STREET_RE = re.compile(r'\s(?:ул|улица|пр-т|проспект|пер|переулок|д|дом|мкр|тракт|километр|км)\b\.?', re.I)


def district_municipality(name, city_okrug):
    """Reference municipality of a district or okrug: by its exact name, a городской округ also by CITY_OKRUGS."""
    return exact_municipality(name) or (CITY_OKRUGS.get(fold(name)) if city_okrug else None)


def municipality_from(*texts):
    """Municipality of the region's reference from an address of ГИС Торги («обл. Свердловская, м.р-н Камышловский, с.п. …»):
    a municipal district or okrug, then a city, then an urban or rural settlement. A district or okrug is matched only by
    its exact name or as a городской округ of CITY_OKRUGS; a district or city outside the reference is kept as written
    («м.р-н Камышловский»), so linking sends it to manual review; None when nothing is named."""
    candidates = {'municipal': [], 'city': [], 'settlement': []}
    for value in texts:
        for part in str(value or '').split(','):
            part = REGION_PHRASE_RE.sub(' ', part).strip(' .;')
            if not part:
                continue
            marked = MUNICIPAL_RE.search(part)
            if marked:
                name = MUNICIPAL_RE.sub(' ', part).strip(' .')
                candidates['municipal'].append((name, part, bool(CITY_OKRUG_RE.fullmatch(marked.group(1).strip()))))
                continue
            for kind, pattern in (('settlement', SETTLEMENT_RE), ('city', CITY_RE)):
                match = pattern.match(part)
                if match:
                    candidates[kind].append((STREET_RE.split(' ' + match.group(1))[0].strip(' .'), part, False))
                    break
    for kind in ('municipal', 'city', 'settlement'):
        for name, _, city_okrug in candidates[kind]:
            if not name:
                continue
            found = district_municipality(name, city_okrug) if kind == 'municipal' else canonical_municipality(name)
            if found:
                return found
    for kind in ('municipal', 'city'):
        for name, part, _ in candidates[kind]:
            if name and len(name) <= 60 and not re.search(r'\d', name):
                return part[:120] if kind == 'municipal' else name
    return None


def known_municipality(value):
    return bool(value) and canonical_municipality(value) == value


# ---------------------------------------------------------------- store (details writer)


def as_moment(value):
    if isinstance(value, datetime) or value is None:
        return value
    try:
        moment = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def as_day(value):
    if isinstance(value, date) or value is None:
        return value
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def column_value(name, value):
    if value is None:
        return None
    if name in NUMBERS:
        return number(value)
    if name in MOMENTS:
        return as_moment(value)
    if name == 'contract_date':
        return as_day(value)
    if name in ('notice_version',):
        return int(value)
    if isinstance(value, str):
        return value[:LIMITS.get(name, 200)] or None
    return value


def save_lot(db, event_id, details):
    """Called by events.upsert_events for a new or changed lot event; details arrive JSON-safe. Publication and change
    rewrite the lot description (a newer notice version only), other stages fill what is missing. Status follows the
    latest stage by date, so files processed out of order do not turn an awarded lot back into a published one."""
    stage = details['stage']
    key = {'source_id': details['source_id'], 'notice_number': details['notice_number'], 'lot_number': int(details['lot_number'])}
    lot = {name: column_value(name, value) for name, value in (details.get('lot') or {}).items() if name in LOT_FIELDS}
    db.execute(insert(LandLotRecord).values(**key, **{k: v for k, v in lot.items() if v is not None})
               .on_conflict_do_nothing(index_elements=['source_id', 'notice_number', 'lot_number']))
    record = db.scalar(select(LandLotRecord).filter_by(**key).with_for_update().execution_options(populate_existing=True))
    newer = (lot.get('notice_version') or 0) >= (record.notice_version or 0)
    for name, value in lot.items():
        if name == 'published_at' and record.published_at and value and value > record.published_at:
            continue  # the first publication date stays
        if stage in ('published', 'changed') and newer:
            setattr(record, name, value)
        elif getattr(record, name) is None and value is not None:
            setattr(record, name, value)
    outcome = {name: column_value(name, value) for name, value in (details.get('outcome') or {}).items() if name in OUTCOME_FIELDS}
    if outcome:
        # A contract names the actual counterparty: it replaces the winner of the protocol.
        if stage == 'contract' or record.winner_kind in (None, 'none', 'unknown') or outcome.get('winner_kind') == 'legal':
            for name in ('winner_kind', 'winner_name', 'winner_inn'):
                if name in outcome:
                    setattr(record, name, outcome[name])
        for name in ('final_price', 'contract_number', 'contract_date', 'contract_price', 'auction_end_at'):
            if outcome.get(name) is not None:
                setattr(record, name, outcome[name])
    status, moment = details.get('status'), as_moment(details.get('status_at'))
    if status in STATUS_RANK and (record.status_at is None or moment is None
                                  or (moment, STATUS_RANK[status]) >= (record.status_at, STATUS_RANK.get(record.status, 0))):
        record.status, record.status_note = status, (details.get('status_note') or '')[:500] or None
        record.status_at = moment or record.status_at
    record.updated_at = datetime.now(timezone.utc)
    db.flush()
    db.execute(insert(LandLotEventRecord).values(event_id=event_id, lot_id=record.id, stage=stage)
               .on_conflict_do_update(index_elements=['event_id'], set_={'lot_id': record.id, 'stage': stage}))


register_details('land_lot', save_lot)


def state_of(record):
    return {**{name: getattr(record, name) for name in LOT_FIELDS}, 'status': record.status, 'status_at': record.status_at,
            'lot_number': record.lot_number, 'notice_number': record.notice_number}


def stamp(moment):
    return moment.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def json_value(name, value):
    """One representation of a lot field whether it was parsed from a document or read from land_lots: moments as
    UTC stamps, numbers as normalised decimals. Event details are hashed, so a lot read back from the database must
    not look changed."""
    if value is None:
        return None
    if name in MOMENTS:
        moment = as_moment(value)
        return stamp(moment) if moment else None
    if name in NUMBERS:
        amount = number(value)
        return format(amount.normalize(), 'f') if amount is not None else None
    return value


def lot_json(lot, keep_empty=True):
    """Lot fields of event details. keep_empty=False drops unknown ones: a lot guessed from a protocol and the same lot
    read back from the database then give equal details."""
    found = {name: json_value(name, lot.get(name)) for name in LOT_FIELDS if name in lot}
    return found if keep_empty else {name: value for name, value in found.items() if value is not None}


def lot_state(db, source_id, notice_number, lot_number):
    """What is stored about a lot, for an adapter that meets its protocol, contract or new notice version."""
    record = db.scalar(select(LandLotRecord).filter_by(source_id=source_id, notice_number=notice_number, lot_number=int(lot_number)))
    return state_of(record) if record else None


def notice_lots(db, source_id, notice_number):
    return [state_of(r) for r in db.scalars(select(LandLotRecord).filter_by(source_id=source_id, notice_number=notice_number)
                                            .order_by(LandLotRecord.lot_number))]


def exclude(db, source_id, lots):
    """Remembers lots of a read notice that are not loaded: (notice, lot, category, reason)."""
    if lots:
        db.execute(insert(LandLotExclusionRecord).values([
            {'source_id': source_id, 'notice_number': notice, 'lot_number': int(lot), 'category': category, 'reason': reason}
            for notice, lot, category, reason in lots]).on_conflict_do_nothing(index_elements=['source_id', 'notice_number', 'lot_number']))


def excluded(db, source_id, notice_number, lot_number):
    return db.get(LandLotExclusionRecord, (source_id, notice_number, int(lot_number))) is not None


def organizer_codes(db, source_id):
    return set(db.scalars(select(LandLotRecord.organizer_code).where(LandLotRecord.source_id == source_id,
                                                                     LandLotRecord.organizer_code.is_not(None)).distinct()))


# ---------------------------------------------------------------- API


def to_float(value):
    return float(value) if value is not None else None


def lot_out(record, config=None):
    config = config or load_config()
    return LandLot(
        id=record.id, sourceId=record.source_id, noticeNumber=record.notice_number, lotNumber=record.lot_number,
        noticeVersion=record.notice_version, title=record.title, biddingTypeCode=record.bidding_type_code, biddingType=record.bidding_type,
        biddingForm=record.bidding_form, dealType=record.deal_type, dealTitle=config.deal_title(record.deal_type),
        propertyType=record.property_type, propertyTitle=config.property_title(record.property_type), category=record.category,
        landCategory=record.land_category, vriCode=record.vri_code, vriText=record.vri_text, landUseClass=record.land_use_class,
        landUseTitle=config.class_title(record.land_use_class), scored=config.scored(record.land_use_class),
        municipality=record.municipality, address=record.address, cadastralNumber=record.cadastral_number,
        areaM2=to_float(record.area_m2), startPrice=to_float(record.start_price), priceUnit=record.price_unit,
        leaseYears=to_float(record.lease_years), organizerName=record.organizer_name, organizerInn=record.organizer_inn,
        publishedAt=iso(record.published_at), bidEndAt=iso(record.bid_end_at), auctionAt=iso(record.auction_at),
        auctionEndAt=iso(record.auction_end_at), regionCode=record.region_code, status=record.status,
        statusTitle=STATUS_TITLES.get(record.status, record.status), statusAt=iso(record.status_at), statusNote=record.status_note,
        winnerKind=record.winner_kind, winnerName=record.winner_name, winnerInn=record.winner_inn, finalPrice=to_float(record.final_price),
        contractNumber=record.contract_number, contractDate=iso(record.contract_date), contractPrice=to_float(record.contract_price),
        url=record.url, firstSeenAt=iso(record.first_seen_at), updatedAt=iso(record.updated_at))


def list_lots(db, land_class=None, status=None, property_type=None, deal=None, municipality=None, q=None, scored=None, source=None,
              with_winner=None, limit=50, offset=0):
    config = load_config()
    conditions = []
    if land_class:
        conditions.append(LandLotRecord.land_use_class == land_class)
    if status:
        conditions.append(LandLotRecord.status == status)
    if property_type:
        conditions.append(LandLotRecord.property_type == property_type)
    if deal:
        conditions.append(LandLotRecord.deal_type == deal)
    if source:
        conditions.append(LandLotRecord.source_id == source)
    if municipality:
        known = canonical_municipality(municipality)
        conditions.append(LandLotRecord.municipality == known if known else
                          folded(LandLotRecord.municipality).like(escape_like(fold(municipality))))
    if q:
        pattern = escape_like(fold(q))
        conditions.append(or_(folded(LandLotRecord.title).like(pattern), folded(LandLotRecord.address).like(pattern),
                              LandLotRecord.cadastral_number.like(escape_like(q.strip())),
                              LandLotRecord.notice_number.like(escape_like(q.strip())), folded(LandLotRecord.winner_name).like(pattern)))
    if scored is not None:
        unscored = [c.code for c in config.classes if not c.scored]
        conditions.append(LandLotRecord.land_use_class.not_in(unscored) if scored else LandLotRecord.land_use_class.in_(unscored))
    if with_winner is not None:
        conditions.append(LandLotRecord.winner_inn.is_not(None) if with_winner else LandLotRecord.winner_inn.is_(None))
    limit = max(1, min(limit, 200))
    total = db.scalar(select(func.count()).select_from(LandLotRecord).where(*conditions))
    records = db.scalars(select(LandLotRecord).where(*conditions)
                         .order_by(func.coalesce(LandLotRecord.status_at, LandLotRecord.published_at, LandLotRecord.first_seen_at).desc(),
                                   LandLotRecord.id.desc()).limit(limit).offset(offset))
    return LandLotPage(items=[lot_out(r, config) for r in records], total=total, limit=limit, offset=offset)


def lot_events(db, lot_id):
    titles = dict(db.execute(select(EventTypeRecord.code, EventTypeRecord.title)).all())
    rows = db.execute(select(EventRecord, LandLotEventRecord.stage).join(LandLotEventRecord, LandLotEventRecord.event_id == EventRecord.id)
                      .where(LandLotEventRecord.lot_id == lot_id)
                      .order_by(EventRecord.event_date.asc().nulls_last(), EventRecord.id))
    return [LandLotEvent(id=e.id, type=e.event_type, typeTitle=titles.get(e.event_type, e.event_type), stage=stage, title=e.title,
                         eventDate=iso(e.event_date), status=e.status, companyName=e.company_name, inn=e.inn,
                         processingStatus=e.processing_status, url=e.url) for e, stage in rows]


def get_lot(db, lot_id):
    record = db.get(LandLotRecord, lot_id)
    if record is None:
        raise NotFound('Лот не найден.')
    return LandLotDetail(**lot_out(record).model_dump(), events=lot_events(db, record.id))


def lot_for_event(db, event_id):
    record = db.scalar(select(LandLotRecord).join(LandLotEventRecord, LandLotEventRecord.lot_id == LandLotRecord.id)
                       .where(LandLotEventRecord.event_id == event_id))
    return lot_out(record) if record else None


def land_stats(db):
    """Per auction source: lots, open ones, by land use class, winners with an INN, contracts, cancellations."""
    unscored = [c.code for c in load_config().classes if not c.scored]
    rows = db.execute(text(
        "SELECT source_id, count(*), count(*) FILTER (WHERE status = 'published'), "
        "count(*) FILTER (WHERE land_use_class = 'industrial'), count(*) FILTER (WHERE land_use_class = 'commercial'), "
        'count(*) FILTER (WHERE land_use_class = ANY(:unscored)), '
        "count(*) FILTER (WHERE status IN ('awarded', 'contract')), count(*) FILTER (WHERE winner_inn IS NOT NULL), "
        "count(*) FILTER (WHERE status = 'contract'), count(*) FILTER (WHERE status = 'cancelled') "
        'FROM land_lots GROUP BY source_id'), {'unscored': unscored})
    keys = ('lots', 'open', 'industrial', 'commercial', 'residential', 'awarded', 'withInn', 'contracts', 'cancelled')
    return {row[0]: dict(zip(keys, row[1:])) for row in rows}


def local_day(moment):
    moment = as_moment(moment)
    return moment.astimezone(TZ).date() if moment else None


def config_json():
    """Classes and property types for the interface filters."""
    config = load_config()
    return {'classes': [{'code': c.code, 'title': c.title, 'scored': c.scored} for c in config.classes] +
            [{'code': UNKNOWN, 'title': UNKNOWN_TITLE, 'scored': True}],
            'propertyTypes': [{'code': p.code, 'title': p.title, 'land': p.land} for p in config.propertyTypes],
            'deals': [{'code': code, 'title': title} for code, title in config.deals.items()],
            'statuses': [{'code': code, 'title': title} for code, title in STATUS_TITLES.items()]}

