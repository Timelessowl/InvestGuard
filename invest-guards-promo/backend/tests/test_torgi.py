"""ГИС Торги through MockTransport: open data register, daily files, region filter, lots and their classification,
versions, results without a legal winner, cancellations, contracts, request cap, errors, API and linking.
Everything here is synthetic: organisations, INNs with region code 00, addresses and contacts (present only to prove
that they are dropped)."""
import copy
import json
from datetime import datetime, timezone

import httpx
import pytest
from sqlalchemy import select, text

from app import land
from app.database import EventRecord, EventVersionRecord, LandLotRecord, SyncStateRecord
from app.linking import link_pending_events
from app.sources import base, torgi
from app.sources.runner import sync_source
from conftest import api_client
from fakes import make_inn, set_card
from test_source_runner import make_api

BASE = 'https://torgi.gov.ru/new/opendata'
NOW = datetime(2026, 12, 8, 6, 0, tzinfo=timezone.utc)
ORG = '2100000001'
ORG_INN = make_inn('000000901')
PLANT_INN = make_inn('000000101')
DEVELOPER_INN = make_inn('000000202')
N1, N2, N3, N4 = '21000000010000000001', '21000000010000000002', '21000000010000000003', '21000000010000000004'
CONTACTS = {'contPerson': 'Контактова Анна Петровна', 'tel': '+7(000)000-00-00', 'email': 'organizer@example.org'}
SETS = {'notice': '7710568760-notice', 'protocol': '7710568760-protocol', 'contract': '7710568760-contract'}


def doc(kind, body):
    return {'exportObject': {'structuredObject': {kind: body}, 'attachments': [{'contentId': 'x', 'detachedSignature': 'MIIc'}]}}


def land_lot(number=1, vri=('6.9', 'Склады'), area=4.2, okei='059', price='1250000.00', cadastral='66:58:0000000:101',
             address='обл. Свердловская, г.о. Первоуральск, г. Первоуральск, ул. Тестовая, з/у 1', category=('301', 'Земли населенных пунктов'),
             contract='Договор аренды', years=None, status='PUBLISHED', name='Земельный участок под склад', zones=()):
    characteristics = [{'code': 'PermittedUse', 'name': 'Основной вид разрешенного использования',
                        'characteristicValue': [{'code': vri[0], 'name': vri[1]}]} if vri else None,
                       {'code': 'CadastralNumber', 'name': 'Кадастровый номер', 'characteristicValue': cadastral} if cadastral else None,
                       {'code': 'SquareZU', 'name': 'Площадь', 'characteristicValue': area, 'OKEI': {'code': okei, 'name': 'Гектар'}},
                       {'code': 'territorialZones', 'name': 'Зоны', 'characteristicValue': [{'code': z, 'name': z} for z in zones]}]
    details = [{'code': 'DA_contractType_EA(ZK)', 'name': 'Вид договора', 'value': {'code': 'x', 'name': contract}},
               {'code': 'DA_applicationAddressRules_EA(ZK)', 'name': 'Порядок подачи', 'value': 'Звонить +7 (000) 000-00-01'}]
    if years:
        details.append({'code': 'DA_contractYears_EA(ZK)', 'name': 'Срок действия договора - лет', 'value': years})
    return {'lotNumber': number, 'lotStatus': status, 'lotName': name, 'lotDescription': f'{name}, кадастровый номер {cadastral}',
            'priceMin': price, 'currency': {'code': '643', 'name': 'Российский рубль'},
            'biddingObjectInfo': {'subjectRF': {'code': '66', 'name': 'Свердловская область'}, 'estateAddress': address,
                                  'category': {'code': category[0], 'name': category[1]},
                                  'ownershipForms': {'code': '97', 'name': 'Государственная собственность (неразграниченная)'},
                                  'characteristics': [c for c in characteristics if c]},
            'additionalDetails': details, 'docs': [{'id': 'd1', 'name': 'Документация.pdf'}]}


def premises_lot():
    lot = land_lot(name='Аренда нежилого помещения 120 кв. м', category=('11', 'Нежилые помещения'), vri=None, cadastral=None,
                   address='обл. Свердловская г. Екатеринбург, ул. Примерная, д. 2', price='45000.00')
    lot['biddingObjectInfo']['characteristics'] = [
        {'code': 'cadastralNumberObjectRealty', 'name': 'Кадастровый номер здания', 'characteristicValue': '66:41:0000000:202'},
        {'code': 'totalAreaRealty', 'name': 'Общая площадь', 'characteristicValue': 120, 'OKEI': {'code': '055', 'name': 'Квадратный метр'}}]
    lot['additionalDetails'] = [{'code': 'DA_contractType_EA(147)', 'name': 'Вид договора', 'value': {'code': '2', 'name': 'Договор аренды'}},
                                {'code': 'DA_priceMinFor_1_EA(147)', 'name': 'Начальная цена указана за:',
                                 'value': {'code': 's', 'name': 'Арендный платеж за месяц'}},
                                {'code': 'DA_contractYears_EA(147)', 'name': 'Срок действия договора - лет', 'value': 5},
                                {'code': 'DA_intendedUse_EA(147)', 'name': 'Целевое назначение', 'value': 'офисное назначение'}]
    return lot


