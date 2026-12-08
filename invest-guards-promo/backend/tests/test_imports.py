"""CSV imports from regional organisations: templates, validation, staging, confirmation, repeats and limits.
Synthetic organisations only: INNs and OGRNs with region code 00, which real companies never have."""
import csv
import io
import json
from datetime import date, timedelta

import pytest
from sqlalchemy import func, select

from app.database import ROOT, EventRecord, EventVersionRecord, ImportRowRecord
from app.imports import PERSONAL_RE, check_row, load_config, template_csv
from app.linking import link_pending_events
from conftest import api_client
from fakes import make_inn, set_card

INN = make_inn('000000201')
OTHER = make_inn('000000202')
DAY = date.today() - timedelta(days=20)
LATER = date.today() - timedelta(days=5)
HEADER = ['external_id', 'event_type', 'company_name', 'inn', 'ogrn', 'municipality', 'address', 'cadastral_number', 'event_date',
          'application_date', 'status', 'requested_value', 'value_unit', 'description', 'source_url', 'planned_date']


def make_ogrn(prefix):
    """Valid 13-digit OGRN for a 12-digit prefix."""
    return prefix + str(int(prefix) % 11 % 10)


def make_inn12(prefix):
    """Valid 12-digit INN for a 10-digit prefix."""
    digits = [int(c) for c in prefix]
    first = sum(w * d for w, d in zip([7, 2, 4, 10, 3, 5, 9, 4, 6, 8], digits)) % 11 % 10
    digits.append(first)
    second = sum(w * d for w, d in zip([3, 7, 2, 4, 10, 3, 5, 9, 4, 6, 8], digits)) % 11 % 10
    return prefix + str(first) + str(second)


OGRN = make_ogrn('102000000201')
SOLE = make_inn12('0000002030')


def ru(day):
    return day.strftime('%d.%m.%Y')


def row(**fields):
    base = {'external_id': 'Z-1', 'event_type': 'engineering_connection', 'company_name': 'ООО «Тестовый завод»', 'inn': INN,
            'ogrn': OGRN, 'municipality': 'Ревда', 'address': 'Свердловская область, г. Ревда, ул. Примерная, 1',
            'cadastral_number': '66:00:0000000:1', 'application_date': ru(DAY), 'status': 'На рассмотрении',
            'requested_value': '1 500', 'value_unit': 'кВт', 'description': 'Новый корпус', 'planned_date': '01.09.2030'}
    return {**base, **fields}


def csv_bytes(rows, header=HEADER, delimiter=';', encoding='utf-8-sig'):
    output = io.StringIO(newline='')
    writer = csv.writer(output, delimiter=delimiter, lineterminator='\r\n')
    writer.writerow(header)
    for item in rows:
        writer.writerow([item.get(name, '') for name in header])
    return output.getvalue().encode(encoding)


def upload(api, data, source='rosseti-ural', template=None, filename='rosseti.csv', content_type='text/csv'):
    params = {'sourceId': source, 'filename': filename, **({'template': template} if template else {})}
    return api.post('/api/imports', params=params, content=data, headers={'Content-Type': content_type})


def confirm(api, batch_id, allowed=True):
    return api.post(f'/api/imports/{batch_id}/confirm', json={'dataAllowed': allowed})


def events(api, source='rosseti-ural'):
    return api.get(f'/api/events?source={source}&limit=200').json()


def by_row(detail):
    return {r['row']: r for r in detail['rows']}


def test_config_is_consistent_and_examples_are_refused():
    config = load_config()
    types = {t['code']: t for t in json.loads((ROOT / 'seed/event_types.json').read_text())}
    assert {t.code for t in config.templates} == {'rosseti', 'gas', 'water', 'heat', 'municipal', 'gisogd', 'generic'}
    for code in ('engineering_refusal', 'engineering_suspended', 'engineering_delay', 'engineering_contract_terminated'):
        assert types[code]['polarity'] == 'negative' and types[code]['linkPolicy'] == 'company'
    for code in ('engineering_connection', 'engineering_capacity_increase', 'engineering_tu_issued', 'engineering_contract_signed',
                 'engineering_connected', 'land_application', 'urban_planning_document'):
        assert types[code]['polarity'] == 'positive'
    for template in config.templates:
        assert template.example
        for example in template.example:
            item, errors, _ = check_row(example, template, config, {code: types[code]['title'] for code in types}, date(2026, 12, 7))
            # Only the example guard stops it: a template uploaded as is never becomes events.
            assert item is None and errors == ['строка-пример из шаблона: удалите её перед загрузкой'], (template.code, errors)
    resource = config.find('gas')
    assert resource.resource == 'gas' and 'planned_date' in resource.columns() and 'planned_date' not in config.find('municipal').columns()


