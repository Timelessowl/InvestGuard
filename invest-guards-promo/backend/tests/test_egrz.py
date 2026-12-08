"""Expertise register (ЕГРЗ): reading its open data export, the developer, event types, projects, repeats and changes.
Synthetic organisations only: INNs and OGRNs with region code 00, which real companies never have; no real names."""
import csv
import io
from datetime import date, timedelta

from sqlalchemy import select

from app import construction, imports
from app.construction import ENTREPRENEUR_MARK, PERSON_MARK, Org, parse_org
from app.database import ConstructionConclusionRecord, EventRecord, ImportRowRecord
from app.imports import EXAMPLE_ERROR, load_config, template_csv
from app.linking import link_pending_events
from fakes import make_inn, set_card
from test_imports import confirm, make_inn12, make_ogrn, make_ogrnip, titles, upload

INN = make_inn('000000301')
OGRN = make_ogrn('102000000301')
PUBLIC_INN = make_inn('000000302')
EXPERT_INN = make_inn('000000303')
SOLE = make_inn12('0000003040')
SOLE_OGRNIP = make_ogrnip('30400000000304')
FIRST = date.today() - timedelta(days=40)
SECOND = date.today() - timedelta(days=10)
# Headers of the portal's «Скачать в формате открытых данных», in its order, with the trailing empty column.
PORTAL = ['Идентификатор', 'Номер заключения экспертизы', 'Дата заключения экспертизы',
          'Результат проведенной экспертизы (положительное или отрицательное заключение экспертизы)',
          'Форма экспертизы (государственная, негосударственная)',
          'Сведения об объекте экспертиз (проектная документация и(или) результаты инженерных изысканий)', 'Субъект РФ',
          'Код субъекта РФ', 'Наименование и адрес (местоположение) объекта капитального строительства, применительно к которому '
          'подготовлена проектная документация', 'Функциональное назначение объекта',
          'Уникальный код ОКС, присвоенный ГИИС «Электронный бюджет»', 'Сведения об экспертной организации',
          'ИНН экспертной организации', 'КПП экспертной организации', 'ОГРН экспертной организации',
          'Место нахождения и адрес экспертной организации', 'Сведения о застройщике, обеспечившем подготовку проектной документации',
          'Лицо, обеспечившее подготовку проектной документации в случаях, предусмотренных частями 1.1–1.3 статьи 48 '
          'Градостроительного кодекса Российской Федерации',
          'Сведения о техническом заказчике, обеспечившем подготовку проектной документации',
          'Сведения об индивидуальных предпринимателях и (или) юридических лицах, подготовивших проектную документацию',
          'Сведения об использовании типовой проектной документации', 'Сведения об исправлении технической ошибки в заключении экспертизы',
          'Сведения о типовой проектной документации', 'Сведения о ТПД. Номер документа', 'Сведения о ТПД. Дата документа',
          'Признак типовой проектной документации', 'Решения о признании проектных решений типовыми', 'Дата включения сведений в реестр',
          'Вид работ', '']
DESIGNER = ('ИП Тестов Тест Тестович (ОГРНИП: ' + SOLE_OGRNIP + ', ОКТМО: 00000000000, МЕСТО НАХОЖДЕНИЯ и АДРЕС: 000000, '
            'Свердловская область, г. Ревда (Код ОКТМО: 00000000000), ул. Примерная, д. 1, кв. 1)')


def ru(day):
    return day.strftime('%d.%m.%Y')


def org(name, inn=INN, ogrn=OGRN):
    return (f'{name} (ОГРН: {ogrn}, ИНН: {inn}, КПП: 000001001, ОКТМО: 00000000000, Муниципальное образование: г. Ревда, '
            f'МЕСТО НАХОЖДЕНИЯ и АДРЕС: 000000, Свердловская область, г. Ревда (Код ОКТМО: 00000000000), ул. Примерная, стр. 1, офис 2)')