def notice(number, lots, version=1, published='2026-12-05T05:00:00.000Z', bidd=('ZK', 'Аренда и продажа земельных участков'),
           end='2027-01-20T10:00:00.000Z', change=None):
    body = {'schemeVersion': '5.3', 'id': f'{number}-{version}', 'version': version,
            'commonInfo': {'noticeNumber': number, 'biddType': {'code': bidd[0], 'name': bidd[1]},
                           'biddForm': {'code': 'EA', 'name': 'Электронный аукцион'}, 'publishDate': published,
                           'procedureName': 'Аукцион на право заключения договора', 'href': f'https://torgi.gov.ru/new/public/notices/view/{number}'},
            'bidderOrg': {'orgInfo': {'code': ORG, 'name': 'Администрация Тестового городского округа', 'INN': ORG_INN, 'OGRN': '1020000000019',
                                      'orgType': 'AGENCY', 'legalAddress': '000000, Тестовая обл.'}, 'contactInfo': dict(CONTACTS)},
            'rightHolderInfo': {'biddOrgRightHolder': True},
            'lots': lots, 'biddConditions': {'biddStartTime': '2026-12-05T04:00:00.000Z', 'biddEndTime': end},
            'timeZone': {'code': 'TM193', 'name': 'МСК+2'}}
    if change:
        body['changeInfo'] = {'changeReasonRef': {'code': 'decision_organizer', 'name': 'По решению организатора торгов'},
                              'changeReasonText': change}
    return doc('notice', body)


def protocol(number, lot_number, winner=None, others=(), price='1900000.00', published='2026-12-07T06:00:00.000Z', name='Участок'):
    admissions, results = [], []
    for order, participant in enumerate([winner, *others] if winner else list(others), start=1):
        admissions.append({'orderNumber': str(order), 'admissionStatus': 'ADMITTED', **participant})
        results.append({'orderNumber': str(order), 'participantPrice': price if order == 1 else '1300000.00',
                        'place': 'First' if order == 1 and winner else 'Other'})
    return doc('protocolResults', {
        'schemeVersion': '5.3', 'protocolType': 'AUCTION_RESULTS_ZK',
        'protocolBase': {'id': 'p', 'version': 1, 'applicationsNumber': len(admissions),
                         'commonInfo': {'noticeNumber': number, 'procedureName': name, 'protocolNumber': f'{number}{lot_number:03d}01',
                                        'publishDate': published},
                         'commissionMembers': [{'FIO': {'lastName': 'Членова Мария Ивановна'}, 'position': 'член комиссии'}],
                         'commissionDecision': 'Определен победитель'},
        'lot': {'lotNumber': lot_number, 'lotName': name, 'priceMin': '1250000.00'}, 'participantAdmissions': admissions,
        'actionDate': '2026-12-06T06:00:00.000Z', 'actionResults': results})


LEGAL = {'orgType': 'LEGAL_ENTITY', 'INN': PLANT_INN, 'KPP': '000001001', 'fullName': 'ООО «Тестовый завод»', 'address': 'г. Тестовск'}
PERSON = {'orgType': 'INDIVIDUAL_PERSON', 'INN': '000000000099', 'FIO': {'lastName': 'Тестов', 'firstName': 'Пётр', 'middleName': 'Иванович'},
          'address': 'г. Тестовск, кв. 1'}
TRADER = {'orgType': 'INDIVIDUAL_ENTREPRENEUR', 'INN': '000000000088', 'fullName': 'ИП Тестов Пётр Иванович', 'address': 'г. Тестовск'}


def contract(number, lot_number, partner, region='66', signed='2026-12-07', price='2000000.00', kind='Договор аренды земельного участка'):
    return doc('contract', {
        'schemeVersion': '5.3', 'id': 'c', 'version': 1,
        'commonInfo': {'contractNumber': f'2026{ORG}{lot_number:010d}', 'publishDate': f'{signed}T08:00:00.000Z'},
        'contractInfo': {'contractType': {'code': '23', 'name': kind}, 'contractKind': {'code': 'leaseContract', 'name': 'Договор аренды'},
                         'signingDate': signed, 'startDate': signed, 'endDate': '2036-12-06'},
        'contractReasons': {'noticeNumber': number, 'biddType': {'code': 'ZK', 'name': 'Аренда и продажа земельных участков'},
                            'lotNumber': lot_number, 'protocolNumber': f'{number}00101'},
        'contractSubject': {'lotName': 'Земельный участок', 'category': {'code': '301', 'name': 'Земли населенных пунктов'},
                            'subjectRF': {'code': region, 'name': 'Свердловская область' if region == '66' else 'Другая область'}},
        'contractPrice': {'contractPrice': price, 'currency': {'code': 'RUB'}, 'paymentPeriod': 'YEAR'},
        'partner': partner})