def test_row_rules_by_event_type():
    config = load_config()
    titles = {t['code']: t['title'] for t in json.loads((ROOT / 'seed/event_types.json').read_text())}
    rosseti, municipal, gas = config.find('rosseti'), config.find('municipal'), config.find('gas')

    def check(template, **fields):
        return check_row({k: v for k, v in fields.items() if v}, template, config, titles)

    item, errors, warnings = check(rosseti, **row(event_type='Отказ в присоединении', event_date=ru(LATER), description='Нет мощности'))
    assert errors == [] and item.event_type == 'engineering_refusal' and item.external_id == 'engineering_refusal:Z-1'
    assert item.title == 'Отказ в присоединении (электроснабжение). Причина отказа: Нет мощности'
    assert [m['name'] for m in item.metrics] == ['application_date', 'planned_date'] and item.event_date == LATER
    assert item.raw['resource'] == 'electricity' and item.raw['event_type'] == 'engineering_refusal'
    _, errors, _ = check(rosseti, **row(event_type='engineering_capacity_increase', requested_value='', value_unit=''))
    assert errors == ['нужно заполнить: Запрашиваемое значение']
    _, errors, _ = check(rosseti, **row(event_type='engineering_status_changed', status='', event_date=ru(LATER)))
    assert errors == ['нужно заполнить: Статус']
    _, errors, _ = check(rosseti, **row(inn='', ogrn='', company_name='ООО «Тестовый завод»'))
    assert errors == ['нужно заполнить: ИНН или ОГРН']
    _, errors, _ = check(rosseti, **row(external_id=''))
    assert errors and 'номера записи' in errors[0]
    _, errors, _ = check(rosseti, **row(ogrn=OGRN[:-1] + str((int(OGRN[-1]) + 1) % 10)))
    assert errors == ['не сходится контрольная сумма ОГРН']
    _, errors, _ = check(rosseti, **row(inn=SOLE))
    assert errors and 'разных видов лиц' in errors[0]
    _, errors, warnings = check(rosseti, **row(inn=SOLE, ogrn=''))
    assert errors == [] and any('ИП и у физлица' in w for w in warnings)
    _, errors, _ = check(rosseti, **row(event_date=ru(DAY - timedelta(days=1))))
    assert errors == ['дата заявки позже даты события']
    _, errors, _ = check(rosseti, **row(application_date=ru(date.today() + timedelta(days=3))))
    assert errors == ['Дата заявки: дата в будущем']
    _, errors, _ = check(rosseti, **row(application_date='31.02.2026'))
    assert errors == ['Дата заявки: дата не в формате ДД.ММ.ГГГГ или ГГГГ-ММ-ДД']
    _, errors, _ = check(rosseti, **row(requested_value='-5'))
    assert errors == ['запрашиваемое значение должно быть больше нуля']
    _, errors, _ = check(rosseti, **row(value_unit='Гкал/ч'))
    assert errors == ['единица «Гкал/ч» не подходит: допустимы кВт, МВт']
    _, errors, _ = check(rosseti, **row(value_unit=''))
    assert errors == ['не указана единица значения: кВт, МВт']
    item, errors, _ = check(gas, **row(value_unit='куб. м/час', requested_value='12,5'))
    assert errors == [] and item.value_unit == 'м³/ч' and str(item.value) == '12.5'
    item, _, warnings = check(rosseti, **row(municipality='', address='Свердловская область, г Полевской, ул. Примерная, 3'))
    assert item.municipality == 'Полевской' and 'муниципалитет определён по адресу: Полевской' in warnings
    item, _, warnings = check(rosseti, **row(municipality='пос. Тестовый', cadastral_number='77:01:0000000:1'))
    assert item.municipality == 'пос. Тестовый' and item.location_precision is None
    assert any('не найден в справочнике' in w for w in warnings) and 'кадастровый номер другого региона (не 66)' in warnings
    _, errors, _ = check(rosseti, **row(cadastral_number='66:00:0000000:1, 66:00:0000000:2'))
    assert errors == ['кадастровый номер не в формате 66:41:0000000:123 (один номер в строке)']
    _, errors, _ = check(rosseti, **row(event_type='land_application'))
    assert errors == ['тип события «land_application» не входит в шаблон «Электроснабжение»']
    item, errors, warnings = check(municipal, event_type='land_application', company_name='ООО «Тестовый завод»', application_date=ru(DAY),
                                   address='г. Ревда, промзона', requested_value='4,2', value_unit='Га')
    assert errors == [] and item.external_id is None and item.value_unit == 'га'
    assert 'нет ИНН: событие не привяжется к карточке автоматически, его разберёт аналитик' in warnings
    _, errors, _ = check(municipal, event_type='urban_planning_document', inn=INN, event_date=ru(DAY))
    assert errors == ['нужно заполнить: Кадастровый номер или Адрес объекта']
    _, errors, _ = check(rosseti, **row(description='x' * 2001))
    assert errors == ['Описание: длиннее 2000 символов']