def portal_row(number='66-2-1-3-000101-2026', issued=FIRST, result='Положительное заключение', obj='Производственный корпус № 2',
               address='Свердловская область, г. Ревда (Код ОКТМО: 00000000000), ул. Заводская, 5', purpose='Здание производственное',
               developer=None, region='Свердловская область - 66', code='66', **extra):
    values = [f'id-{number}', number, ru(issued), result, 'Негосударственная', 'Проектная документация и результаты инженерных изысканий',
              region, code, f"{obj}, Почтовый адрес: '{address}'" if address else obj, purpose, 'Нет данных',
              org('ООО «Пример-Экспертиза»', EXPERT_INN, make_ogrn('102000000303')), EXPERT_INN, '000001001', make_ogrn('102000000303'),
              '000000, Свердловская область, г. Ревда, ул. Примерная, 3',
              org('ООО «Тестовый завод»') if developer is None else developer, 'Нет данных', '', DESIGNER, 'Нет данных',
              extra.get('technical_error', ''), 'Нет данных', '', '', 'Нет', 'Нет данных', ru(issued + timedelta(days=1)),
              extra.get('work_type', 'Строительство'), '']
    return values


def export(rows, header=PORTAL):
    output = io.StringIO(newline='')
    writer = csv.writer(output, delimiter=';', lineterminator='\r\n')
    writer.writerow(header)
    writer.writerows(rows)
    return output.getvalue().encode('utf-8-sig')


def values_of(cells):
    """Cells of a portal row as the import reads them: by the template's columns, scrubbed."""
    template = load_config().find('egrz')
    positions, _ = imports.read_header(PORTAL, template)
    values = {name: cells[position] for name, position in positions.items() if cells[position]}
    notes = construction.scrub_values(values, imports.scrub_text)
    return values, notes


def check(cells, today=None):
    values, notes = values_of(cells)
    item, errors, warnings = imports.check_row(values, load_config().find('egrz'), load_config(), titles(), today)
    return item, errors, notes + warnings


def load(api, rows, source='egrz'):
    batch = upload(api, export(rows), source=source, filename='egrz.csv').json()
    return batch, confirm(api, batch['id']).json()


def egrz_events(api):
    return api.get('/api/events?source=egrz&limit=200').json()['items']


def test_conclusion_row_is_read_into_one_event():
    item, errors, warnings = check(portal_row(technical_error='Исправлена ошибка, ранее заключение 66-2-1-3-000099-2026'))
    assert errors == [] and warnings == []
    assert item.event_type == 'project_expertise' and item.external_id == '66-2-1-3-000101-2026'
    assert item.title == 'Положительное заключение негосударственной экспертизы: Производственный корпус № 2'
    assert (item.company_name, item.inn, item.ogrn) == ('ООО «Тестовый завод»', INN, OGRN)
    assert item.municipality == 'Ревда' and item.location_precision == 'municipality' and item.event_date == FIRST
    assert item.address == 'Свердловская область, г. Ревда (Код ОКТМО: 00000000000), ул. Заводская, 5'
    details = item.details
    assert details['result'] == 'positive' and details['expertise_form'] == 'non_state'
    assert details['expertise_object'] == 'documentation_and_surveys' and details['object_class'] == 'industrial'
    assert details['registered_on'] == (FIRST + timedelta(days=1)).isoformat() and details['work_type'] == 'Строительство'
    assert details['expert_name'] == 'ООО «Пример-Экспертиза»' and details['expert_inn'] == EXPERT_INN
    assert details['budget_code'] is None and details['customer_name'] is None
    assert details['referenced_numbers'] == ['66-2-1-3-000099-2026']
    assert {m['name'] for m in item.metrics} == {'registered_on', 'expertise_object', 'object_class'}
    # The result, form and object come from the number when the columns are empty.
    cells = portal_row(number='66-1-2-1-000102-2026', result='')
    cells[4] = cells[5] = ''
    item, errors, _ = check(cells)
    assert errors == [] and item.event_type == 'project_expertise_negative'
    assert (item.details['expertise_form'], item.details['expertise_object']) == ('state', 'surveys')
    assert item.title.startswith('Отрицательное заключение государственной экспертизы')