def cancel(number, reason='По решению организатора торгов'):
    return doc('noticeCancel', {'schemeVersion': '5.3', 'commonInfo': {'noticeNumber': number, 'publishDate': '2026-12-07T09:00:00.000Z'},
                                'cancelReason': {'code': 'CR2', 'name': reason}, 'decisionDate': '2026-12-06'})


class FakeTorgi:
    """Open data section: register, meta.json per set built from published days, data files and documents by URL."""

    def __init__(self):
        self.days = {name: {} for name in SETS}  # set -> {'20261205': [entries]}
        self.docs, self.fail, self.requests = {}, {}, []

    def entry(self, name, kind, reg, body, region='66', bidd='ZK', published='2026-12-05T05:00:00.000Z', org=ORG):
        href = f'{BASE}/{SETS[name]}/docs/{kind}_{reg}_{len(self.docs)}.json'
        self.docs[href] = body
        item = {'bidderOrgCode': org, 'rightHolderCode': org, 'documentType': kind, 'regNum': reg, 'publishDate': published, 'href': href}
        if name != 'contract':
            item.update(biddTypeCode=bidd, subjectEstateCode=region, ownershipFormsCode='97', subjectRightHolderCode=region)
        return item

    def publish(self, name, day, *entries):
        self.days[name].setdefault(day, []).extend(entries)

    def file_url(self, name, day):
        following = f'{day[:6]}{int(day[6:]) + 1:02d}'
        return f'{BASE}/{SETS[name]}/data-{day}T0000-{following}T0000-structure-20240401.json'

    def __call__(self, request):
        url = str(request.url)
        self.requests.append(url)
        if url in self.fail:
            return httpx.Response(self.fail[url], json={'status': self.fail[url]})
        if url == f'{BASE}/list.json':
            return httpx.Response(200, json={'meta': [{'identifier': i, 'title': i, 'link': f'{BASE}/{i}/meta.json'} for i in SETS.values()]})
        for name, identifier in SETS.items():
            if url == f'{BASE}/{identifier}/meta.json':
                files = [{'source': f'{BASE}/{identifier}/data-20261001T0000-20261101T0000-structure-20240401.json', 'created': '20261101T0000'}]
                files += [{'source': self.file_url(name, day), 'created': day} for day in sorted(self.days[name])]
                return httpx.Response(200, json={'identifier': identifier, 'publisher': {'name': 'Тестов', 'mbox': 'x@example.org'},
                                                 'data': files})
            for day, entries in self.days[name].items():
                if url == self.file_url(name, day):
                    return httpx.Response(200, json={'listObjects': entries})
        if url in self.docs:
            return httpx.Response(200, json=self.docs[url])
        return httpx.Response(404, json={'status': 404, 'error': 'Not Found'})

    def fetched(self, part):
        return [url for url in self.requests if part in url]


@pytest.fixture
def pauses(monkeypatch):
    waits = []
    monkeypatch.setattr(base, 'pause', waits.append)
    return waits


@pytest.fixture
def clock(monkeypatch):
    moments = [NOW]
    monkeypatch.setattr(torgi, 'clock', lambda: moments[0])
    return moments


def run(api):
    with api.app.state.sessions() as db:
        return sync_source(db, 'torgi', api.app.state.http)


def events(api):
    with api.app.state.sessions() as db:
        return {e.external_id: e for e in db.scalars(select(EventRecord).where(EventRecord.source_id == 'torgi'))}


def lots(api):
    with api.app.state.sessions() as db:
        return {(r.notice_number, r.lot_number): r for r in db.scalars(select(LandLotRecord))}


def first_day(fake):
    """12.05: an industrial and a residential land lot, office premises for rent, a car of the region and a lot elsewhere."""
    fake.publish('notice', '20261205',
                 fake.entry('notice', 'notice', N1, notice(N1, [land_lot(1, years=10), land_lot(
                     2, vri=('2.1', 'Для индивидуального жилищного строительства'), area=1500, okei='055', price='90000.00',
                     cadastral='66:58:0000000:102', name='Участок для ИЖС', zones=('residential',))])),
                 fake.entry('notice', 'notice', N2, notice(N2, [premises_lot()], bidd=('67FAS_147FAS', 'Аренда'),
                                                           published='2026-12-05T07:00:00.000Z'), bidd='67FAS_147FAS',
                            published='2026-12-05T07:00:00.000Z'),
                 fake.entry('notice', 'notice', N3, notice(N3, [land_lot(category=('100001', 'Легковые автомобили'), name='Автомобиль')],
                                                           bidd=('178FZ', 'Приватизация')), bidd='178FZ'),
                 fake.entry('notice', 'notice', N4, notice(N4, [land_lot()]), region='74'),
                 fake.entry('notice', 'clarifications', N1, {}))