def test_upload_preview_confirm_and_repeat(client):
    api, _ = client
    templates = api.get('/api/imports/templates').json()
    rosseti = next(t for t in templates['templates'] if t['code'] == 'rosseti')
    assert templates['maxBytes'] == 5 * 1024 * 1024 and templates['maxRows'] == 20000
    assert rosseti['sources'] == [{'id': 'rosseti-ural', 'name': 'Россети Урал'}] and rosseti['downloadUrl'] == '/api/imports/templates/rosseti.csv'
    refusal = next(t for t in rosseti['eventTypes'] if t['code'] == 'engineering_refusal')
    assert refusal['polarity'] == 'negative' and refusal['requires'] == [['inn', 'ogrn'], ['event_date']]
    assert [c['name'] for c in rosseti['columns']] == HEADER
    rows = [
        row(),                                                                                   # 2: new application
        row(event_type='engineering_refusal', event_date=ru(LATER), description='Нет свободной мощности, тел. +7 900 000-00-00',
            status='=HYPERLINK("http://evil.test")'),                                           # 3: refusal, phone scrubbed
        row(external_id='Z-2', inn='0000002011'),                                                # 4: bad INN
        row(external_id='Z-3', application_date='2026/10/01'),                                   # 5: bad date
        row(external_id='Z-4', requested_value='много'),                                         # 6: bad number
        row(),                                                                                   # 7: repeat of row 2
        row(external_id='Z-5', inn=OTHER, ogrn='', municipality='Посёлок Тестовый', company_name='+АО «Пример»',
            description='-минус', address='@адрес'),                                            # 8: unknown place: warning
        row(external_id='Z-1', requested_value='2000'),                                          # 9: same key, other data
    ]
    data = csv_bytes(rows)
    response = upload(api, data)
    assert response.status_code == 201, response.text
    batch = response.json()
    assert (batch['status'], batch['totalRows'], batch['validRows'], batch['errorRows'], batch['duplicateRows']) == ('validated', 8, 3, 4, 1)
    assert batch['warningRows'] >= 2 and batch['reused'] is False and batch['missingColumns'] == [] and batch['encoding'] == 'utf-8'
    assert batch['filename'] == 'rosseti.csv' and batch['sourceName'] == 'Россети Урал' and batch['templateTitle'] == 'Электроснабжение'
    rows_by = by_row(batch)
    assert rows_by[2]['status'] == 'valid' and rows_by[2]['action'] == 'insert'
    assert rows_by[3]['data']['description'] == 'Нет свободной мощности, тел. [телефон]'
    assert any('телефон или e-mail' in w for w in rows_by[3]['warnings'])
    assert rows_by[3]['data']['status'] == '=HYPERLINK("http://evil.test")'
    assert rows_by[4]['errors'] == ['не сходится контрольная сумма ИНН']
    assert rows_by[5]['errors'] == ['Дата заявки: дата не в формате ДД.ММ.ГГГГ или ГГГГ-ММ-ДД']
    assert rows_by[6]['errors'] == ['запрашиваемое значение не является числом']
    assert rows_by[7]['status'] == 'duplicate' and rows_by[7]['warnings'] == ['повторяет строку 2']
    assert rows_by[8]['status'] == 'valid' and rows_by[8]['data']['company_name'] == '+АО «Пример»'
    assert 'другие данные' in rows_by[9]['errors'][0]
    errors_only = api.get(f'/api/imports/{batch["id"]}?rows=errors').json()
    assert [r['row'] for r in errors_only['rows']] == [4, 5, 6, 9] and errors_only['rowsTotal'] == 4
    # Nothing reaches the events table before the analyst confirms.
    assert events(api)['total'] == 0
    assert api.get('/api/imports').json()[0]['id'] == batch['id']
    assert confirm(api, batch['id'], allowed=False).status_code == 422
    assert api.post(f'/api/imports/{batch["id"]}/confirm', json={}).status_code == 422
    done = confirm(api, batch['id'])
    assert done.status_code == 200, done.text
    result = done.json()
    assert (result['status'], result['inserted'], result['updated'], result['unchanged']) == ('confirmed', 3, 0, 0)
    stored = {e['externalId']: e for e in events(api)['items']}
    refusal_event = stored['engineering_refusal:Z-1']
    assert refusal_event['inn'] == INN and refusal_event['municipality'] == 'Ревда' and refusal_event['value'] == 1500
    assert refusal_event['valueUnit'] == 'кВт' and refusal_event['status'] == '=HYPERLINK("http://evil.test")'
    assert refusal_event['title'] == 'Отказ в присоединении (электроснабжение). Причина отказа: Нет свободной мощности, тел. [телефон]'
    assert refusal_event['processingStatus'] == 'new' and refusal_event['externalId'] == 'engineering_refusal:Z-1'
    detail = api.get(f'/api/events/{refusal_event["id"]}').json()
    assert detail['raw']['template'] == 'rosseti' and detail['raw']['planned_date'] == '01.09.2030' and '+7' not in json.dumps(detail['raw'])
    source = next(s for s in api.get('/api/sources').json() if s['id'] == 'rosseti-ural')
    assert source['events'] == 3 and source['connection'] == 'manual_only' and source['lastRunStats']['inserted'] == 3
    assert source['lastRun'] != 'Ещё не запускался'
    # Confirming again changes nothing; the same file shows the earlier batch.
    again = confirm(api, batch['id']).json()
    assert again['inserted'] == 3 and events(api)['total'] == 3
    repeat = upload(api, data)
    assert repeat.status_code == 200 and repeat.json()['id'] == batch['id'] and repeat.json()['reused'] is True
    # A new export of the register: one application changed its status, the rest are already loaded.
    changed = csv_bytes([row(status='ТУ готовятся'), rows[1], rows[6]])
    second = upload(api, changed).json()
    assert (second['validRows'], second['duplicateRows'], second['updateRows']) == (1, 2, 1)
    assert by_row(second)[2]['action'] == 'update' and any('уже загружено ранее' in w for w in by_row(second)[3]['warnings'])
    result = confirm(api, second['id']).json()
    assert (result['inserted'], result['updated'], result['unchanged']) == (0, 1, 0)
    with api.app.state.sessions() as db:
        assert db.scalar(select(func.count()).select_from(EventVersionRecord)) == 1
    assert events(api)['total'] == 3
    assert stored['engineering_connection:Z-1']['id'] in {e['id'] for e in events(api)['items'] if e['status'] == 'ТУ готовятся'}