def test_developer_kinds_keep_no_personal_data():
    legal = parse_org(org('ООО «Тестовый завод»'))
    assert legal == Org('legal', 'ООО «Тестовый завод»', INN, OGRN)
    assert legal.stored() == f'ООО «Тестовый завод» (ОГРН: {OGRN}, ИНН: {INN})' and parse_org(legal.stored()) == legal
    public = parse_org(org('Государственное казенное учреждение Свердловской области «Тестовая дирекция»', PUBLIC_INN))
    assert public.kind == 'public' and public.inn == PUBLIC_INN
    assert parse_org(f'Администрация Тестового городского округа (ИНН: {PUBLIC_INN})').kind == 'public'
    for value in (DESIGNER, f'Индивидуальный предприниматель Тестов Т. Т. (ИНН: {SOLE}, ОГРНИП: {SOLE_OGRNIP})',
                  f'Тестов Тест Тестович (ИНН: {SOLE})'):
        assert parse_org(value) == Org('entrepreneur'), value
    for value in ('Тестова Теста Тестовна', 'ТЕСТОВ ТЕСТ ТЕСТОВИЧ (СНИЛС: 000-000-000 00)', 'Тестов Тест'):
        assert parse_org(value) == Org('person'), value
    assert parse_org(ENTREPRENEUR_MARK).kind == 'entrepreneur' and parse_org(PERSON_MARK).kind == 'person'
    assert parse_org('Нет данных') is None and parse_org('') is None
    # A bad checksum is no identifier: the organisation stays, its INN does not.
    assert parse_org(org('ООО «Тестовый завод»', INN[:-1] + str((int(INN[-1]) + 1) % 10))).inn is None
    # Only the first of several organisations counts.
    assert parse_org(org('ООО «Тестовый завод»') + ', ' + org('АО «Пример-Металл»', PUBLIC_INN)).inn == INN


def test_rows_scrub_people_before_storage():
    # Scrubbed cells checked again (at confirmation) give the same event.
    values, _ = values_of(portal_row())
    again = dict(values)
    construction.scrub_values(again, imports.scrub_text)
    assert again == values
    template, config = load_config().find('egrz'), load_config()
    assert imports.check_row(values, template, config, titles())[0] == imports.check_row(again, template, config, titles())[0]
    values, notes = values_of(portal_row(developer=DESIGNER))
    assert values['developer'] == ENTREPRENEUR_MARK and 'Тестович' not in str(values) and SOLE_OGRNIP not in str(values)
    assert notes and 'designer' not in values
    item, errors, warnings = check(portal_row(developer=DESIGNER))
    assert errors == [] and item.event_type == 'project_expertise_context'
    assert (item.company_name, item.inn, item.ogrn) == (None, None, None) and item.details['developer_kind'] == 'entrepreneur'
    assert any('ИП или физлицо' in w for w in warnings)
    item, _, _ = check(portal_row(developer='Тестов Тест Тестович'))
    assert item.details['developer_kind'] == 'person' and item.details['developer_name'] is None
    # A phone in the object text is not stored.
    values, _ = values_of(portal_row(obj='Склад, контакт +7 900 000-00-00'))
    assert '900' not in values['object'] and '[телефон]' in values['object']