def test_first_export_keeps_region_lots_and_drops_contacts(database_url, pauses, clock):
    fake = FakeTorgi()
    first_day(fake)
    with api_client(make_api(database_url, fake)) as api:
        result = run(api)
        assert result['status'] == 'ok', result
        assert (result['inserted'], result['rejected']) == (3, 1), 'three lots; the car is dropped'
        assert not fake.fetched('20261001T0000'), 'a month file before the first export is not read'
        assert not fake.fetched(f'notice_{N4}') and not fake.fetched('clarifications'), 'another region and clarifications are not read'
        assert pauses and all(wait == 60 for wait in pauses), 'a minute between requests, as robots.txt asks'
        found = events(api)
        industrial, residential = found[f'{N1}:1:published'], found[f'{N1}:2:published']
        assert industrial.event_type == 'land_lot_published' and industrial.inn is None and industrial.company_name is None
        assert industrial.title.startswith('Аренда: земельный участок. Земельный участок под склад')
        assert (industrial.municipality, industrial.cadastral_number, industrial.location_precision) == ('Первоуральск', '66:58:0000000:101',
                                                                                                         'municipality')
        assert industrial.event_date.isoformat() == '2026-12-05' and industrial.value == 1250000 and industrial.value_unit == '₽'
        assert industrial.url == f'https://torgi.gov.ru/new/public/notices/view/{N1}'
        metrics = {m['name']: m['value'] for m in industrial.metrics}
        assert metrics == {'property_type': 'Земельный участок', 'land_use': 'Производство и склады', 'area': 42000.0, 'vri': '6.9 Склады',
                           'lease_years': 10.0, 'bid_end': '2027-01-20'}
        dumped = json.dumps([e.raw for e in found.values()], ensure_ascii=False)
        for secret in ('Контактова', 'organizer@example.org', '000-00-00', 'contactInfo', 'contPerson', 'MIIc'):
            assert secret not in dumped
        assert industrial.raw['organizer'] == {'code': ORG, 'name': 'Администрация Тестового городского округа', 'INN': ORG_INN,
                                               'OGRN': '1020000000019'}
        stored = lots(api)
        plant, house, office = stored[(N1, 1)], stored[(N1, 2)], stored[(N2, 1)]
        assert (plant.property_type, plant.deal_type, plant.land_use_class, plant.vri_code, plant.area_m2) == ('land', 'lease', 'industrial',
                                                                                                             '6.9', 42000)
        assert (plant.status, plant.lease_years, plant.organizer_inn, plant.winner_kind) == ('published', 10, ORG_INN, None)
        assert plant.bid_end_at == datetime(2027, 1, 20, 10, tzinfo=timezone.utc) and plant.notice_version == 1
        assert (house.land_use_class, house.area_m2, house.municipality) == ('residential', 1500, 'Первоуральск')
        assert (office.property_type, office.land_use_class, office.price_unit, office.lease_years) == ('premises', 'commercial', '₽/мес', 5)
        assert (office.municipality, office.cadastral_number, office.area_m2) == ('Екатеринбург', '66:41:0000000:202', 120)
        with api.app.state.sessions() as db:
            position = db.get(SyncStateRecord, 'torgi').sync_cursor
        assert position['notice'] == {'since': '2026-12-05T21:00:00Z', 'file': None, 'index': 0}
        assert position['protocol'] == {'since': '2026-11-30T21:00:00Z'}, 'no protocol files yet: a week back'
        counts = link_pending_events(api.app.state.sessions)
        assert counts['context'] == 3 and counts['linked'] == 0, 'publication alone links nobody'


def test_repeated_processing_changes_nothing(database_url, pauses, clock):
    fake = FakeTorgi()
    first_day(fake)
    with api_client(make_api(database_url, fake)) as api:
        assert run(api)['inserted'] == 3
        before = len(fake.requests)
        again = run(api)
        assert again['status'] == 'ok' and (again['fetched'], again['inserted']) == (0, 0)
        assert len(fake.requests) == before + 3, 'only meta.json of the three sets: no new files'
        with api.app.state.sessions() as db:
            db.execute(text("UPDATE source_sync_state SET sync_cursor = NULL WHERE source_id = 'torgi'"))
            db.commit()
        replay = run(api)
        assert (replay['inserted'], replay['updated'], replay['unchanged']) == (0, 0, 3), 'the same files again are unchanged'
        with api.app.state.sessions() as db:
            assert db.scalar(text("SELECT count(*) FROM source_events WHERE source_id = 'torgi'")) == 3
            assert db.scalar(text('SELECT count(*) FROM land_lots')) == 3
            assert db.scalar(text('SELECT count(*) FROM land_lot_events')) == 3
            assert not list(db.scalars(select(EventVersionRecord)))


