"""ГИС Торги (torgi.gov.ru): lots of land plots and non-residential real estate of one region from the official open data.

Checked against the open data register and live files (08.12.2026):
- the register GET {base}/list.json follows «Методические рекомендации по публикации открытых данных» (version 3, linked in
  its standardversion field); the publisher is Федеральное казначейство. We read three sets: 7710568760-notice (notices and
  cancellations), 7710568760-protocol (protocols) and 7710568760-contract (contracts);
- {base}/<set>/meta.json lists the data files: monthly ones for older periods, daily ones (data-YYYYMMDDT0000-YYYYMMDDT0000-
  structure-<version>.json) for the current and the previous month; a day's file appears after midnight Moscow time;
- a data file is {listObjects: [{documentType, regNum, publishDate, biddTypeCode, subjectEstateCode, bidderOrgCode,
  rightHolderCode, href}]}: subjectEstateCode is the region of the property (contracts have none), href is the structured
  document in the same open data section;
- documents carry contact persons, phones and e-mails of organizers and full names of participants: nothing of it is kept,
  winners, participants and counterparties only when they are legal entities with an INN;
- the site's own JSON (/new/api/public/…) is the interface's undocumented API and is not used.
"""
import copy
import logging
import os
import re
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

from sqlalchemy.orm import Session

from .. import land
from ..focus import valid_inn
from ..vacancies.model import scrub_contacts
from . import base, register
from .base import Batch, EventItem, SourceAdapter, SourceDataError, SourceError, SourceRateLimited

log = logging.getLogger(__name__)
DEFAULT_BASE = 'https://torgi.gov.ru/new/opendata'
DEFAULT_REGION = '66'
DATASETS = (('notice', '7710568760-notice'), ('protocol', '7710568760-protocol'), ('contract', '7710568760-contract'))
DOCUMENT_TYPES = {'notice': {'notice', 'noticeCancel', 'noticeAnnulment'}, 'protocol': {'protocolResults', 'protocolResultsSA'},
                  'contract': {'contract'}}
FILE_RE = re.compile(r'data-(\d{8}T\d{4})-(\d{8}T\d{4})-structure-[\w.-]+\.json$')
MSK = timezone(timedelta(hours=3))
BATCH_DOCUMENTS = 20
CHECK_TIMEOUT = 20
TEXT_LIMIT = 2000
LOT_STATUSES = {'PUBLISHED': 'Опубликован', 'APPLICATIONS_SUBMISSION': 'Приём заявок', 'DETERMINING_WINNER': 'Определение победителя',
                'SUCCEED': 'Состоялся', 'FAILED': 'Не состоялся', 'CANCELED': 'Отменён', 'CANCELLED': 'Отменён',
                'SUSPENDED': 'Приостановлен'}
CANCELLED = {'CANCELED', 'CANCELLED'}
# Lot fields compared between notice versions: a difference makes a land_lot_changed event.
CHANGES = (('start_price', 'начальная цена'), ('area_m2', 'площадь'), ('bid_end_at', 'приём заявок до'), ('auction_at', 'дата торгов'),
           ('vri_text', 'вид использования'), ('cadastral_number', 'кадастровый номер'), ('deal_type', 'вид договора'),
           ('lease_years', 'срок договора'))
ADDITIONAL = re.compile(r'contractType|contractYears|contractMonths|intendedUse|PurposeProviding|forCitizens|forSmallBusiness|priceMinFor',
                        re.I)
clock = lambda: datetime.now(timezone.utc)  # noqa: E731 - tests replace it


stamp = land.stamp


def moment(value):
    return land.as_moment(value)


def env_number(name, default, cast=int):
    try:
        return cast(os.environ.get(name) or default)
    except ValueError:
        return default


def file_period(url):
    """[start, end) of a data file, Moscow time as in its name; None for a name of another shape."""
    found = FILE_RE.search(url or '')
    if not found:
        return None
    start, end = (datetime.strptime(value, '%Y%m%dT%H%M').replace(tzinfo=MSK) for value in found.groups())
    return (start, end) if end > start else None


def structured(doc, *names):
    body = ((doc or {}).get('exportObject') or {}).get('structuredObject') or {}
    for name in names:
        if isinstance(body.get(name), dict):
            return name, body[name]
    raise SourceDataError('Документ без structuredObject ожидаемого типа: схема изменилась.')


def code_name(value):
    return {'code': value.get('code'), 'name': value.get('name')} if isinstance(value, dict) else None


def name_of(value):
    return value.get('name') if isinstance(value, dict) else value if isinstance(value, str) else None


def text_of(value, limit=1000):
    return scrub_contacts(re.sub(r'\s+', ' ', str(value)).strip(), limit) if value not in (None, '') else None


def flat(value):
    """Characteristic value as text: a list of {code, name}, a {code, name} or a scalar."""
    if isinstance(value, list):
        return '; '.join(filter(None, (flat(item) for item in value))) or None
    if isinstance(value, dict):
        return ' '.join(filter(None, (str(value.get('code') or ''), str(value.get('name') or '')))).strip() or None
    return str(value) if value not in (None, '') else None


def organization(value):
    """Organizer or right holder: code, name, INN and OGRN of an organisation; contact persons, phones and e-mails are dropped."""
    info = value.get('orgInfo') if isinstance(value, dict) and isinstance(value.get('orgInfo'), dict) else value
    if not isinstance(info, dict):
        return {}
    inn = str(info.get('INN') or '')
    return {'code': info.get('code'), 'name': text_of(info.get('name'), 500), 'INN': inn if valid_inn(inn) else None,
            'OGRN': info.get('OGRN')}