def test_cancel_and_refused_actions(client):
    api, _ = client
    data = csv_bytes([row()])
    batch = upload(api, data).json()
    cancelled = api.post(f'/api/imports/{batch["id"]}/cancel')
    assert cancelled.status_code == 200 and cancelled.json()['status'] == 'cancelled' and cancelled.json()['rows'] == []
    with api.app.state.sessions() as db:
        assert db.scalar(select(func.count()).select_from(ImportRowRecord).where(ImportRowRecord.batch_id == batch['id'])) == 0
    assert api.post(f'/api/imports/{batch["id"]}/cancel').status_code == 200
    assert confirm(api, batch['id']).status_code == 409 and events(api)['total'] == 0
    fresh = upload(api, data)
    assert fresh.status_code == 201 and fresh.json()['id'] != batch['id']
    assert confirm(api, fresh.json()['id']).status_code == 200
    assert api.post(f'/api/imports/{fresh.json()["id"]}/cancel').status_code == 409
    nothing = upload(api, csv_bytes([row(), row(external_id='ПРИМЕР-1')]), filename='again.csv').json()
    assert (nothing['validRows'], nothing['duplicateRows'], nothing['errorRows']) == (0, 1, 1)
    assert 'нет строк для загрузки' in confirm(api, nothing['id']).json()['detail']
    assert api.get('/api/imports/00000000-0000-0000-0000-000000000000').status_code == 404
    assert api.get('/api/imports/not-a-uuid').status_code == 422
    assert upload(api, data, source='trudvsem').status_code == 409
    assert upload(api, data, source='nope').status_code == 404
    assert 'не подходит' in upload(api, data, template='gas').json()['detail']
    land = upload(api, csv_bytes([{'event_type': 'land_application', 'company_name': 'ООО «Тестовый завод»', 'inn': INN,
                                   'application_date': ru(DAY), 'municipality': 'Ревда'}], header=HEADER[:-1]),
                  source='municipalities', template='municipal')
    assert land.status_code == 201 and land.json()['validRows'] == 1


