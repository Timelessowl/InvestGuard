"""CSV imports from regional organisations: templates, validation, staging, confirmation, repeats and limits.
Synthetic organisations only: INNs and OGRNs with region code 00, which real companies never have."""
import csv
import io
import json
from datetime import date, timedelta

import pytest
from sqlalchemy import func, select, text

from app import imports
from app.database import ROOT, EventRecord, EventVersionRecord, ImportBatchRecord, ImportRowRecord, SourceRunRecord
from app.events import sanitize
from app.imports import EXAMPLE_ERROR, PERSON_INN, PERSON_NAME, PERSONAL_RE, Config, check_row, load_config, template_csv
from app.linking import link_pending_events
from app.sources import runner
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


def make_ogrnip(prefix):
    """Valid 15-digit OGRNIP for a 14-digit prefix."""
    return prefix + str(int(prefix) % 13 % 10)


def make_inn12(prefix):
    """Valid 12-digit INN for a 10-digit prefix."""
    digits = [int(c) for c in prefix]
    first = sum(w * d for w, d in zip([7, 2, 4, 10, 3, 5, 9, 4, 6, 8], digits)) % 11 % 10
    digits.append(first)
    second = sum(w * d for w, d in zip([3, 7, 2, 4, 10, 3, 5, 9, 4, 6, 8], digits)) % 11 % 10
    return prefix + str(first) + str(second)


OGRN = make_ogrn('102000000201')
SOLE = make_inn12('0000002030')
SOLE_OGRN = make_ogrnip('30400000000203')


def ru(day):
    return day.strftime('%d.%m.%Y')