def test_event_type_follows_result_developer_and_object():
    cases = (
        ({}, 'project_expertise', None),
        ({'result': 'Отрицательное заключение', 'number': '66-2-2-3-000103-2026'}, 'project_expertise_negative', None),
        ({'obj': 'Многоквартирный жилой дом с подземной автостоянкой', 'purpose': '01.02.001.006 Многоквартирный жилой дом'},
         'project_expertise_context', 'жилая застройка'),
        ({'developer': org('Муниципальное казенное учреждение «Тестовая служба заказчика»', PUBLIC_INN)},
         'project_expertise_context', 'орган власти'),
        ({'developer': 'ООО «Тестовый завод»'}, 'project_expertise_context', 'нет ИНН'),
        ({'result': 'Отрицательное заключение', 'number': '66-2-2-3-000104-2026', 'purpose': 'Нет данных',
          'obj': 'Жилой комплекс со встроенными помещениями общественного назначения'}, 'project_expertise_context', 'жилая застройка'),
    )
    for fields, code, reason in cases:
        item, errors, warnings = check(portal_row(**fields))
        assert errors == [] and item.event_type == code, (fields, errors)
        assert reason in item.raw['context'] if reason else 'context' not in item.raw
    # The developer may be named only in the column of the person who ensured the documentation.
    cells = portal_row(developer='Нет данных')
    cells[17] = org('АО «Пример-Металл»', PUBLIC_INN, make_ogrn('102000000302'))
    item, _, _ = check(cells)
    assert item.inn == PUBLIC_INN and item.event_type == 'project_expertise'


def test_rows_outside_the_rules_are_refused():
    _, errors, _ = check(portal_row(number='77-2-1-3-000105-2026', region='г. Москва - 77', code='77'))
    assert errors == ['заключение другого региона (код 77): загружаются только объекты Свердловской области']
    _, errors, _ = check(portal_row(address='Челябинская область, г. Тестовск, ул. Примерная, 1'))
    assert errors == ['объект в другом регионе (Челябинская область): загружаются только объекты Свердловской области']
    _, errors, _ = check(portal_row(issued=date.today() + timedelta(days=3)))
    assert errors == ['Дата заключения экспертизы: дата раньше 2000 года или в будущем']
    cells = portal_row(result='', number='66-2-1-3/000106')
    _, errors, _ = check(cells)
    assert errors == ['не указан результат экспертизы (положительное или отрицательное заключение)']
    cells = portal_row()
    cells[1] = cells[2] = ''
    _, errors, _ = check(cells)
    assert errors == ['нет номера заключения экспертизы', 'нет даты заключения экспертизы']
    # A synthetic example row is refused by its number or by its synthetic INN.
    config, template = load_config(), load_config().find('egrz')
    example = template.example[0]
    assert imports.check_row(dict(example), template, config, titles())[1] == [EXAMPLE_ERROR]
    assert imports.check_row({**example, 'number': '66-2-1-3-000107-2026'}, template, config, titles())[1] == [EXAMPLE_ERROR]


def test_template_is_the_portal_header():
    text = template_csv('egrz').lstrip('﻿')
    header = next(csv.reader(io.StringIO(text), delimiter=';'))
    assert header == [c.title for c in construction.COLUMNS]
    template = load_config().find('egrz')
    positions, _ = imports.read_header(PORTAL, template)
    assert set(positions) == {c.name for c in construction.COLUMNS}
    # Columns the template does not read are skipped, also personal ones; without the key columns the file is refused.
    positions, _ = imports.read_header([*PORTAL, 'Телефон', 'Что-то ещё'], template)
    assert len(positions) == len(construction.COLUMNS)
    try:
        imports.read_header(['Номер заключения экспертизы', 'Дата заключения экспертизы'], template)
    except imports.ImportFileError as error:
        assert 'это не выгрузка ЕГРЗ' in str(error)
    else:
        raise AssertionError('file without developer and object columns accepted')