def party(value):
    """(kind, name, inn) of a winner or a counterparty. Only a legal entity keeps its name and INN; of an entrepreneur
    or a person nothing but the kind is kept."""
    if not isinstance(value, dict):
        return 'unknown', None, None
    inn = re.sub(r'\D', '', str(value.get('INN') or value.get('inn') or ''))
    org_type = str(value.get('orgType') or value.get('partnerType') or '').upper()
    if 'ENTREPRENEUR' in org_type or (len(inn) == 12 and value.get('isBusiness') is True):
        return 'entrepreneur', None, None
    if 'PERSON' in org_type or 'PHYSICAL' in org_type or len(inn) == 12:
        return 'person', None, None
    if len(inn) == 10 and valid_inn(inn) and ('LEGAL' in org_type or 'BUSINESS' in org_type or not org_type or 'ORG' in org_type):
        name = value.get('fullName') or value.get('name') or value.get('shortName')
        return 'legal', text_of(name, 500) or f'ИНН {inn}', inn
    return 'unknown', None, None


def utc(value):
    found = moment(value)
    return found.astimezone(timezone.utc) if found else None


def comparable(name, value):
    if value is None:
        return None
    if name in land.NUMBERS:
        amount = land.number(value)
        return None if amount is None else format(amount.normalize(), 'f')
    if name in land.MOMENTS:
        found = utc(value)
        return found.strftime('%Y-%m-%dT%H:%M') if found else None
    return land.fold(value)


def shown(name, value):
    if value is None:
        return '—'
    if name in land.MOMENTS:
        return land.local_day(value).strftime('%d.%m.%Y')
    if name in land.NUMBERS:
        amount = land.number(value)
        return f'{amount.normalize():,f}'.replace(',', ' ') if amount is not None else '—'
    return str(value)[:120]