def test_file_checks_and_limits(client, monkeypatch):
    api, _ = client

    def refused(data, status=400, **kwargs):
        response = upload(api, data, **kwargs)
        assert response.status_code == status, response.text
        return response.json()['detail']

    assert 'персональные данные' in refused(csv_bytes([row()], header=HEADER + ['Телефон']))
    assert 'персональные данные' in refused(csv_bytes([row()], header=HEADER + ['ФИО заявителя']))
    assert 'Незнакомые колонки: «power_kw»' in refused(csv_bytes([row()], header=HEADER + ['power_kw']))
    assert 'встречается дважды' in refused(csv_bytes([row()], header=HEADER + ['ИНН']))
    assert 'planned_date' in refused(csv_bytes([row()]), source='municipalities', template='municipal')
    assert 'event_type' in refused('ИНН;Название\r\n1;2\r\n'.encode())
    assert 'Excel' in refused(b'PK\x03\x04' + b'0' * 100)
    assert 'нет ни одной строки' in refused(csv_bytes([]))
    assert refused(b'   ', status=400) == 'Файл пустой.'
    assert upload(api, csv_bytes([row()]), content_type='text/plain').status_code == 415
    assert upload(api, csv_bytes([row()]), content_type='multipart/form-data; boundary=x').status_code == 415
    monkeypatch.setenv('IMPORT_MAX_ROWS', '2')
    assert 'больше 2 строк' in refused(csv_bytes([row(external_id=f'Z-{n}') for n in range(3)]))
    monkeypatch.setenv('IMPORT_MAX_ROWS', '20000')
    monkeypatch.setenv('IMPORT_MAX_BYTES', '2048')
    assert 'больше 2 КБ' in refused(csv_bytes([row(external_id=f'Z-{n}') for n in range(20)]), status=413)
    # Refused files are listed with their reason, without rows.
    listed = api.get('/api/imports?limit=50').json()
    failed = [b for b in listed if b['status'] == 'failed']
    assert len(failed) == 9 and all(b['error'] and b['totalRows'] == 0 for b in failed)
    # A cell outside the template columns is a row error, not lost data.
    monkeypatch.setenv('IMPORT_MAX_BYTES', str(5 * 1024 * 1024))
    stray = upload(api, csv_bytes([row()], header=HEADER).replace(b'01.09.2030\r\n', b'01.09.2030;lost\r\n')).json()
    assert stray['errorRows'] == 1 and 'вне колонок' in stray['rows'][0]['errors'][0]
    assert events(api)['total'] == 0