def test_lot_change_winner_and_contract(database_url, pauses, clock):
    fake = FakeTorgi()
    first_day(fake)
    with api_client(make_api(database_url, fake)) as api:
        run(api)
        changed = land_lot(1, years=10, price='1500000.00')
        fake.publish('notice', '20261206', fake.entry('notice', 'notice', N1, notice(
            N1, [changed, land_lot(2, vri=('2.1', 'Для индивидуального жилищного строительства'), area=1500, okei='055', price='90000.00',
                               cadastral='66:58:0000000:102', name='Участок для ИЖС', zones=('residential',))],
            version=2, published='2026-12-06T05:00:00.000Z', change='Изменение начальной цены'),
            published='2026-12-06T05:00:00.000Z'))
        second = run(api)
        assert (second['inserted'], second['updated'], second['unchanged']) == (1, 2, 0), 'a change event; both lots get version 2'
        found = events(api)
        change = found[f'{N1}:1:changed:2']
        assert change.event_type == 'land_lot_changed' and change.status == 'Изменение начальной цены'
        assert change.title.startswith('Изменены условия лота (начальная цена: 1 250 000 → 1 500 000). Земельный участок')
        assert change.raw['changes'] == [{'field': 'начальная цена', 'from': '1 250 000', 'to': '1 500 000'}]
        assert f'{N1}:2:changed:2' not in found, 'nothing changed in lot 2 but the version'
        assert change.event_date.isoformat() == '2026-12-06' and found[f'{N1}:1:published'].event_date.isoformat() == '2026-12-05'
        with api.app.state.sessions() as db:
            versions = list(db.scalars(select(EventVersionRecord).where(EventVersionRecord.event_id == found[f'{N1}:1:published'].id)))
        assert len(versions) == 1 and float(versions[0].fields['value']) == 1250000, 'the published event keeps the old version'
        plant = lots(api)[(N1, 1)]
        assert (plant.start_price, plant.notice_version, plant.published_at) == (1500000, 2, datetime(2026, 12, 5, 5, tzinfo=timezone.utc))
        fake.publish('protocol', '20261207', fake.entry('protocol', 'protocolResults', f'{N1}00101', protocol(N1, 1, LEGAL, [PERSON]),
                                                        published='2026-12-07T06:00:00.000Z'))
        fake.publish('contract', '20261207', fake.entry('contract', 'contract', f'2026{ORG}1', contract(N1, 1, {
            'name': 'ООО «Тестовый завод»', 'INN': PLANT_INN, 'winnerType': 'WINNER', 'partnerType': 'BUSINESS_RF', 'isBusiness': True,
            'place': 'First'}), published='2026-12-07T08:00:00.000Z'))
        third = run(api)
        assert third['status'] == 'ok' and third['inserted'] == 2, third
        found = events(api)
        awarded, signed = found[f'{N1}:1:result'], found[f'{N1}:1:contract']
        assert (awarded.event_type, awarded.inn, awarded.company_name) == ('land_lot_awarded', PLANT_INN, 'ООО «Тестовый завод»')
        assert awarded.value == 1900000 and awarded.municipality == 'Первоуральск' and awarded.cadastral_number == '66:58:0000000:101'
        assert 'Тестов' not in json.dumps(awarded.raw, ensure_ascii=False).replace('Тестовый', '')
        assert awarded.raw['admitted'] == 2 and 'participantAdmissions' not in awarded.raw and 'commissionMembers' not in awarded.raw
        assert (signed.event_type, signed.inn, signed.value, signed.value_unit) == ('land_contract_signed', PLANT_INN, 2000000, '₽/год')
        plant = lots(api)[(N1, 1)]
        assert (plant.status, plant.winner_kind, plant.winner_inn, plant.winner_name) == ('contract', 'legal', PLANT_INN, 'ООО «Тестовый завод»')
        assert (plant.final_price, plant.contract_price, plant.contract_date.isoformat()) == (1900000, 2000000, '2026-12-07')
        # Linking: by the confirmed INN to the company's card in the same municipality.
        set_card(api.app.state.sessions, 'INV-0254', inn=PLANT_INN, city='Первоуральск')
        link_pending_events(api.app.state.sessions)
        statuses = {key: e.processing_status for key, e in events(api).items()}
        assert statuses[f'{N1}:1:result'] == 'linked' and statuses[f'{N1}:1:contract'] == 'linked'
        assert statuses[f'{N1}:1:published'] == 'context' and statuses[f'{N1}:1:changed:2'] == 'context'
        evidence = api.get('/api/candidates/INV-0254').json()['evidence']
        assert {e.get('eventType') for e in evidence} >= {'land_lot_awarded', 'land_contract_signed'}