def test_import_creates_events_and_projects(client):
    api, _ = client
    sessions = api.app.state.sessions
    rows = [portal_row(), portal_row(number='66-2-1-2-000110-2026', obj='Многоквартирный жилой дом', purpose='Многоквартирный жилой дом',
                                     developer=org('ООО «Тестовый застройщик»', PUBLIC_INN))]
    batch, done = load(api, rows)
    assert batch['validRows'] == 2 and batch['errorRows'] == 0 and done['status'] == 'confirmed' and done['inserted'] == 2
    with sessions() as db:
        stored = str([r.data for r in db.scalars(select(ImportRowRecord))])
    # Unneeded columns are not read: the designer (an entrepreneur here) and the expert's address never reach the database.
    assert 'Тестович' not in stored and SOLE_OGRNIP not in stored and 'КПП' not in stored
    items = egrz_events(api)
    kinds = sorted(e['type'] for e in items)
    assert kinds == ['construction_project_registered', 'construction_project_registered', 'project_expertise',
                     'project_expertise_context']
    page = api.get('/api/construction-projects').json()
    assert page['total'] == 2
    factory = next(p for p in page['items'] if p['objectClass'] == 'industrial')
    assert factory['developerInn'] == INN and factory['conclusionCount'] == 1 and factory['latestResult'] == 'positive'
    assert factory['municipality'] == 'Ревда' and factory['scored'] is True
    housing = api.get('/api/construction-projects?scored=false').json()['items']
    assert [p['objectClass'] for p in housing] == ['residential']
    assert api.get(f'/api/construction-projects?inn={INN}').json()['total'] == 1
    assert api.get('/api/construction-projects?q=000110').json()['total'] == 1
    detail = api.get(f'/api/construction-projects/{factory["id"]}').json()
    assert [c['number'] for c in detail['conclusions']] == ['66-2-1-3-000101-2026']
    assert {e['stage'] for e in detail['events']} == {'result', 'registered'} and detail['registryUrl'].startswith('https://egrz.ru')
    event = next(e for e in items if e['type'] == 'project_expertise')
    assert api.get(f'/api/events/{event["id"]}').json()['project']['id'] == factory['id']
    source = next(s for s in api.get('/api/sources').json() if s['id'] == 'egrz')
    assert source['construction'] == {'projects': 2, 'conclusions': 2, 'positive': 2, 'negative': 0, 'repeats': 0, 'residential': 1,
                                      'withInn': 2}
    assert source['kind'] == 'import' and 'подтверждения доступа' in source['access']
    assert api.get('/api/construction-projects/999999').status_code == 404


def test_repeat_import_dedup_repeat_expertise_and_changes(client):
    api, _ = client
    load(api, [portal_row(result='Отрицательное заключение', number='66-2-2-3-000120-2026')])
    # The same file again: nothing new.
    batch = upload(api, export([portal_row(result='Отрицательное заключение', number='66-2-2-3-000120-2026')]), source='egrz').json()
    assert batch['duplicateRows'] == 1 and batch['validRows'] == 0
    # A later conclusion for the same object is a repeat expertise.
    load(api, [portal_row(number='66-2-1-3-000121-2026', issued=SECOND)])
    projects = api.get('/api/construction-projects').json()['items']
    assert len(projects) == 1 and projects[0]['conclusionCount'] == 2 and projects[0]['latestResult'] == 'positive'
    types = [e['type'] for e in egrz_events(api)]
    assert types.count('project_expertise_repeat') == 1 and types.count('construction_project_registered') == 1
    assert types.count('project_expertise_negative') == 1 and types.count('project_expertise') == 1
    detail = api.get(f'/api/construction-projects/{projects[0]["id"]}').json()
    assert [c['isRepeat'] for c in detail['conclusions']] == [False, True]
    assert api.get('/api/construction-projects?repeat=true').json()['total'] == 1
    # A corrected conclusion changes its event and adds a change event, once.
    fixed = portal_row(number='66-2-1-3-000121-2026', issued=SECOND, obj='Производственный корпус № 2',
                       technical_error='Исправлена техническая ошибка в наименовании', work_type='Реконструкция')
    batch, done = load(api, [fixed])
    assert batch['updateRows'] == 1 and done['updated'] == 1
    changed = [e for e in egrz_events(api) if e['type'] == 'construction_project_changed']
    assert len(changed) == 1 and 'вид работ' in changed[0]['title'] and 'исправление технической ошибки' in changed[0]['title']
    assert upload(api, export([fixed]), source='egrz').json()['duplicateRows'] == 1
    assert len([e for e in egrz_events(api) if e['type'] == 'construction_project_changed']) == 1