def test_excel_variants_cp1251_and_russian_headers(client):
    api, _ = client
    header = ['Номер записи', 'Тип события', 'Компания', 'ИНН', 'ОГРН', 'Муниципалитет', 'Дата заявки', 'Запрашиваемое значение', 'Единица',
              'Плановая дата подключения']
    record = {'Номер записи': 'Z-7', 'Тип события': 'Заявка на техприсоединение', 'Компания': 'ООО «Тестовый завод»', 'ИНН': INN + '.0',
              'ОГРН': OGRN, 'Муниципалитет': 'г. Ревда', 'Дата заявки': ru(DAY) + ' 0:00', 'Запрашиваемое значение': '1 500,5',
              'Единица': 'квт', 'Плановая дата подключения': '2030-09-01'}
    response = upload(api, csv_bytes([record], header=header, delimiter=',', encoding='cp1251'))
    assert response.status_code == 201, response.text
    batch = response.json()
    assert (batch['encoding'], batch['delimiter'], batch['validRows']) == ('cp1251', 'comma', 1)
    assert set(batch['missingColumns']) == {'address', 'cadastral_number', 'event_date', 'status', 'description', 'source_url'}
    assert confirm(api, batch['id']).json()['inserted'] == 1
    event = events(api)['items'][0]
    assert (event['inn'], event['municipality'], event['value'], event['eventDate']) == (INN, 'Ревда', 1500.5, DAY.isoformat())
    assert {m['name']: m['value'] for m in event['metrics']} == {'application_date': DAY.isoformat(), 'planned_date': '2030-09-01'}
    exponent = upload(api, csv_bytes([{**record, 'ИНН': '6,66E+09', 'Номер записи': 'Z-8'}], header=header, delimiter=',',
                                     encoding='cp1251')).json()
    assert 'экспоненциальной' in exponent['rows'][0]['errors'][0]


def test_template_download_and_upload_as_is(client):
    api, _ = client
    response = api.get('/api/imports/templates/rosseti.csv')
    assert response.status_code == 200 and response.headers['content-type'].startswith('text/csv')
    assert 'attachment' in response.headers['content-disposition']
    text = response.content.decode('utf-8')
    assert text.startswith('﻿') and text.splitlines()[0] == '﻿' + ';'.join(HEADER)
    assert template_csv('rosseti') == text and 'ООО «Тестовый завод»' in text
    assert api.get('/api/imports/templates/nope.csv').status_code == 404
    assert api.get('/api/imports/templates/../x.csv').status_code in (404, 422)
    batch = upload(api, response.content).json()
    assert batch['validRows'] == 0 and batch['errorRows'] == 2
    assert all(r['errors'] == ['строка-пример из шаблона: удалите её перед загрузкой'] for r in batch['rows'])


def test_confirmed_events_are_linked_by_rules(client):
    api, _ = client
    sessions = api.app.state.sessions
    set_card(sessions, 'INV-0254', inn=INN, city='Ревда')
    rows = [row(), row(event_type='engineering_refusal', event_date=ru(LATER), description='Нет мощности'),
            row(external_id='Z-9', inn=OTHER, ogrn='', event_type='engineering_tu_issued', event_date=ru(LATER))]
    batch = upload(api, csv_bytes(rows)).json()
    confirm(api, batch['id'])
    counts = link_pending_events(sessions)
    assert counts['linked'] == 2 and counts['waiting'] == 1
    linked = {e['type'] for e in api.get('/api/candidates/INV-0254/events').json()}
    assert linked == {'engineering_connection', 'engineering_refusal'}
    card = api.get('/api/candidates/INV-0254').json()
    assert any('Отказ в присоединении (электроснабжение)' in (e['source'] + e['excerpt']) for e in card['evidence'])
    with sessions() as db:
        waiting = db.scalar(select(EventRecord).where(EventRecord.inn == OTHER))
        assert waiting.processing_status == 'waiting'


def test_import_api_requires_login(database_url):
    from app.llm import LlmSettings
    from app.main import create_app
    with api_client(create_app(database_url, worker=False, llm_settings=LlmSettings()), auth=None) as anonymous:
        for method, path in (('get', '/api/imports'), ('get', '/api/imports/templates'), ('get', '/api/imports/templates/rosseti.csv'),
                             ('post', '/api/imports?sourceId=rosseti-ural')):
            assert getattr(anonymous, method)(path).status_code == 401, path
    with api_client(create_app(database_url, worker=False, llm_settings=LlmSettings())) as api:
        response = api.post('/api/imports?sourceId=rosseti-ural', content=csv_bytes([row()]),
                            headers={'Content-Type': 'text/csv', 'Sec-Fetch-Site': 'cross-site'})
        assert response.status_code == 403


def test_personal_headers_pattern():
    for header in ('ФИО', 'Ф.И.О. заявителя', 'Телефон', 'тел.', 'E-mail', 'Электронная почта', 'Контактное лицо', 'Паспорт',
                   'Дата рождения', 'Имя'):
        assert PERSONAL_RE.search(header.lower()), header
    for header in ('Наименование', 'Почтовый адрес', 'Мощность, кВт', 'Тип'):
        assert not PERSONAL_RE.search(header.lower()), header