def test_results_without_a_legal_winner_link_nobody(database_url, pauses, clock):
    fake = FakeTorgi()
    first_day(fake)
    fake.publish('protocol', '20261207',
                 fake.entry('protocol', 'protocolResults', f'{N1}00101', protocol(N1, 1, PERSON, [LEGAL])),
                 fake.entry('protocol', 'protocolResults', f'{N1}00201', protocol(N1, 2, dict(LEGAL, INN=DEVELOPER_INN,
                                                                                               fullName='ООО «Тестовый девелопер»'))),
                 fake.entry('protocol', 'protocolResults', f'{N2}00101', protocol(N2, 1, None)),
                 fake.entry('protocol', 'protocolResults', f'{N4}00101', protocol(N4, 1, LEGAL, name='Автомобиль легковой'), bidd='178FZ'),
                 fake.entry('protocol', 'protocolResults', f'{N3}00101', protocol(
                     N3, 1, TRADER, name='Земельный участок 66:41:0000000:555, г. Екатеринбург')))
    with api_client(make_api(database_url, fake)) as api:
        result = run(api)
        assert result['status'] == 'ok' and result['rejected'] == 2, 'the car of the first day and the car of an unknown notice'
        found = events(api)
        person = found[f'{N1}:1:result']
        assert person.event_type == 'land_lot_result' and person.inn is None and person.company_name is None
        assert 'физическое лицо или ИП' in person.status
        dumped = json.dumps(person.raw, ensure_ascii=False)
        assert '000000000099' not in dumped and 'Пётр' not in dumped and PLANT_INN not in dumped, 'neither the person nor other participants'
        houses = found[f'{N1}:2:result']
        assert (houses.event_type, houses.inn, houses.company_name) == ('land_lot_result', DEVELOPER_INN, 'ООО «Тестовый девелопер»')
        assert 'жилая застройка' in houses.status
        empty = found[f'{N2}:1:result']
        assert empty.event_type == 'land_lot_result' and empty.status.startswith('Торги не состоялись')
        guessed = found[f'{N3}:1:result']
        assert guessed.event_type == 'land_lot_result' and guessed.municipality == 'Екатеринбург' and guessed.cadastral_number == '66:41:0000000:555'
        assert f'{N4}:1:result' not in found
        stored = lots(api)
        assert (stored[(N1, 1)].status, stored[(N1, 1)].winner_kind, stored[(N1, 1)].winner_inn) == ('awarded', 'person', None)
        assert (stored[(N2, 1)].status, stored[(N2, 1)].winner_kind) == ('finished', 'none')
        assert (stored[(N3, 1)].property_type, stored[(N3, 1)].winner_kind, stored[(N3, 1)].notice_version) == ('land', 'entrepreneur', None)
        counts = link_pending_events(api.app.state.sessions)
        assert counts['linked'] == 0 and counts['review'] == 0 and counts['waiting'] == 0, 'results without a legal winner are context'
        # The notice met after its result fills the description but keeps the result status.
        fake.publish('notice', '20261207', fake.entry('notice', 'notice', N3, notice(N3, [land_lot(
            1, cadastral='66:41:0000000:555', address='обл. Свердловская, г. Екатеринбург, ул. Тестовая, 5')], bidd=('ZK', 'Земля'))))
        run(api)
        late = lots(api)[(N3, 1)]
        assert (late.status, late.land_use_class, late.notice_version, late.area_m2) == ('awarded', 'industrial', 1, 42000)


