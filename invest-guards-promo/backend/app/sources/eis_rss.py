"""Regional EIS notices. RSS buyers are context only."""
import re
from datetime import date, datetime, timedelta, timezone
from xml.etree import ElementTree as ET
from html import unescape
from urllib.parse import parse_qs, urlsplit

from . import Batch, EventItem, SourceAdapter, SourceDataError, register

MSK = timezone(timedelta(hours=3))

FEED = 'https://zakupki.gov.ru/epz/order/extendedsearch/rss.html'
REGION = '66000000000'
LIMIT = 200


def xml(data):
    if b'<!DOCTYPE' in data or b'\x00' in data:
        raise SourceDataError('ЕИС RSS: недопустимый формат XML.')
    try:
        return ET.fromstring(data)
    except (ET.ParseError, LookupError, ValueError) as exc:
        raise SourceDataError('ЕИС RSS: некорректный XML.') from exc


def relevant(subject):
    text = subject.lower().replace('ё', 'е')
    if re.search(r'канцеляр|уборк|обслуживани|текущ\w* ремонт|расходн\w* материал|запасн\w* част', text):
        return False
    if re.search(r'тех(?:нологическ\w* )?присоедин|\bстан(?:ок|к\w*)\b|технологическ\w* (?:лини|оборудован)', text):
        return True
    site = re.search(r'производствен|промышлен|\bзавод|\bцех|фабрик|индустриальн', text)
    return bool(site and re.search(r'строительств|проектирова|проектн\w* документац|реконструкц|оборудован', text))


def parse_feed(data):
    return _parse_root(xml(data))


def _parse_root(root):
    if root.tag != 'rss' or root.find('channel') is None:
        raise SourceDataError('ЕИС: ожидалась лента RSS.')
    query = parse_qs(urlsplit(root.findtext('channel/link') or '').query)
    if any(query.get(key) != [REGION] for key in ('customerPlace', 'customerPlaceCodes')):
        raise SourceDataError('ЕИС RSS: регион заказчика не подтверждён.')
    events = {}
    parsed = 0
    items = root.findall('channel/item')
    for item in items:
        text = ' '.join(unescape(re.sub('<[^>]+>', ' ', item.findtext('description') or '')).split())
        text = text.split('Найденный результат:')[-1]
        subject = re.search(r'Наименование объекта закупки:\s*(.+?)\s+Размещение выполняется по:\s*(44|223)-ФЗ', text, re.I)
        buyer = re.search(r'Наименование заказчика:\s*(.+?)\s+(?:Начальная цена|Валюта:|Размещено:)', text, re.I)
        link = (item.findtext('link') or '').strip()
        parts = urlsplit(link)
        numbers = parse_qs(parts.query).get('regNumber', [])
        if (not subject or not buyer or parts.scheme != 'https' or parts.netloc != 'zakupki.gov.ru'
                or len(numbers) != 1 or not re.fullmatch('[0-9]{11,19}', numbers[0])):
            continue
        parsed += 1
        if not relevant(subject[1]) or re.search(r'Этап размещения:\s*Закупка отменена', text, re.I):
            continue
        key = f'{subject[2]}:notice:{numbers[0]}'
        placed = re.search(r'Размещено:\s*(\d{2}\.\d{2}\.\d{4})', text)
        try:
            day = datetime.strptime(placed[1], '%d.%m.%Y').date() if placed else None
        except ValueError:
            day = None
        events[key] = EventItem(event_type='eis_context', external_id=key, title=subject[1],
                                company_name=buyer[1], url=link, event_date=day,
                                raw={'law': subject[2], 'number': numbers[0], 'customerPlace': REGION})
    if items and not parsed:
        raise SourceDataError('ЕИС: не распознана структура извещений RSS.')
    return Batch(events=list(events.values()), rejected=len(items) - parsed)


@register('eis_rss')
class EisRssAdapter(SourceAdapter):
    def page(self, law, day, low=None, high=None):
        stamp = day.strftime('%d.%m.%Y')
        params = {
            'morphology': 'on', 'pageNumber': '1', 'sortDirection': 'false',
            'recordsPerPage': f'_{LIMIT}', 'showLotsInfoHidden': 'false', 'sortBy': 'UPDATE_DATE',
            f'fz{law}': 'on', 'af': 'on', 'ca': 'on', 'pc': 'on', 'pa': 'on',
            'currencyIdGeneral': '-1', 'customerPlace': REGION, 'customerPlaceCodes': REGION,
            'gws': 'Выберите тип закупки', 'publishDateFrom': stamp, 'publishDateTo': stamp,
        }
        if low is not None:
            params['priceFromGeneral'] = str(low)
        if high is not None:
            params['priceToGeneral'] = str(high)
        response = self.request(FEED, params=params, follow_redirects=False)
        if response.is_redirect:
            raise SourceDataError("ЕИС RSS: неожиданный редирект.")
        root = xml(response.content)
        batch = _parse_root(root)
        if any(e.raw['law'] != law or e.event_date != day for e in batch.events):
            raise SourceDataError('ЕИС RSS: ответ не соответствует закону или дате публикации.')
        return batch, root.findall('channel/item')

    def collect_day(self, law, day):
        # pageNumber repeats the first page. Keep parent results (including unpriced
        # notices) and overlap integer bounds because EIS rounds fractional filters.
        ranges = [(None, None)]
        seen = set()
        for _ in range(31):
            low, high = ranges.pop()
            batch, items = self.page(law, day, low, high)
            fresh = [e for e in batch.events if e.external_id not in seen]
            seen.update(e.external_id for e in fresh)
            if fresh or batch.rejected:
                yield Batch(events=fresh, rejected=batch.rejected)
            if len(items) >= LIMIT:
                prices = []
                for item in items:
                    text = re.sub('<[^>]+>', ' ', item.findtext('description') or '')
                    match = re.search(r'Начальная цена контракта:\s*([0-9]+)', text, re.I)
                    if match:
                        prices.append(int(match[1]))
                pivot = 1_000_000 if low is None and high is None else None
                if pivot is None:
                    interior = sorted(p for p in prices if (low is None or low < p) and (high is None or p < high))
                    if not interior:
                        break
                    pivot = interior[len(interior) // 2]
                ranges.extend([(pivot, high), (low, pivot)])
            if not ranges:
                return
        raise SourceDataError(f'ЕИС RSS: возможна неполная выгрузка за {day} по {law}-ФЗ, достигнут лимит.')

    def fetch(self, cursor):
        today = datetime.now(MSK).date()
        day = date.fromisoformat(cursor['day']) if cursor and 'day' in cursor else today - timedelta(days=1)
        failure = None
        while day <= today:
            for law in ('44', '223'):
                try:
                    yield from self.collect_day(law, day)
                except SourceDataError as error:
                    failure = error
            # Revisit the open day until the first successful run after midnight.
            day += timedelta(days=1)
            if failure is None:
                yield Batch(cursor={'day': min(day, today).isoformat()})
        if failure:
            raise failure

    def check(self):
        self.page('44', datetime.now(MSK).date())
        return True, 'ЕИС RSS: получена лента по региону 66.'