def row(**fields):
    base = {'external_id': 'Z-1', 'event_type': 'engineering_connection', 'company_name': 'ООО «Тестовый завод»', 'inn': INN,
            'ogrn': OGRN, 'municipality': 'Ревда', 'address': 'Свердловская область, г. Ревда, ул. Примерная, 1',
            'cadastral_number': '66:00:0000000:7', 'application_date': ru(DAY), 'status': 'На рассмотрении',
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


def titles():
    return {t['code']: t['title'] for t in json.loads((ROOT / 'seed/event_types.json').read_text())}


def checker(code):
    config = load_config()
    template = config.find(code)

    def check(**fields):
        return check_row({k: v for k, v in fields.items() if v}, template, config, titles())
    return check


def test_config_is_consistent_and_examples_are_refused():
    config = load_config()
    types = {t['code']: t for t in json.loads((ROOT / 'seed/event_types.json').read_text())}
    assert {t.code for t in config.templates} == {'rosseti', 'gas', 'water', 'heat', 'municipal', 'gisogd', 'egrz', 'generic'}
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
            assert item is None and errors == [EXAMPLE_ERROR], (template.code, errors)
            # Without its number too: the synthetic INN, OGRN or cadastral number gives it away.
            _, errors, _ = check_row({**example, 'external_id': 'R-1'}, template, config, titles(), date(2026, 12, 7))
            assert errors == [EXAMPLE_ERROR], (template.code, errors)
    resource = config.find('gas')
    assert resource.resource == 'gas' and 'planned_date' in resource.columns() and 'planned_date' not in config.find('municipal').columns()
    # The universal template is the fallback for every type of the others (the register export has its own format).
    others = {code for t in config.templates if t.code not in ('generic', 'egrz') for code in t.eventTypes}
    assert others <= set(config.find('generic').eventTypes), sorted(others - set(config.find('generic').eventTypes))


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
    _, errors, _ = check(rosseti, **row(inn=SOLE, ogrn=''))
    assert errors == [PERSON_INN]
    item, errors, _ = check(rosseti, **row(inn=SOLE, ogrn=SOLE_OGRN, company_name='ИП Тестов Т. Т.'))
    assert errors == [] and item.inn == SOLE and item.ogrn == SOLE_OGRN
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
    item, _, warnings = check(rosseti, **row(municipality='пос. Тестовый'))
    assert item.municipality == 'пос. Тестовый' and item.location_precision is None
    assert any('не найден в справочнике' in w for w in warnings)
    _, errors, _ = check(rosseti, **row(cadastral_number='77:01:0000000:1'))
    assert errors == ['кадастровый номер другого региона (77, а не 66): загружаются только объекты Свердловской области']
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
    assert any('телефон, e-mail или ФИО' in w for w in rows_by[3]['warnings'])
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
    assert detail['raw']['template'] == 'rosseti' and detail['raw']['planned_date'] == '2030-09-01' and '+7' not in json.dumps(detail['raw'])
    assert detail['raw']['requested_value'] == '1500' and detail['raw']['inn'] == INN and detail['raw']['resource'] == 'electricity'
    source = next(s for s in api.get('/api/sources').json() if s['id'] == 'rosseti-ural')
    assert source['events'] == 3 and source['connection'] == 'manual_only' and source['lastRunStats']['inserted'] == 3
    assert source['lastRun'] != 'Ещё не запускался'
    # Confirming again changes nothing; the same file once more is a new batch where the loaded rows are duplicates.
    again = confirm(api, batch['id']).json()
    assert again['inserted'] == 3 and events(api)['total'] == 3
    repeat = upload(api, data)
    assert repeat.status_code == 201 and repeat.json()['id'] != batch['id'] and repeat.json()['reused'] is False
    assert (repeat.json()['validRows'], repeat.json()['duplicateRows'], repeat.json()['errorRows']) == (0, 4, 4)
    assert confirm(api, repeat.json()['id']).status_code == 409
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


def test_values_links_and_units_by_type():
    rosseti, generic = checker('rosseti'), checker('generic')
    _, errors, _ = rosseti(**row(requested_value='1e-20000'))
    assert errors == ['запрашиваемое значение в экспоненциальной записи: сохраните колонку в Excel как число']
    for value in ('Infinity', 'NaN', '1,5,5'):
        assert rosseti(**row(requested_value=value))[1] == ['запрашиваемое значение не является числом'], value
    assert rosseti(**row(requested_value='0,0000001'))[1] == ['запрашиваемое значение должно быть больше нуля']
    assert str(rosseti(**row(requested_value='1,666666666666667'))[0].value) == '1.666667'
    # The scheme of a link is kept in lower case: otherwise the stored event silently loses the link.
    item, errors, _ = rosseti(**row(source_url='HTTPS://x.test/a'))
    assert errors == [] and item.url == 'https://x.test/a' and sanitize(item).url == 'https://x.test/a'
    # Units follow the event type in the universal template, and the resource of a connection event is named or clear.
    base = {'external_id': 'G-1', 'company_name': 'ООО «Тестовый завод»', 'inn': INN, 'municipality': 'Ревда', 'event_date': ru(LATER)}
    _, errors, _ = generic(**base, event_type='land_application', requested_value='1500', value_unit='кВт')
    assert errors == ['единица «кВт» не подходит: допустимы га, м²']
    _, errors, _ = generic(**base, event_type='engineering_refusal', requested_value='4', value_unit='га', resource='газ')
    assert errors == ['единица «га» не подходит: допустимы м³/ч, м³/сут']
    _, errors, _ = generic(**base, event_type='engineering_refusal', requested_value='4', value_unit='га')
    assert errors[0] == 'единица «га» не подходит: допустимы кВт, МВт, м³/ч, м³/сут, Гкал/ч'
    _, errors, _ = generic(**base, event_type='engineering_refusal', description='Нет мощности')
    assert errors == ['не указан ресурс (колонка «Ресурс»): электроснабжение, газоснабжение, водоснабжение и водоотведение, теплоснабжение']
    _, errors, _ = generic(**base, event_type='engineering_refusal', requested_value='2', value_unit='МВт')
    assert 'по единице МВт его не определить' in errors[0]
    _, errors, _ = generic(**base, event_type='engineering_refusal', resource='нефть')
    assert errors[0].startswith('ресурс «нефть» не распознан')
    item, errors, _ = generic(**base, event_type='engineering_refusal', resource='Газ', description='Нет мощности ГРС')
    assert errors == [] and item.title == 'Отказ в присоединении (газоснабжение). Причина отказа: Нет мощности ГРС'
    assert item.raw['resource'] == 'gas'
    item, errors, _ = generic(**base, event_type='engineering_tu_issued', requested_value='150', value_unit='квт')
    assert errors == [] and item.raw['resource'] == 'electricity' and '(электроснабжение)' in item.title
    item, errors, warnings = generic(**base, event_type='land_application', requested_value='2', value_unit='га', resource='газ')
    assert errors == [] and 'resource' not in item.raw and 'ресурс указывается только для событий присоединения: не учитывается' in warnings


def test_template_units_in_api(client):
    api, _ = client
    templates = {t['code']: t for t in api.get('/api/imports/templates').json()['templates']}
    generic = {t['code']: t['units'] for t in templates['generic']['eventTypes']}
    assert generic['land_application'] == ['га', 'м²'] and generic['engineering_refusal'] == ['кВт', 'МВт', 'м³/ч', 'м³/сут', 'Гкал/ч']
    assert {t['code']: t['units'] for t in templates['heat']['eventTypes']}['engineering_delay'] == ['Гкал/ч', 'МВт']
    assert 'resource' in [c['name'] for c in templates['generic']['columns']]


def test_same_record_in_other_formatting_is_a_duplicate(client):
    api, _ = client
    first = upload(api, csv_bytes([row()])).json()
    assert confirm(api, first['id']).json()['inserted'] == 1
    # Excel re-saved the register: ISO dates, no group separator, a number cell INN, «г.» before the town, lower-case unit.
    same = row(requested_value='1500,0', municipality='г. Ревда', inn=INN + '.0', application_date=DAY.isoformat(), value_unit='квт',
               planned_date='2030-09-01', cadastral_number='66:00:0000000: 7')
    second = upload(api, csv_bytes([same, row()]), filename='resaved.csv').json()
    assert (second['validRows'], second['duplicateRows'], second['updateRows']) == (0, 2, 0), second['rows']
    assert any('уже загружено ранее' in w for w in by_row(second)[2]['warnings'])
    assert by_row(second)[3]['warnings'] == ['повторяет строку 2']
    with api.app.state.sessions() as db:
        assert db.scalar(select(func.count()).select_from(EventVersionRecord)) == 0


def test_same_file_again_restores_it_and_a_waiting_batch_is_checked_anew(client):
    api, _ = client
    # A waiting batch shown again for the same file is checked against the events loaded since.
    waiting = upload(api, csv_bytes([row(external_id='Z-7')]), filename='x.csv').json()
    assert by_row(waiting)[2]['action'] == 'insert'
    other = upload(api, csv_bytes([row(external_id='Z-7'), row(external_id='Z-8')]), filename='y.csv').json()
    assert confirm(api, other['id']).json()['inserted'] == 2
    again = upload(api, csv_bytes([row(external_id='Z-7')]), filename='x.csv')
    assert again.status_code == 200 and again.json()['id'] == waiting['id'] and again.json()['reused'] is True
    assert (again.json()['validRows'], again.json()['duplicateRows']) == (0, 1)
    assert any('уже загружено ранее' in w for w in again.json()['rows'][0]['warnings'])
    # A → B → A: the first file loaded again brings its data back.
    a, b = csv_bytes([row(status='На рассмотрении')]), csv_bytes([row(status='Отказ заявителя')])
    assert confirm(api, upload(api, a).json()['id']).json()['inserted'] == 1
    assert confirm(api, upload(api, b).json()['id']).json()['updated'] == 1
    restored = upload(api, a)
    assert restored.status_code == 201 and restored.json()['reused'] is False and restored.json()['updateRows'] == 1
    assert confirm(api, restored.json()['id']).json()['updated'] == 1
    assert {e['externalId']: e['status'] for e in events(api)['items']}['engineering_connection:Z-1'] == 'На рассмотрении'


def changed_rules(monkeypatch, **requires):
    original = load_config()
    config = Config.model_validate(original.model_dump())
    for code, group in requires.items():
        config.rules[code].requires.append(group)
    monkeypatch.setattr(imports, 'load_config', lambda path=None: config)


def test_confirm_checks_rows_again_and_counts_them(client, monkeypatch):
    api, _ = client
    assert confirm(api, upload(api, csv_bytes([row()])).json()['id']).status_code == 200
    batch = upload(api, csv_bytes([row(status='ТУ готовятся', municipality='пос. Тестовый'),
                                   row(event_type='engineering_refusal', event_date=ru(LATER), description='')])).json()
    assert (batch['validRows'], batch['updateRows'], batch['warningRows']) == (2, 1, 2)
    # The rules changed after the upload: the update no longer passes and is not loaded, the counters follow.
    changed_rules(monkeypatch, engineering_connection=['source_url'])
    result = confirm(api, batch['id']).json()
    assert (result['status'], result['validRows'], result['updateRows'], result['errorRows']) == ('confirmed', 1, 0, 1)
    assert (result['warningRows'], result['inserted'], result['updated']) == (1, 1, 0)
    assert by_row(result)[2]['status'] == 'error' and 'Ссылка' in by_row(result)[2]['errors'][0]
    # When no row is left there is nothing to confirm: no source run, the batch keeps waiting with its counters right.
    pending = upload(api, csv_bytes([row(status='Отказ заявителя')]), filename='z.csv').json()
    with api.app.state.sessions() as db:
        runs = db.scalar(select(func.count()).select_from(SourceRunRecord))
    refused = confirm(api, pending['id'])
    assert refused.status_code == 409 and 'нет строк для загрузки' in refused.json()['detail']
    stored = api.get(f'/api/imports/{pending["id"]}').json()
    assert (stored['status'], stored['validRows'], stored['updateRows'], stored['errorRows']) == ('validated', 0, 0, 1)
    with api.app.state.sessions() as db:
        assert db.scalar(select(func.count()).select_from(SourceRunRecord)) == runs


def test_confirm_waits_for_a_busy_source_and_rolls_back_on_database_errors(client, monkeypatch):
    api, _ = client
    batch = upload(api, csv_bytes([row()])).json()
    with api.app.state.sessions() as db, db.get_bind().connect() as other:
        assert other.execute(text('SELECT pg_try_advisory_lock(:ns, hashtext(:id))'), {'ns': runner.LOCK_NS, 'id': 'rosseti-ural'}).scalar()
        busy = confirm(api, batch['id'])
        other.execute(text('SELECT pg_advisory_unlock(:ns, hashtext(:id))'), {'ns': runner.LOCK_NS, 'id': 'rosseti-ural'})
    assert busy.status_code == 409 and 'обновляется' in busy.json()['detail']
    assert api.get(f'/api/imports/{batch["id"]}?rows=none').json()['status'] == 'validated' and events(api)['total'] == 0

    def broken(db, source_id, items):
        db.execute(text('SELECT 1 / 0'))
    monkeypatch.setattr(imports, 'upsert_events', broken)
    assert confirm(api, batch['id']).status_code == 503
    after = api.get(f'/api/imports/{batch["id"]}').json()
    assert (after['status'], after['validRows'], after['rows'][0]['status']) == ('validated', 1, 'valid')
    with api.app.state.sessions() as db:
        assert db.scalar(select(func.count()).select_from(SourceRunRecord)) == 0
    monkeypatch.undo()
    assert confirm(api, batch['id']).json()['inserted'] == 1


def test_private_persons_are_neither_loaded_nor_kept(client):
    api, _ = client
    person = {'event_type': 'engineering_connection', 'company_name': 'Тестов Тест Тестович', 'address': 'Свердловская область, г. Ревда, '
              'ул. Примерная, д. 5, кв. 3', 'requested_value': '15', 'value_unit': 'кВт', 'description': 'ИЖС', 'application_date': ru(DAY)}
    rows = [row(external_id='TP-77', inn=SOLE, ogrn='', **{k: v for k, v in person.items() if k != 'application_date'}),
            row(external_id='TP-78', inn=SOLE, ogrn=SOLE_OGRN, company_name='ИП Тестов Т. Т.')]
    batch = upload(api, csv_bytes(rows)).json()
    assert (batch['validRows'], batch['errorRows']) == (1, 1)
    assert by_row(batch)[2] == {'row': 2, 'status': 'error', 'action': None, 'errors': [PERSON_INN], 'warnings': [], 'data': {}}
    land = upload(api, csv_bytes([{**person, 'event_type': 'land_application', 'value_unit': 'га', 'requested_value': '0,1'},
                                  {**person, 'event_type': 'land_application', 'company_name': 'ООО «Тестовый завод»', 'value_unit': 'га',
                                   'requested_value': '0,1', 'external_id': 'L-2', 'address': 'г. Ревда, промзона'}], header=HEADER[:-1]),
                  source='municipalities', template='municipal').json()
    assert (land['validRows'], land['errorRows']) == (1, 1) and by_row(land)[2]['errors'] == [PERSON_NAME] and by_row(land)[2]['data'] == {}
    with api.app.state.sessions() as db:
        stored = ' '.join(json.dumps(r.data, ensure_ascii=False) for r in db.scalars(select(ImportRowRecord)))
    assert 'Тестович' not in stored and 'кв. 3' not in stored


def test_cleared_example_numbers_do_not_make_events(client):
    api, _ = client
    text_csv = api.get('/api/imports/templates/municipal.csv').content.decode('utf-8-sig')
    records = list(csv.DictReader(io.StringIO(text_csv), delimiter=';'))
    assert len(records) == 2
    data = csv_bytes([{**r, 'external_id': ''} for r in records], header=list(records[0]))
    batch = upload(api, data, source='municipalities', template='municipal').json()
    assert (batch['validRows'], batch['errorRows']) == (0, 2)
    assert all(r['errors'] == [EXAMPLE_ERROR] for r in batch['rows'])
    assert confirm(api, batch['id']).status_code == 409 and events(api, 'municipalities')['total'] == 0


def test_other_regions_are_refused_and_unknown_towns_go_to_review(client):
    api, _ = client
    rosseti = checker('rosseti')
    for address in ('Челябинская область, г. Копейск, ул. Ленина, 1', '454000, Челябинская обл., г. Копейск', 'г. Москва, ул. Тверская, 1'):
        _, errors, _ = rosseti(**row(municipality='', address=address))
        assert len(errors) == 1 and errors[0].startswith('объект в другом регионе'), address
    assert rosseti(**row(municipality='Пермский край'))[1][0].startswith('объект в другом регионе (Пермский край)')
    sessions = api.app.state.sessions
    set_card(sessions, 'INV-0254', inn=INN, city='Ревда')
    rows = [row(municipality='', address='г. Копейск, ул. Ленина, 1'),
            row(external_id='Z-2', municipality='', address='Челябинская область, г. Копейск, ул. Ленина, 1',
                cadastral_number='74:30:0000000:1')]
    batch = upload(api, csv_bytes(rows)).json()
    assert (batch['validRows'], batch['errorRows']) == (1, 1)
    assert any('«Копейск» из адреса не найден' in w for w in by_row(batch)[2]['warnings'])
    assert any('другого региона' in e for e in by_row(batch)[3]['errors'])
    confirm(api, batch['id'])
    counts = link_pending_events(sessions)
    assert counts['linked'] == 0
    # Only a suggestion for the analyst: the INN matches, the place is not known.
    linked = api.get('/api/candidates/INV-0254/events').json()
    assert [e['candidates'] for e in linked] == [[{'id': 'INV-0254', 'confidence': 'manual_review'}]]
    with sessions() as db:
        event = db.scalar(select(EventRecord))
        assert (event.municipality, event.processing_status) == ('Копейск', 'review')


def test_contacts_in_free_text_and_links_are_not_kept(client):
    api, _ = client
    rows = [row(description='Звонить (343) 123-45-67, контакт Примеров С.С., тел 7 912 123 45 67 доб. 12, mail contact@mail.test',
                status='Ответственный: Образцов П. П.', source_url='https://x.test/z?email=contact%40mail.test&id=1')]
    batch = upload(api, csv_bytes(rows)).json()
    data = batch['rows'][0]['data']
    assert data['description'] == 'Звонить [телефон], контакт [ФИО], тел [телефон], mail [e-mail]'
    assert data['status'] == 'Ответственный: [ФИО]' and data['source_url'] == 'https://x.test/z'
    assert {'Описание: телефон, e-mail или ФИО заменены, они не сохраняются', 'Ссылка: e-mail или телефон из ссылки не сохраняются'} <= set(
        batch['rows'][0]['warnings'])
    confirm(api, batch['id'])
    event = events(api)['items'][0]
    detail = json.dumps(api.get(f'/api/events/{event["id"]}').json(), ensure_ascii=False)
    for secret in ('123-45-67', '912', 'Примеров', 'Образцов', 'contact%40', '@'):
        assert secret not in detail, secret