def test_conclusions_loaded_out_of_order(client):
    api, _ = client
    load(api, [portal_row(number='66-2-1-3-000131-2026', issued=SECOND)])
    registered = next(e for e in egrz_events(api) if e['type'] == 'construction_project_registered')
    assert registered['eventDate'] == SECOND.isoformat()
    load(api, [portal_row(number='66-2-2-3-000130-2026', issued=FIRST, result='Отрицательное заключение')])
    items = egrz_events(api)
    registered = [e for e in items if e['type'] == 'construction_project_registered']
    # The earlier conclusion becomes the first one: the object's registration moves back, the later one is a repeat.
    assert len(registered) == 1 and registered[0]['eventDate'] == FIRST.isoformat()
    repeats = [e for e in items if e['type'] == 'project_expertise_repeat']
    assert len(repeats) == 1 and '66-2-1-3-000131-2026' in repeats[0]['title']
    with api.app.state.sessions() as db:
        flags = dict(db.execute(select(ConstructionConclusionRecord.number, ConstructionConclusionRecord.is_repeat)).all())
    assert flags == {'66-2-2-3-000130-2026': False, '66-2-1-3-000131-2026': True}


def test_events_link_to_cards_by_inn_only(client):
    api, _ = client
    sessions = api.app.state.sessions
    set_card(sessions, 'INV-0254', inn=INN, city='Ревда')
    load(api, [portal_row(), portal_row(number='66-2-1-3-000141-2026', obj='Склад готовой продукции', developer='ООО «Тестовый завод»'),
               portal_row(number='66-2-1-3-000142-2026', obj='Цех', developer=org('ООО «Другой завод»', PUBLIC_INN))])
    counts = link_pending_events(sessions)
    linked = [e['type'] for e in api.get('/api/candidates/INV-0254/events').json()]
    # Only the conclusion of the developer with this INN: a namesake without an INN and the project events are not linked.
    assert linked == ['project_expertise']
    with sessions() as db:
        status = {(e.event_type, e.inn): e.processing_status for e in db.scalars(select(EventRecord).where(EventRecord.source_id == 'egrz'))}
    assert status[('project_expertise', PUBLIC_INN)] == 'waiting'
    assert status[('project_expertise_context', None)] == 'context'
    assert all(value == 'context' for (code, _), value in status.items() if code == 'construction_project_registered')
    assert counts['linked'] == 1


def test_file_errors(client):
    api, _ = client
    response = upload(api, export([portal_row()], header=['external_id', 'event_type', 'inn']), source='egrz')
    assert response.status_code == 400 and 'Номер заключения экспертизы' in response.json()['detail']
    templates = {t['code']: t for t in api.get('/api/imports/templates').json()['templates']}
    assert templates['egrz']['format'] == 'egrz' and templates['egrz']['sources'] == [{'id': 'egrz', 'name': 'ЕГРЗ — реестр заключений экспертизы'}]
    assert templates['gisogd']['format'] == 'events'
    assert {'commissioning_permit', 'gpzu_issued', 'land_use_changed', 'planning_documentation'} <= {
        t['code'] for t in templates['gisogd']['eventTypes']}
    # The template downloaded as it is becomes no events.
    batch = upload(api, template_csv('egrz').encode('utf-8'), source='egrz').json()
    assert batch['validRows'] == 0 and batch['rows'][0]['errors'] == [EXAMPLE_ERROR]