@register('torgi')
class TorgiAdapter(SourceAdapter):
    produces = 'events'

    def __init__(self, source, http):
        super().__init__(source, http)
        self.base_url = (os.environ.get('TORGI_BASE_URL') or self.options.get('baseUrl') or DEFAULT_BASE).rstrip('/')
        self.region = str(os.environ.get('TORGI_REGION_CODE') or self.options.get('regionCode') or DEFAULT_REGION).strip()
        # robots.txt of torgi.gov.ru asks automated clients for a minute between requests (Crawl-delay: 60).
        self.delay = env_number('TORGI_REQUEST_DELAY_SECONDS', 60, float)
        self.max_requests = max(3, env_number('TORGI_MAX_REQUESTS', 30))  # meta, data file and one document at least
        self.start_days = max(1, env_number('TORGI_START_DAYS', 7))
        self.timeout = max(5.0, env_number('TORGI_TIMEOUT_SECONDS', 60, float))
        self.config = land.load_config()
        self.engine = None
        self.requests = 0
        self.exhausted = False  # the request cap of the run is reached: the rest waits for the next run
        self.seen = {}  # (notice, lot) -> lot parsed in this run, newer than the stored one
        self.excluded = set()  # (notice, lot) of read notices that are not loaded
        self.organizers = set()

    # ------------------------------------------------------------ configuration and check

    def availability(self):
        ok = self.base_url.startswith('http') and re.fullmatch(r'\d{1,3}', self.region)
        return 'ready' if ok else 'not_configured'

    def not_ready_message(self):
        return 'Требуется настройка: TORGI_BASE_URL должен быть http(s)-адресом раздела открытых данных, TORGI_REGION_CODE — код субъекта (66).'

    def attach(self, db):
        # Stored lots are read through short sessions of the adapter's own: a read in the runner's session would keep
        # it idle in transaction, with locks on land_lots, through the minute-long pauses until the batch is committed.
        self.engine = db.get_bind()

    @contextmanager
    def store(self):
        with Session(self.engine) as db:
            yield db

    def get(self, url, attempts=None, timeout=None):
        """GET with the pause robots.txt asks for before every request, retries included: a retry waits the pause
        doubled (60 and 120 s by default), or Retry-After when the server asks for longer."""
        attempts = max(1, attempts or base.env_int('SOURCE_RETRY_ATTEMPTS', 3))
        max_wait = base.env_int('SOURCE_MAX_RETRY_AFTER', 300)
        error = None
        for attempt in range(attempts):
            if attempt:
                wait = max(self.delay, self.retry_delay) * 2 ** (attempt - 1)
                if isinstance(error, SourceRateLimited) and error.retry_after:
                    wait = max(wait, error.retry_after)
                self.retries += 1
                base.pause(wait)
            elif self.requests:
                base.pause(self.delay)
            self.requests += 1
            try:
                return self.request_json(url, attempts=1, timeout=timeout or self.timeout)
            except SourceError as failure:
                error = failure
                too_long = isinstance(failure, SourceRateLimited) and (failure.retry_after or 0) > max_wait
                if not failure.retryable or too_long or attempt == attempts - 1:
                    raise

    def check(self):
        if self.availability() != 'ready':
            return False, self.not_ready_message()
        data = self.get(f'{self.base_url}/list.json', attempts=1, timeout=min(self.timeout, CHECK_TIMEOUT))
        sets = {item.get('identifier') for item in (data.get('meta') if isinstance(data, dict) else None) or [] if isinstance(item, dict)}
        missing = [identifier for _, identifier in DATASETS if identifier not in sets]
        if missing:
            return False, 'В реестре открытых данных ГИС Торги нет наборов: ' + ', '.join(missing)
        return True, f'Открытые данные доступны: извещения, протоколы и договоры (наборов в реестре: {len(sets)}).'

    # ------------------------------------------------------------ export by files

    def fetch(self, cursor):
        """Sets in order notices → protocols → contracts, each from its own position: the data files after `since`, inside a
        file from `index`. A file that begins before `since` (the first run, a month file) is read from `since` on. The
        position is saved with every batch, so a failed run continues from the same document. At TORGI_MAX_REQUESTS the run
        ends normally and the next scheduled run goes on: a backlog after the first start or a busy day is not an error."""
        state = copy.deepcopy(cursor or {})
        floor = clock().astimezone(MSK).replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=self.start_days)
        if self.engine is not None:
            with self.store() as db:
                self.organizers |= land.organizer_codes(db, self.source['id'])
        for name, identifier in DATASETS:
            position = state.setdefault(name, {'since': stamp(floor)})
            for start, end, url in self.files(identifier, moment(position['since'])):
                if position.get('file') != url:
                    position.update(file=url, index=0)
                yield from self.read_file(name, url, start, end, position, state)
                if self.exhausted:
                    break
            if self.exhausted:
                log.info('torgi: %s requests made, the export continues next run', self.requests)
                break
        yield Batch(cursor=copy.deepcopy(state))  # positions of sets without new files are kept too

    def files(self, identifier, since):
        if not self.budget():
            return []
        meta = self.get(f'{self.base_url}/{identifier}/meta.json')
        data = meta.get('data') if isinstance(meta, dict) else None
        if not isinstance(data, list):
            raise SourceDataError(f'meta.json набора {identifier} без списка data: схема изменилась.')
        found = {}
        for item in data:
            url = item.get('source') if isinstance(item, dict) else None
            period = file_period(url)
            if period and url.startswith(self.base_url + '/') and period[1] > since:
                found[url] = period
        return sorted(((start, end, url) for url, (start, end) in found.items()), key=lambda item: (item[0], item[1]))

    def budget(self):
        """True while the run may make another request."""
        self.exhausted = self.exhausted or self.requests >= self.max_requests
        return not self.exhausted

    def read_file(self, name, url, start, end, position, state):
        if not self.budget():
            return
        listing = self.get(url)
        # A day without records comes as {} (seen in the contract set for 01.11.2026): an empty file, not a schema change.
        entries = ([] if listing == {} else listing.get('listObjects')) if isinstance(listing, dict) else None
        if not isinstance(entries, list):
            raise SourceDataError(f'Файл открытых данных без listObjects ({name}): схема изменилась.')
        since = moment(position['since'])
        since = since if since and start < since else None
        events, rejected, documents, index = [], 0, 0, position.get('index', 0)
        while index < len(entries):
            entry = entries[index]
            if self.wanted(name, entry, since):
                if not self.budget():
                    position['index'] = index
                    yield Batch(events=events, rejected=rejected, cursor=copy.deepcopy(state))
                    return
                found, dropped = self.read_document(name, entry)
                events += found
                rejected += dropped
                documents += 1
            index += 1
            if documents >= BATCH_DOCUMENTS:
                position['index'] = index
                yield Batch(events=events, rejected=rejected, cursor=copy.deepcopy(state))
                events, rejected, documents = [], 0, 0
        position.update(since=stamp(end), file=None, index=0)
        yield Batch(events=events, rejected=rejected, cursor=copy.deepcopy(state))

    def wanted(self, name, entry, since):
        if not isinstance(entry, dict) or entry.get('documentType') not in DOCUMENT_TYPES[name]:
            return False
        href = str(entry.get('href') or '')
        if not href.startswith(self.base_url + '/'):
            return False  # documents are read only from the open data section itself
        if str(entry.get('biddTypeCode') or '') in self.config.excludedBiddingTypes:
            return False
        if since is not None:
            published = utc(entry.get('publishDate'))
            if published is None or published < since:
                return False
        if name == 'contract':
            # Contracts carry no region in the list: only those of organizers seen with the region's lots are read.
            return bool({entry.get('bidderOrgCode'), entry.get('rightHolderCode')} & self.organizers)
        return str(entry.get('subjectEstateCode') or '') == self.region

    def read_document(self, name, entry):
        """Events of one structured document and the number of lots dropped. A missing or broken document is skipped
        with a warning: one bad file of thousands does not stop the export."""
        try:
            doc = self.get(entry['href'])
        except SourceDataError as error:
            log.warning('torgi: document %s skipped: %s', entry.get('regNum'), error)
            return [], 1
        try:
            if entry['documentType'] == 'notice':
                return self.notice_events(doc, entry)
            if entry['documentType'] in ('noticeCancel', 'noticeAnnulment'):
                return self.cancel_events(doc, entry)
            if name == 'protocol':
                return self.protocol_events(doc, entry)
            return self.contract_events(doc, entry)
        except (SourceDataError, KeyError, TypeError, ValueError, AttributeError) as error:
            log.warning('torgi: %s %s does not parse: %s', entry.get('documentType'), entry.get('regNum'), type(error).__name__)
            return [], 1

    # ------------------------------------------------------------ lots

    def known(self, notice, lot_number):
        found = self.seen.get((notice, lot_number))
        if found is None and self.engine is not None:
            with self.store() as db:
                found = land.lot_state(db, self.source['id'], notice, lot_number)
        return found

    def notice_lots(self, notice):
        stored = []
        if self.engine is not None:
            with self.store() as db:
                stored = land.notice_lots(db, self.source['id'], notice)
        found = {lot['lot_number']: lot for lot in stored}
        found.update({number: lot for (key, number), lot in self.seen.items() if key == notice})
        return [found[number] for number in sorted(found)]

    def not_loaded(self, notice, lot_number):
        """True for a lot its notice showed to be of property that is not loaded (garages, flats) or of another region:
        its protocol or contract must not bring it back by a guess from the name."""
        if (notice, lot_number) in self.excluded:
            return True
        if self.engine is None:
            return False
        with self.store() as db:
            return land.excluded(db, self.source['id'], notice, lot_number)

    def remember_excluded(self, notice, items):
        rows = {}
        for item in items:
            try:
                number = int(str(item['lotNumber']).strip())
            except (KeyError, TypeError, ValueError):
                continue
            info = item.get('biddingObjectInfo') or {}
            region = str((info.get('subjectRF') or {}).get('code') or self.region)
            category = (info.get('category') or {}).get('code')
            rows[number] = (notice, number, str(category)[:50] if category else None, 'region' if region != self.region else 'category')
        self.excluded |= {(notice, number) for number in rows}
        if rows and self.engine is not None:
            with self.store() as db:
                land.exclude(db, self.source['id'], list(rows.values()))
                db.commit()

    def notice_events(self, doc, entry):
        _, notice = structured(doc, 'notice')
        common = notice['commonInfo']
        number = re.sub(r'\s', '', str(common['noticeNumber']))
        version = int(notice.get('version') or 1)
        organizer = organization(notice.get('bidderOrg'))
        if organizer.get('code'):
            self.organizers.add(organizer['code'])
        events, dropped = [], []
        for item in notice.get('lots') or []:
            lot = self.parse_lot(notice, common, item, organizer, number, version, entry)
            if lot is None:
                dropped.append(item)
                continue
            previous = self.known(number, lot['lot_number'])
            if previous and (previous.get('notice_version') or 0) > version:
                continue  # an older version met again: the stored lot is newer
            earlier = utc(previous.get('published_at')) if previous and previous.get('notice_version') else None
            if earlier:
                lot['published_at'] = stamp(earlier)  # the date of the first version met stays
            self.seen[(number, lot['lot_number'])] = lot
            events.append(self.lot_event(lot, 'published', 'land_lot_published', lot['published_at']))
            if previous and previous.get('notice_version') and version > previous['notice_version']:
                changes = [(title, shown(field, previous.get(field)), shown(field, lot.get(field))) for field, title in CHANGES
                           if comparable(field, previous.get(field)) != comparable(field, lot.get(field))]
                if changes:
                    events.append(self.changed_event(lot, changes, notice.get('changeInfo'), version))
            if str(item.get('lotStatus') or '').upper() in CANCELLED:
                events.append(self.cancelled_event(lot, 'Лот отменён в новой редакции извещения', common.get('publishDate')))
        self.remember_excluded(number, dropped)
        return events, len(dropped)

    def parse_lot(self, notice, common, item, organizer, number, version, entry):
        """Lot of a notice with what InvestGuard keeps of it; None when it is not land or real estate of the region."""
        info = item.get('biddingObjectInfo') or {}
        region = str((info.get('subjectRF') or {}).get('code') or self.region)
        property_type = self.config.property_type((info.get('category') or {}).get('code'))
        if region != self.region or property_type is None:
            return None
        characteristics = [c for c in info.get('characteristics') or [] if isinstance(c, dict)]
        by_code = {str(c.get('code') or ''): c for c in characteristics}
        details = {str(d.get('code') or ''): d for d in item.get('additionalDetails') or [] if isinstance(d, dict)}
        permitted = (by_code.get('PermittedUse') or {}).get('characteristicValue')
        first = permitted[0] if isinstance(permitted, list) and permitted else permitted
        vri_code = first.get('code') if isinstance(first, dict) else None
        vri_text = text_of(first.get('name') if isinstance(first, dict) else first, 500)
        area = None
        for code, characteristic in by_code.items():
            if re.search(r'square|area', code, re.I) and area is None:
                unit = characteristic.get('OKEI') or {}
                area = land.area_m2(characteristic.get('characteristicValue'), unit.get('code'), unit.get('name'))
        cadastral = next((str(c.get('characteristicValue')) for code, c in by_code.items()
                          if 'cadastral' in code.lower() and land.CADASTRAL_RE.search(str(c.get('characteristicValue') or ''))), None)
        cadastral = land.cadastral_in(cadastral, item.get('lotName'), item.get('lotDescription'))

        def detail(pattern):
            return next((d.get('value') for code, d in details.items() if re.search(pattern, code, re.I)), None)
        contract_kind = name_of(detail(r'contractType'))
        intended = text_of(name_of(detail(r'intendedUse')) or detail(r'PurposeProviding'), 500)
        citizens = detail(r'forCitizens') is True
        years = land.number(detail(r'contractYears'))
        months = land.number(detail(r'contractMonths'))
        lease_years = years if years else (months / 12 if months else None)
        price_for = fold_name(detail(r'priceMinFor'))
        price_unit = '₽/мес' if 'месяц' in price_for else '₽/год' if 'год' in price_for else '₽'
        zones = [str(z.get('code') or '') for z in (by_code.get('territorialZones') or {}).get('characteristicValue') or []
                 if isinstance(z, dict)]
        texts = (item.get('lotName'), item.get('lotDescription'), common.get('procedureName'))
        bidd = common.get('biddType') or {}
        fias = ((info.get('estateAddressFIAS') or {}).get('addressByFIAS') or {}).get('municipalHierarchyAddress')
        address = text_of(info.get('estateAddress'), 1000)
        conditions = notice.get('biddConditions') or {}
        lot_number = int(str(item['lotNumber']).strip())
        lot = {
            'notice_number': number, 'lot_number': lot_number, 'notice_version': version,
            'title': text_of(item.get('lotName'), 1000) or f'Лот {lot_number} извещения {number}',
            'bidding_type_code': bidd.get('code'), 'bidding_type': bidd.get('name'), 'bidding_form': name_of(common.get('biddForm')),
            'deal_type': land.deal_type(bidd.get('code'), contract_kind, texts, self.config), 'property_type': property_type,
            'category': name_of(info.get('category')), 'land_category': name_of((by_code.get('PurposeZU') or {}).get('characteristicValue')),
            'vri_code': str(vri_code)[:20] if vri_code else None, 'vri_text': vri_text,
            'land_use_class': land.classify(vri_code, (vri_text, intended), zones, texts, citizens, self.config),
            'municipality': land.municipality_from(fias, address, item.get('lotDescription')), 'address': address,
            'cadastral_number': cadastral, 'area_m2': area or land.area_in(item.get('lotName'), item.get('lotDescription')),
            'start_price': positive(item.get('priceMin')), 'price_unit': price_unit,
            'lease_years': lease_years, 'organizer_code': organizer.get('code'), 'organizer_name': organizer.get('name'),
            'organizer_inn': organizer.get('INN'), 'published_at': stamp(first_published(common, conditions, version)),
            'version_at': stamp(utc(common.get('publishDate')) or clock()),
            'bid_end_at': stamp(utc(conditions['biddEndTime'])) if utc(conditions.get('biddEndTime')) else None,
            'auction_at': stamp(utc(conditions['startDate'])) if utc(conditions.get('startDate')) else None, 'region_code': region,
            'url': common.get('href') if str(common.get('href') or '').startswith('https://torgi.gov.ru/') else None,
            'lot_status': str(item.get('lotStatus') or '') or None}
        lot['raw'] = {
            'noticeNumber': number, 'lotNumber': lot_number, 'version': version, 'biddType': code_name(bidd),
            'biddForm': code_name(common.get('biddForm')), 'publishDate': common.get('publishDate'),
            'procedureName': text_of(common.get('procedureName')), 'lotStatus': item.get('lotStatus'), 'lotName': text_of(item.get('lotName')),
            'lotDescription': text_of(item.get('lotDescription'), TEXT_LIMIT), 'priceMin': item.get('priceMin'),
            'priceStep': item.get('priceStep'), 'deposit': item.get('deposit'), 'currency': code_name(item.get('currency')),
            'subjectRF': code_name(info.get('subjectRF')), 'estateAddress': address, 'category': code_name(info.get('category')),
            'ownershipForms': code_name(info.get('ownershipForms')),
            'characteristics': [{'code': c.get('code'), 'name': c.get('name'), 'value': text_of(flat(c.get('characteristicValue')), 500),
                                 'unit': name_of(c.get('OKEI'))} for c in characteristics[:30]],
            'additionalDetails': [{'code': code, 'name': d.get('name'), 'value': text_of(flat(d.get('value')), 500)}
                                  for code, d in details.items() if ADDITIONAL.search(code)],
            'biddConditions': {key: conditions.get(key) for key in ('biddStartTime', 'biddEndTime', 'biddReviewDate', 'startDate')
                               if conditions.get(key)},
            'organizer': organizer, 'rightHolder': organization((notice.get('rightHolderInfo') or {}).get('rightHolderOrg')),
            'etp': name_of(common.get('etp')), 'changeInfo': {'reason': name_of((notice.get('changeInfo') or {}).get('changeReasonRef')),
                                                              'text': text_of((notice.get('changeInfo') or {}).get('changeReasonText'), 500)}
            if notice.get('changeInfo') else None,
            'openData': entry.get('href'), 'propertyType': property_type, 'landUseClass': lot['land_use_class'], 'dealType': lot['deal_type']}
        return lot

    def headline(self, lot):
        return f'{self.config.deal_title(lot["deal_type"])}: {self.config.property_title(lot["property_type"]).lower()}'

    def metrics(self, lot):
        found = [{'name': 'property_type', 'title': 'Объект', 'value': self.config.property_title(lot['property_type'])},
                 {'name': 'land_use', 'title': 'Назначение', 'value': self.config.class_title(lot['land_use_class'])}]
        if lot.get('area_m2') is not None:
            found.append({'name': 'area', 'title': 'Площадь', 'value': float(lot['area_m2']), 'unit': 'м²'})
        if lot.get('vri_text') or lot.get('vri_code'):
            found.append({'name': 'vri', 'title': 'ВРИ', 'value': ' '.join(filter(None, (lot.get('vri_code'), lot.get('vri_text'))))[:300]})
        if lot.get('lease_years') is not None:
            found.append({'name': 'lease_years', 'title': 'Срок договора', 'value': float(lot['lease_years']), 'unit': 'лет'})
        if lot.get('bid_end_at'):
            found.append({'name': 'bid_end', 'title': 'Приём заявок до', 'value': land.local_day(lot['bid_end_at']).isoformat()})
        if lot.get('auction_at'):
            found.append({'name': 'auction', 'title': 'Дата торгов', 'value': land.local_day(lot['auction_at']).isoformat()})
        return tuple(found)

    def details(self, lot, stage, status, status_at, note=None, outcome=None):
        # Publication and change carry the whole notice version (an empty field clears the stored one); other stages
        # only what is known, so a lot of this run and the same lot read back from land_lots give equal details.
        return {'stage': stage, 'source_id': self.source['id'], 'notice_number': lot['notice_number'], 'lot_number': lot['lot_number'],
                'lot': land.lot_json(lot, keep_empty=stage in ('published', 'changed')), 'status': status,
                'status_at': stamp(utc(status_at)) if utc(status_at) else None, 'status_note': note, 'outcome': outcome}

    def item(self, lot, key, event_type, title, day, status, details, **extra):
        place = lot.get('municipality')
        return EventItem(event_type=event_type, title=title[:500], external_id=f'{lot["notice_number"]}:{lot["lot_number"]}:{key}',
                         municipality=place, address=lot.get('address'), cadastral_number=lot.get('cadastral_number'),
                         location_precision='municipality' if land.known_municipality(place) else None, event_date=land.local_day(day),
                         status=status, url=lot.get('url'), details_kind='land_lot', details=details, **extra)

    def lot_event(self, lot, stage, event_type, day):
        status = LOT_STATUSES.get(str(lot.get('lot_status') or '').upper(), lot.get('lot_status') or 'Опубликован')
        return self.item(lot, stage, event_type, f'{self.headline(lot)}. {lot["title"]}', day, status,
                         self.details(lot, stage, 'published', lot['published_at']), value=lot.get('start_price'),
                         value_unit=lot.get('price_unit') if lot.get('start_price') is not None else None, metrics=self.metrics(lot),
                         raw=lot['raw'])

    def changed_event(self, lot, changes, change_info, version):
        summary = '; '.join(f'{title}: {old} → {new}' for title, old, new in changes)
        reason = text_of(name_of((change_info or {}).get('changeReasonRef')), 300)
        note = text_of((change_info or {}).get('changeReasonText'), 300)
        raw = {'noticeNumber': lot['notice_number'], 'lotNumber': lot['lot_number'], 'version': version,
               'changes': [{'field': title, 'from': old, 'to': new} for title, old, new in changes], 'reason': reason, 'reasonText': note}
        return self.item(lot, f'changed:{version}', 'land_lot_changed', f'Изменены условия лота ({summary}). {lot["title"]}',
                         lot['version_at'], note or reason or 'Изменено', self.details(lot, 'changed', 'published', lot['published_at']),
                         value=lot.get('start_price'), value_unit=lot.get('price_unit') if lot.get('start_price') is not None else None,
                         metrics=self.metrics(lot), raw=raw)

    def cancelled_event(self, lot, reason, day, annulled=False, status_at=None):
        """day is the date of the decision, status_at the publication moment that orders it among the lot's stages."""
        what = 'Результаты торгов аннулированы' if annulled else 'Торги отменены'
        raw = {'noticeNumber': lot['notice_number'], 'lotNumber': lot['lot_number'], 'reason': reason, 'annulled': annulled}
        return self.item(lot, 'cancelled', 'land_lot_cancelled', f'{what}. {lot["title"]}', day, f'{what}: {reason}'[:200],
                         self.details(lot, 'cancelled', 'cancelled', status_at or day, reason), metrics=self.metrics(lot), raw=raw)

    # ------------------------------------------------------------ cancellations, results, contracts

    def cancel_events(self, doc, entry):
        kind, body = structured(doc, 'noticeCancel', 'noticeAnnulment')
        common = body.get('commonInfo') or {}
        number = re.sub(r'\s', '', str(common.get('noticeNumber') or entry.get('regNum') or ''))
        reason = name_of(body.get('cancelReason') or body.get('annulmentReason') or body.get('annulmentReasons')) or 'причина не указана'
        listed = {int(str(lot.get('lotNumber'))) for lot in body.get('lots') or [] if isinstance(lot, dict) and lot.get('lotNumber')}
        published = common.get('publishDate') or entry.get('publishDate')
        day = body.get('decisionDate') or published
        lots = [lot for lot in self.notice_lots(number) if not listed or lot['lot_number'] in listed]
        if not lots:
            return [], 1  # a notice of other property or published before the first export
        # The decision date has no time: the lot status follows the publication moment, or a cancellation published
        # on the day of the notice or of the protocol would sort before them and leave the lot open.
        return [self.cancelled_event(lot, text_of(reason, 300), day, kind == 'noticeAnnulment', published) for lot in lots], 0

    def guess_lot(self, number, lot_number, name, category=None, bidding=None):
        """A lot never seen published (the notice is older than the first export): what its name tells, or None. A stated
        property category decides alone: a category that is not loaded (garages, flats) is not guessed back from the name."""
        if category not in (None, ''):
            property_type = self.config.property_type(category)
        else:
            property_type = ('land' if bidding in ('ZK', 'ZKPT') else None) or land.property_from_text(name)
        if property_type is None:
            return None
        return {'notice_number': number, 'lot_number': lot_number, 'title': text_of(name, 1000) or f'Лот {lot_number} извещения {number}',
                'property_type': property_type, 'deal_type': land.deal_type(bidding, None, (name,), self.config),
                'land_use_class': land.classify(None, (), (), (name,), False, self.config), 'bidding_type_code': bidding,
                'region_code': self.region, 'municipality': land.municipality_from(name), 'cadastral_number': land.cadastral_in(name),
                'area_m2': land.area_in(name),
                'url': f'https://torgi.gov.ru/new/public/notices/view/{number}' if re.fullmatch(r'\d{10,30}', number) else None}

    def lot_of(self, number, lot_number, name, category=None, bidding=None):
        """Lot of a protocol or contract: the stored or parsed one, else a guess unless its notice excluded the lot."""
        found = self.known(number, lot_number)
        if found is None and not self.not_loaded(number, lot_number):
            found = self.guess_lot(number, lot_number, name, category, bidding)
        return found

    def unclassified(self, lot):
        return lot.get('land_use_class') in (None, land.UNKNOWN)

    def outcome_event(self, lot, key, stage, kind, name, inn, price, day, extra_raw, contract=None, status_at=None, outcome=None):
        """land_lot_awarded / land_contract_signed for a legal entity with an INN on a lot that is not residential, else a
        land_lot_result context event that names nobody but a legal entity. A lot of unknown use is linked too, with a
        note to check it: it may be residential."""
        residential = not self.config.scored(lot.get('land_use_class'))
        legal = kind == 'legal'
        signal = legal and not residential
        if stage == 'contract':
            event_type = 'land_contract_signed' if signal else 'land_lot_result'
            done = 'Заключён договор'
        else:
            event_type = 'land_lot_awarded' if signal else 'land_lot_result'
            done = 'Определён победитель' if kind != 'none' else 'Торги не состоялись'
        if kind in ('person', 'entrepreneur'):
            note = 'физическое лицо или ИП, сведения не сохраняются'
        elif kind == 'unknown':
            note = 'сведения о юрлице с ИНН не опубликованы'
        elif kind == 'none':
            note = 'нет допущенных участников или победитель не определён'
        elif residential:
            note = f'{name} (жилая застройка: в инвестиционных сигналах не учитывается)'
        elif self.unclassified(lot):
            note = f'{name} (назначение лота не определено: проверьте, не жилая ли застройка)'
        else:
            note = name
        status = 'contract' if stage == 'contract' else 'awarded' if kind != 'none' else 'finished'
        outcome = {'winner_kind': kind, 'winner_name': name if legal else None, 'winner_inn': inn if legal else None,
                   'final_price': str(price) if price is not None and stage != 'contract' else None, **(contract or {}), **(outcome or {})}
        raw = {'noticeNumber': lot['notice_number'], 'lotNumber': lot['lot_number'], 'winnerKind': kind,
               **({'winnerName': name, 'winnerInn': inn} if legal else {}), **extra_raw}
        return self.item(lot, key, event_type, f'{done}: {note}. {lot["title"]}', day, f'{done}: {note}'[:200],
                         self.details(lot, stage, status, status_at or day, note, outcome), company_name=name if legal else None,
                         inn=inn if legal else None, value=price, value_unit=(lot.get('price_unit') or '₽') if price is not None else None,
                         metrics=self.metrics(lot), raw=raw)

    def participation_event(self, lot, name, inn, place, price, day, has_winner, extra_raw):
        """land_lot_participation: a legal entity with an INN took part in the auction and did not win. Context: it names
        the company for the analyst and the important organisations page, the card is not linked (see README)."""
        residential = not self.config.scored(lot.get('land_use_class'))
        note = f'{name} (жилая застройка)' if residential else name
        status = 'Участник торгов, победил другой участник' if has_winner else 'Участник торгов, победитель не определён'
        raw = {'noticeNumber': lot['notice_number'], 'lotNumber': lot['lot_number'], 'participantName': name, 'participantInn': inn,
               'place': place, 'participantPrice': str(price) if price is not None else None, **extra_raw}
        return self.item(lot, f'participation:{inn}', 'land_lot_participation', f'Участие в торгах: {note}. {lot["title"]}', day,
                         status, self.details(lot, 'participation', None, None, note), company_name=name, inn=inn, value=price,
                         value_unit=(lot.get('price_unit') or '₽') if price is not None else None, metrics=self.metrics(lot), raw=raw)

    def protocol_events(self, doc, entry):
        kind, body = structured(doc, 'protocolResults', 'protocolResultsSA')
        base_info = body.get('protocolBase') or {}
        common = base_info.get('commonInfo') or {}
        number = re.sub(r'\s', '', str(common['noticeNumber']))
        lot_info = body.get('lot') or {}
        lot_number = int(str(lot_info['lotNumber']).strip())
        lot = self.lot_of(number, lot_number, lot_info.get('lotName') or common.get('procedureName'), bidding=entry.get('biddTypeCode'))
        if lot is None:
            return [], 1
        admissions = [a for a in body.get('participantAdmissions') or [] if isinstance(a, dict)]
        admitted = [a for a in admissions if str(a.get('admissionStatus') or '').upper() == 'ADMITTED']
        results = [r for r in body.get('actionResults') or [] if isinstance(r, dict)]
        first = next((r for r in results if str(r.get('place') or '').lower() in ('first', 'winner', '1')), None)
        winner, sole = None, False
        if first is not None:
            winner = next((a for a in admissions if str(a.get('orderNumber')) == str(first.get('orderNumber'))), {})
            price = land.number(first.get('participantPrice'))
        elif len(admitted) == 1 and not results:
            winner, sole, price = admitted[0], True, land.number(lot_info.get('priceMin'))
        else:
            price = None
        kind_of, name, inn = party(winner) if winner is not None else ('none', None, None)
        ended = utc(body.get('actionEndDate')) or utc(body.get('actionDate'))
        extra = {'protocolNumber': common.get('protocolNumber'), 'protocolType': body.get('protocolType'), 'documentType': kind,
                 'publishDate': common.get('publishDate'), 'actionDate': body.get('actionDate'), 'actionEndDate': body.get('actionEndDate'),
                 'applications': base_info.get('applicationsNumber'), 'admitted': len(admitted), 'participants': len(admissions),
                 'soleParticipant': sole, 'decision': text_of(base_info.get('commissionDecision'), 300),
                 'finalPrice': str(price) if price is not None else None, 'openData': entry.get('href')}
        day = common.get('publishDate') or entry.get('publishDate')
        events = [self.outcome_event(lot, 'result', 'result', kind_of, name, inn, price, day, extra,
                                     outcome={'auction_end_at': stamp(ended) if ended else None})]
        # Other admitted participants: only legal entities with an INN are named, persons and entrepreneurs only counted.
        places = {str(r.get('orderNumber')): r for r in results}
        named = {inn} if inn else set()
        for admission in admitted:
            if admission is winner:
                continue
            party_kind, party_name, party_inn = party(admission)
            if party_kind != 'legal' or party_inn in named:
                continue
            named.add(party_inn)
            result = places.get(str(admission.get('orderNumber'))) or {}
            events.append(self.participation_event(
                lot, party_name, party_inn, text_of(result.get('place'), 50), land.number(result.get('participantPrice')), day,
                kind_of != 'none', {'protocolNumber': common.get('protocolNumber'), 'publishDate': common.get('publishDate'),
                                    'openData': entry.get('href')}))
        return events, 0

    def contract_events(self, doc, entry):
        _, body = structured(doc, 'contract')
        subject = body.get('contractSubject') or {}
        if str((subject.get('subjectRF') or {}).get('code') or '') != self.region:
            return [], 1
        reasons = body.get('contractReasons') or {}
        info = body.get('contractInfo') or {}
        common = body.get('commonInfo') or {}
        number = re.sub(r'\s', '', str(reasons.get('noticeNumber') or ''))
        if not number or reasons.get('lotNumber') in (None, ''):
            return [], 1
        lot_number = int(str(reasons['lotNumber']).strip())
        category = (subject.get('category') or {}).get('code')
        lot = self.lot_of(number, lot_number, subject.get('lotName'), category, (reasons.get('biddType') or {}).get('code'))
        if lot is None:
            return [], 1
        lot = dict(lot)
        kind_text = ' '.join(filter(None, (name_of(info.get('contractType')), name_of(info.get('contractKind')))))
        start, end = land.as_day(info.get('startDate')), land.as_day(info.get('endDate'))
        if start and end and end > start and 'аренд' in land.fold(kind_text):
            lot['lease_years'] = land.number(round((end - start).days / 365.25, 1))
        prices = body.get('contractPrice') or {}
        price = land.number(prices.get('contractPrice'))
        period = str(prices.get('paymentPeriod') or '').upper()
        lot['price_unit'] = {'MONTH': '₽/мес', 'YEAR': '₽/год'}.get(period, lot.get('price_unit') or '₽')
        kind_of, name, inn = party(body.get('partner'))
        signed = info.get('signingDate') or common.get('publishDate') or entry.get('publishDate')
        contract = {'contract_number': text_of(common.get('contractNumber') or entry.get('regNum'), 100),
                    'contract_date': str(land.as_day(signed)) if land.as_day(signed) else None,
                    'contract_price': str(price) if price is not None else None}
        extra = {'contractNumber': contract['contract_number'], 'contractType': kind_text or None, 'signingDate': info.get('signingDate'),
                 'startDate': info.get('startDate'), 'endDate': info.get('endDate'), 'contractPrice': prices.get('contractPrice'),
                 'paymentPeriod': prices.get('paymentPeriod'), 'protocolNumber': reasons.get('protocolNumber'),
                 'winnerType': (body.get('partner') or {}).get('winnerType'), 'openData': entry.get('href')}
        # The status follows the publication: a signing date has no time and would fall before the protocol of the same day.
        published = common.get('publishDate') or entry.get('publishDate') or signed
        return [self.outcome_event(lot, 'contract', 'contract', kind_of, name, inn, price, signed, extra, contract, published)], 0


def positive(value):
    """A price of 0 means «not stated» (a notice of intent to provide land has none)."""
    amount = land.number(value)
    return amount if amount is not None and amount > 0 else None


def first_published(common, conditions, version):
    """Publication date of a notice. A later version carries its own date: the first one is not given, the start of
    applications is the closest known date to it."""
    published = utc(common.get('publishDate')) or clock()
    started = utc(conditions.get('biddStartTime'))
    return min(published, started) if version > 1 and started else published


def fold_name(value):
    return land.fold(name_of(value) if isinstance(value, dict) else value)