def test_cancellation_and_contract_filters(database_url, pauses, clock):
    fake = FakeTorgi()
    first_day(fake)
    fake.publish('notice', '20261207', fake.entry('notice', 'noticeCancel', N2, cancel(N2), published='2026-12-07T09:00:00.000Z'),
                 fake.entry('notice', 'noticeCancel', '21000000099999999999', cancel('21000000099999999999')))
    fake.publish('contract', '20261207',
                 fake.entry('contract', 'contract', 'c-1', contract(N1, 2, {'name': 'Тестов Пётр Иванович', 'INN': '000000000099',
                                                                            'partnerType': 'BUSINESS_RF', 'isBusiness': False})),
                 fake.entry('contract', 'contract', 'c-2', contract(N1, 1, LEGAL | {'name': 'ООО «Тестовый завод»'}, region='45')),
                 fake.entry('contract', 'contract', 'c-3', contract(N1, 1, LEGAL), org='2100000777'))
    with api_client(make_api(database_url, fake)) as api:
        result = run(api)
        assert result['status'] == 'ok' and result['rejected'] == 3, 'the car, an unknown notice cancelled, a contract of another region'
        assert not fake.fetched('contract_c-3'), 'contracts of other organizers are not read'
        found = events(api)
        cancelled = found[f'{N2}:1:cancelled']
        assert cancelled.event_type == 'land_lot_cancelled' and 'По решению организатора' in cancelled.status
        assert cancelled.event_date.isoformat() == '2026-12-06'
        assert lots(api)[(N2, 1)].status == 'cancelled'
        person = found[f'{N1}:2:contract']
        assert person.event_type == 'land_lot_result' and person.inn is None and 'Тестов' not in json.dumps(person.raw, ensure_ascii=False)
        assert lots(api)[(N1, 2)].status == 'contract' and lots(api)[(N1, 2)].winner_kind == 'person'
        assert f'{N1}:1:contract' not in found


def test_request_cap_ends_the_run_and_the_next_one_continues(database_url, pauses, clock, monkeypatch):
    fake = FakeTorgi()
    first_day(fake)
    monkeypatch.setenv('TORGI_MAX_REQUESTS', '3')
    with api_client(make_api(database_url, fake)) as api:
        first = run(api)
        assert first['status'] == 'ok' and first['error'] is None and first['inserted'] == 2 and len(fake.requests) == 3
        assert not fake.fetched('7710568760-protocol'), 'the other sets wait for the next run'
        with api.app.state.sessions() as db:
            position = db.get(SyncStateRecord, 'torgi').sync_cursor['notice']
        assert position['index'] == 1 and position['file'].endswith('data-20261205T0000-20261206T0000-structure-20240401.json')
        monkeypatch.setenv('TORGI_MAX_REQUESTS', '30')
        second = run(api)
        assert second['status'] == 'ok' and second['inserted'] == 1 and len(events(api)) == 3
        assert len(fake.fetched(f'notice_{N1}')) == 1, 'a document is read once'


def test_errors_and_check(database_url, pauses, clock, monkeypatch):
    fake = FakeTorgi()
    first_day(fake)
    fake.fail[f'{BASE}/7710568760-notice/meta.json'] = 503
    with api_client(make_api(database_url, fake)) as api:
        failed = run(api)
        assert failed['status'] == 'error' and failed['error'] == 'HTTP 503' and failed['retries'] == 2
        del fake.fail[f'{BASE}/7710568760-notice/meta.json']
        broken = next(url for url in fake.docs if f'notice_{N2}' in url)
        fake.fail[broken] = 404
        result = run(api)
        assert result['status'] == 'ok' and result['inserted'] == 2 and result['rejected'] == 2, 'a missing document is skipped'
        check = api.post('/api/sources/torgi/check').json()
        assert check['ok'] is True and check['connection'] == 'ready' and 'извещения, протоколы и договоры' in check['message']
        queued = api.post('/api/sources/torgi/collect').json()
        assert queued['queued'] is True
        monkeypatch.setenv('TORGI_REGION_CODE', 'Свердловская')
        assert run(api)['status'] == 'not_configured'


def test_api_lots_events_and_source(database_url, pauses, clock):
    fake = FakeTorgi()
    first_day(fake)
    fake.publish('protocol', '20261207', fake.entry('protocol', 'protocolResults', f'{N1}00101', protocol(N1, 1, LEGAL)))
    with api_client(make_api(database_url, fake)) as api:
        run(api)
        page = api.get('/api/land-lots?class=industrial').json()
        assert page['total'] == 1 and page['items'][0]['landUseTitle'] == 'Производство и склады'
        lot = page['items'][0]
        assert (lot['status'], lot['statusTitle'], lot['winnerInn'], lot['dealTitle']) == ('awarded', 'Определён победитель', PLANT_INN, 'Аренда')
        assert lot['areaM2'] == 42000 and lot['scored'] is True and lot['url'].endswith(N1)
        houses = api.get('/api/land-lots?scored=false').json()['items']
        assert [h['landUseClass'] for h in houses] == ['residential'] and houses[0]['scored'] is False
        assert api.get('/api/land-lots?q=66:41:0000000:202').json()['total'] == 1
        assert api.get('/api/land-lots?municipality=Екатеринбург&property=premises').json()['total'] == 1
        assert api.get('/api/land-lots?winner=true').json()['total'] == 1
        detail = api.get(f'/api/land-lots/{lot["id"]}').json()
        assert [e['stage'] for e in detail['events']] == ['published', 'result']
        assert detail['events'][1]['inn'] == PLANT_INN and detail['events'][1]['type'] == 'land_lot_awarded'
        event = api.get(f'/api/events/{detail["events"][1]["id"]}').json()
        assert event['lot']['id'] == lot['id'] and event['lot']['winnerName'] == 'ООО «Тестовый завод»'
        assert api.get('/api/events?type=land_lot_published').json()['total'] == 3
        reference = api.get('/api/land-lots/reference').json()
        assert {c['code'] for c in reference['classes']} >= {'industrial', 'commercial', 'residential', 'unknown'}
        source = next(s for s in api.get('/api/sources').json() if s['id'] == 'torgi')
        assert source['group'] == 'land' and source['connection'] == 'ready' and source['produces'] == 'events'
        assert source['land'] == {'lots': 3, 'open': 2, 'industrial': 1, 'commercial': 1, 'residential': 1, 'awarded': 1, 'withInn': 1,
                                  'contracts': 0, 'cancelled': 0}
        assert api.get('/api/land-lots/999999').status_code == 404
        assert api_client(api.app, auth=None).get('/api/land-lots').status_code == 401


@pytest.mark.parametrize('code, primary, zones, secondary, expected', [
    ('6.9', (), (), (), 'industrial'),
    ('Код 4.4', (), (), (), 'commercial'),
    ('13.2', (), (), (), 'residential'),
    ('3.1.1', (), (), (), 'infrastructure'),
    ('3.5.1', (), (), (), 'social'),
    (None, ('Для размещения складов и производственных зданий',), (), (), 'industrial'),
    (None, ('для ведения личного подсобного хозяйства',), (), (), 'residential'),
    (None, ('офисное назначение',), (), (), 'commercial'),
    (None, (), ('residential',), ('Склад',), 'residential'),
    (None, (), (), ('Земельный участок (не образован) по итогам торгов',), 'unknown'),
    (None, (), (), ('Магазин в жилом доме',), 'commercial'),
])
def test_land_use_classes(code, primary, zones, secondary, expected):
    assert land.classify(code, primary, zones, secondary) == expected


def test_classification_helpers():
    assert land.classify(None, (), (), (), citizens=True) == 'residential'
    assert land.municipality_from('обл. Свердловская, м.р-н Камышловский, с.п. Обуховское, д. Борисова, ул. Заречная, з/у 9а') == 'Камышлов'
    assert land.municipality_from('обл. Свердловская г. Екатеринбург, ул. Культуры, д. 2') == 'Екатеринбург'
    assert land.municipality_from('обл. Свердловская, м.р-н Нижнесергинский, г.п. Михайловское, с. Аракаево') == 'Михайловск'
    assert land.municipality_from('Свердловская область, Тестовский муниципальный район, с. Тестовое') == 'Тестовский муниципальный район'
    assert land.municipality_from('620000, Российская Федерация, Свердловская обл, г Нижний Тагил, ул Тестовая 1') == 'Нижний Тагил'
    assert land.municipality_from('Земельный участок без адреса') is None
    assert land.area_m2('4,2', '059') == 42000 and land.area_m2(0) is None and land.area_m2('12', '999') is None
    assert land.deal_type('ZK', 'Договор купли-продажи') == 'sale' and land.deal_type('67FAS') == 'lease' and land.deal_type('X') == 'other'
    assert land.cadastral_in('участок 74:01:0000000:1 и 66:41:0000000:7') == '66:41:0000000:7'
    assert land.property_from_text('Нежилое помещение площадью 48 кв.м') == 'premises' and land.property_from_text('Автомобиль') is None
    assert torgi.party(PERSON) == ('person', None, None) and torgi.party(TRADER) == ('entrepreneur', None, None)
    assert torgi.party(LEGAL) == ('legal', 'ООО «Тестовый завод»', PLANT_INN)
    assert torgi.party(dict(LEGAL, INN='0000000001')) == ('unknown', None, None), 'a broken INN names nobody'
    assert torgi.file_period(f'{BASE}/x/data-20261205T0000-20261206T0000-structure-20240401.json')[0].isoformat() == '2026-12-05T00:00:00+03:00'


def test_config_is_validated(tmp_path, monkeypatch):
    config = json.loads(land.CONFIG_PATH.read_text())
    broken = copy.deepcopy(config)
    for item in broken['classes']:
        item['scored'] = True
    path = tmp_path / 'land.json'
    path.write_text(json.dumps(broken, ensure_ascii=False))
    with pytest.raises(ValueError, match='жилой застройки'):
        land.load_config(path)
    broken = copy.deepcopy(config)
    broken['biddingDeals']['ZK'] = 'gift'
    path = tmp_path / 'land-deals.json'
    path.write_text(json.dumps(broken, ensure_ascii=False))
    with pytest.raises(ValueError, match='biddingDeals'):
        land.load_config(path)
