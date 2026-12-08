"""Expertise register (ЕГРЗ): reading its open data export, the developer, event types, projects, repeats and changes.
Synthetic organisations only: INNs and OGRNs with region code 00, which real companies never have; no real names."""
import csv
import io
import re
from datetime import date, datetime, timedelta

import httpx
from sqlalchemy import select

from app import construction, imports
from app.construction import ENTREPRENEUR_MARK, PERSON_MARK, Org, parse_org
from app.database import ConstructionConclusionRecord, ConstructionEventRecord, ConstructionProjectRecord, EventRecord, ImportRowRecord
from app.imports import EXAMPLE_ERROR, load_config, template_csv
from app.database import SyncStateRecord
from app.linking import link_pending_events
from app.sources import base as source_base, egrz as egrz_source
from app.sources.runner import sync_source
from conftest import api_client
from fakes import make_inn, set_card
from test_imports import confirm, make_inn12, make_ogrn, make_ogrnip, titles, upload
from test_source_runner import make_api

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
OTHER_SOLE = ('ИП Примеров Пример Примерович (ОГРНИП: ' + make_ogrnip('30400000000305') + ', ИНН: ' + make_inn12('0000003050') + ')')
# The export ends with this one-cell line.
FOOTER = 'Дата и время генерации файла: 08.12.2026 19:04:59'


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
    """A file as the portal gives it: the header, the rows and the line with the time it was made."""
    output = io.StringIO(newline='')
    writer = csv.writer(output, delimiter=';', lineterminator='\r\n')
    writer.writerow(header)
    writer.writerows(rows)
    writer.writerow([FOOTER])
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


def projects_of_all(api):
    """Each object's conclusions in order, (number, is repeat), and its events, (stage, conclusion number)."""
    found = []
    for project in api.get('/api/construction-projects?limit=200').json()['items']:
        detail = api.get(f'/api/construction-projects/{project["id"]}').json()
        found.append(([(c['number'], c['isRepeat']) for c in detail['conclusions']],
                      sorted((e['stage'], e['conclusionNumber']) for e in detail['events'])))
    return found


def projects_of(api):
    """The same by object name."""
    names = [p['objectName'] for p in api.get('/api/construction-projects?limit=200').json()['items']]
    return dict(zip(names, projects_of_all(api)))


def kinds(api):
    return sorted(e['type'] for e in egrz_events(api))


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
    # The card of the conclusion on the portal opens by its number.
    assert item.url == 'https://egrz.ru/organisation/reestr/detail/66-2-1-3-000101-2026'
    assert construction.conclusion_url('66-2-1-3/000106') is None and construction.conclusion_url(None) is None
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
    assert parse_org(org('МКУ «Управление капитального строительства»', PUBLIC_INN)).kind == 'public'
    # A commercial legal form wins over the words of a public body in the name.
    for name in ('ООО «Управление капитального строительства»', 'АО «Управление строительства № 1»',
                 'Общество с ограниченной ответственностью «Дирекция заказчика»', 'ООО «Департамент строительства»',
                 'ООО «Специализированный застройщик «Управление жилищного строительства»»',
                 'Акционерное общество «Тестовый комитет учреждений»'):
        assert parse_org(org(name)) == Org('legal', name, INN, OGRN), name
    for value in (DESIGNER, f'Индивидуальный предприниматель Тестов Т. Т. (ИНН: {SOLE}, ОГРНИП: {SOLE_OGRNIP})',
                  f'Тестов Тест Тестович (ИНН: {SOLE})'):
        assert parse_org(value) == Org('entrepreneur'), value
    for value in ('Тестова Теста Тестовна', 'ТЕСТОВ ТЕСТ ТЕСТОВИЧ (СНИЛС: 000-000-000 00)', 'Тестов Тест',
                  # An address with a street named like an organisation is not a legal form.
                  'Тестов Тест Тестович (МЕСТО ЖИТЕЛЬСТВА: 000000, Свердловская область, г. Ревда, ул. Кооперативная, д. 1)',
                  'Тестов Тест Тестович, адрес: г. Ревда, ул. Комитетская, д. 1',
                  'Тестов Тест (адрес: г. Ревда, ул. Академическая, д. 1)',
                  # Only the name counts, not the address after it; a cell that starts with a full name is a person.
                  'Тестов Тест (адрес: Свердловская область, г. Ревда, СНТ «Тестовый сад», уч. 1)',
                  'Тестов Тест Тестович проживающий в СНТ «Тестовый сад»', 'Тестов Тест г. Ревда ул. Кооперативная д. 1'):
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
    # Names of entrepreneurs and persons in the object and in the technical error fix are replaced, also a bare surname.
    cases = (('Магазин ИП Тестова Т.Т.', 'Магазин [ИП]'), ('Склад ИП Тестовой', 'Склад [ИП]'),
             ('МАГАЗИН ИП ТЕСТОВА Т.Т.', 'МАГАЗИН [ИП]'), ('Магазин индивидуального предпринимателя Тестова', 'Магазин [ИП]'),
             ('Гараж, владелец Тестов Тест Тестович', 'Гараж, владелец [ФИО]'), ('ТЕСТОВ ТЕСТ ТЕСТОВИЧ, гараж', '[ФИО], гараж'),
             ('Производственный корпус № 2', 'Производственный корпус № 2'))
    for name, kept in cases:
        values, notes = values_of(portal_row(obj=name, technical_error='Исправлена ошибка в ФИО застройщика: Тестов Тест Тестович'))
        assert values['object'].split(', Почтовый адрес')[0] == kept and 'Тестович' not in str(values), name
        assert values['technical_error'] == 'Исправлена ошибка в ФИО застройщика: [ФИО]'
        assert any('ФИО, телефоны и e-mail заменены' in n for n in notes)
        again = dict(values)
        assert construction.scrub_values(again, imports.scrub_text) == notes and again == values
    item, errors, _ = check(portal_row(obj='Магазин ИП Тестова Т.Т.', developer=DESIGNER,
                                       technical_error='Исправлена ошибка в ФИО застройщика: Тестов Тест Тестович'))
    assert errors == [] and item.title.endswith(': Магазин [ИП]') and item.details['object_name'] == 'Магазин [ИП]'
    assert 'Тестова' not in str(item) and 'Тестович' not in str(item) and item.details['developer_kind'] == 'entrepreneur'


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
    assert detail['conclusions'][0]['url'] == 'https://egrz.ru/organisation/reestr/detail/66-2-1-3-000101-2026'
    assert {e['url'] for e in items if e['title'].endswith('Производственный корпус № 2')} == {detail['conclusions'][0]['url']}
    assert {e['stage'] for e in detail['events']} == {'result', 'registered'} and detail['registryUrl'].startswith('https://egrz.ru')
    event = next(e for e in items if e['type'] == 'project_expertise')
    assert api.get(f'/api/events/{event["id"]}').json()['project']['id'] == factory['id']
    source = next(s for s in api.get('/api/sources').json() if s['id'] == 'egrz')
    assert source['construction'] == {'projects': 2, 'conclusions': 2, 'positive': 2, 'negative': 0, 'repeats': 0, 'residential': 1,
                                      'withInn': 2}
    assert source['kind'] == 'egrz' and source['acceptsFiles'] is True and 'через импорт' in source['access']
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


def test_corrections_rebuild_object_events(client):
    api, _ = client
    # A technical error fixed in the object name: still one object with one «new object» event, none left without an object.
    load(api, [portal_row(number='66-2-1-3-000201-2026', obj='Производственный корпус № 2')])
    load(api, [portal_row(number='66-2-1-3-000201-2026', obj='Производственный корпус № 3',
                          technical_error='Исправлена техническая ошибка в наименовании объекта')])
    number = '66-2-1-3-000201-2026'
    assert projects_of(api) == {'Производственный корпус № 3': ([(number, False)],
                                                                [('changed', number), ('registered', number), ('result', number)])}
    assert kinds(api) == ['construction_project_changed', 'construction_project_registered', 'project_expertise']
    # Fixed once more: the earlier change event moves along with the conclusion.
    load(api, [portal_row(number=number, obj='Производственный корпус № 4', technical_error='Исправлена ошибка в наименовании')])
    assert projects_of(api) == {'Производственный корпус № 4': ([(number, False)], [('changed', number), ('changed', number),
                                                                                    ('registered', number), ('result', number)])}
    # The first conclusion of an object moves to another one: the old object starts from the next conclusion, its repeat
    # event goes.
    first, second = '66-2-1-3-000211-2026', '66-2-1-3-000212-2026'
    load(api, [portal_row(number=first, issued=FIRST, obj='Цех окраски'), portal_row(number=second, issued=SECOND, obj='Цех окраски')])
    assert projects_of(api)['Цех окраски'][0] == [(first, False), (second, True)]
    load(api, [portal_row(number=first, issued=FIRST, obj='Цех окраски и сушки', technical_error='Исправлена ошибка в наименовании')])
    found = projects_of(api)
    assert found['Цех окраски'] == ([(second, False)], [('registered', second), ('result', second)])
    assert found['Цех окраски и сушки'] == ([(first, False)], [('changed', first), ('registered', first), ('result', first)])
    assert not [e for e in egrz_events(api) if e['type'] == 'project_expertise_repeat']
    registered = {e['title']: e['eventDate'] for e in egrz_events(api) if e['type'] == 'construction_project_registered'}
    assert registered['Новый объект в реестре экспертизы: Цех окраски'] == SECOND.isoformat()
    # A fixed date puts the later conclusion first: the repeat moves to the other one.
    early, late = '66-2-1-3-000241-2026', '66-2-1-3-000242-2026'
    load(api, [portal_row(number=early, issued=FIRST, obj='Цех литья'), portal_row(number=late, issued=SECOND, obj='Цех литья')])
    load(api, [portal_row(number=late, issued=FIRST - timedelta(days=5), obj='Цех литья', technical_error='Исправлена дата')])
    conclusions, stages = projects_of(api)['Цех литья']
    assert conclusions == [(late, False), (early, True)]
    assert ('repeat', early) in stages and ('repeat', late) not in stages and ('registered', late) in stages
    repeats = [e['title'] for e in egrz_events(api) if e['type'] == 'project_expertise_repeat']
    assert len(repeats) == 1 and early in repeats[0]
    with api.app.state.sessions() as db:
        linked = set(db.scalars(select(ConstructionEventRecord.event_id)))
        assert {e.id for e in db.scalars(select(EventRecord).where(EventRecord.source_id == 'egrz'))} == linked
        assert all(p.conclusions for p in db.scalars(select(ConstructionProjectRecord)))


def test_objects_grouped_by_developer_place_and_references(client):
    api, _ = client
    revda = 'Свердловская область, г. Ревда (Код ОКТМО: 00000000000), ул. Первая, 1'
    polevskoy = 'Свердловская область, г. Полевской (Код ОКТМО: 00000000000), ул. Вторая, 2'
    load(api, [
        # A conclusion that names an earlier one in its fix joins its object, whatever its own name.
        portal_row(number='66-2-1-3-000301-2026', issued=FIRST, obj='Цех механической обработки'),
        portal_row(number='66-2-1-3-000302-2026', issued=SECOND, obj='Корпус 7',
                   technical_error='Внесены изменения в заключение 66-2-1-3-000301-2026'),
        # A correction of the documentation is the same object.
        portal_row(number='66-2-1-3-000303-2026', issued=FIRST, obj='Производственный корпус'),
        portal_row(number='66-2-1-3-000304-2026', issued=SECOND, obj='Корректировка проектной документации по объекту: '
                                                                       'Производственный корпус'),
        # One company, one name, two towns: two objects.
        portal_row(number='66-2-1-3-000305-2026', issued=FIRST, obj='Склад', address=revda),
        portal_row(number='66-2-1-3-000306-2026', issued=SECOND, obj='Склад', address=polevskoy),
        # Two entrepreneurs, shops at two addresses in one town: two objects; one of them twice at its address: a repeat.
        portal_row(number='66-2-1-3-000307-2026', issued=FIRST, obj='Магазин', developer=DESIGNER, address=revda),
        portal_row(number='66-2-1-3-000308-2026', issued=SECOND, obj='Магазин', developer=OTHER_SOLE,
                   address='Свердловская область, г. Ревда (Код ОКТМО: 00000000000), ул. Вторая, 99'),
        portal_row(number='66-2-1-3-000309-2026', issued=SECOND, obj='Магазин', developer=DESIGNER, address=revda),
        # Without an address an entrepreneur's conclusion is an object of its own.
        portal_row(number='66-2-1-3-000310-2026', issued=FIRST, obj='Кафе', developer=DESIGNER, address=''),
        portal_row(number='66-2-1-3-000311-2026', issued=SECOND, obj='Кафе', developer=DESIGNER, address=''),
    ])
    objects = sorted((tuple(n for n, _ in conclusions), tuple(r for _, r in conclusions))
                     for conclusions, _ in projects_of_all(api))
    assert objects == sorted([
        (('66-2-1-3-000301-2026', '66-2-1-3-000302-2026'), (False, True)),
        (('66-2-1-3-000303-2026', '66-2-1-3-000304-2026'), (False, True)),
        (('66-2-1-3-000305-2026',), (False,)), (('66-2-1-3-000306-2026',), (False,)),
        (('66-2-1-3-000307-2026', '66-2-1-3-000309-2026'), (False, True)), (('66-2-1-3-000308-2026',), (False,)),
        (('66-2-1-3-000310-2026',), (False,)), (('66-2-1-3-000311-2026',), (False,)),
    ])
    repeats = sorted(e['title'].split('заключение ')[1].split(')')[0] for e in egrz_events(api) if e['type'] == 'project_expertise_repeat')
    assert repeats == ['66-2-1-3-000302-2026', '66-2-1-3-000304-2026', '66-2-1-3-000309-2026']
    towns = {p['municipality'] for p in api.get('/api/construction-projects?q=Склад').json()['items']}
    assert towns == {'Ревда', 'Полевской'}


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
    # A file with no conclusions, only the line with the time the export was made.
    response = upload(api, export([]), source='egrz')
    assert response.status_code == 400 and 'нет ни одной строки' in response.json()['detail']
    templates = {t['code']: t for t in api.get('/api/imports/templates').json()['templates']}
    assert templates['egrz']['format'] == 'egrz' and templates['egrz']['sources'] == [{'id': 'egrz', 'name': 'ЕГРЗ — реестр заключений экспертизы'}]
    # The export is loaded as it is: no columns of the other templates are asked for.
    assert all(t['requires'] == [] and t['recommends'] == [] and t['units'] == [] for t in templates['egrz']['eventTypes'])
    assert templates['gisogd']['format'] == 'events'
    assert {'commissioning_permit', 'gpzu_issued', 'land_use_changed', 'planning_documentation'} <= {
        t['code'] for t in templates['gisogd']['eventTypes']}
    # The template downloaded as it is becomes no events.
    batch = upload(api, template_csv('egrz').encode('utf-8'), source='egrz').json()
    assert batch['validRows'] == 0 and batch['rows'][0]['errors'] == [EXAMPLE_ERROR]


# ---------------------------------------------------------------- collection from the register's open data

TODAY = date(2026, 12, 8)
API = 'https://open-api.egrz.ru/api/PublicRegistrationBook'
PERIOD_RE = re.compile(r"^date\(ExpertiseDate\) ge (\S+) and date\(ExpertiseDate\) le (\S+) and SubjectRfCode eq '66'$")


class FakeRegister:
    """open-api.egrz.ru: the export of the rows put in the register between two days (the date cell of a row) and the
    count of the search. It filters by the days only, so a row of another region shows that the import checks run."""

    def __init__(self, *rows):
        self.rows, self.periods, self.fail, self.body = list(rows), [], [], None

    def __call__(self, request):
        if self.fail:
            return httpx.Response(self.fail.pop(0), text='busy')
        query = request.url.params.get('$filter', '')
        if request.url.path.endswith('/PublicRegistrationBook'):
            return httpx.Response(200, json={'@odata.count': len(self.rows), 'value': []})
        assert request.url.path.endswith('/PublicRegistrationBook/openDataFile') and request.url.params.get('$orderby') == 'ExpertiseDate'
        first, last = (date.fromisoformat(value) for value in PERIOD_RE.match(query).groups())
        self.periods.append((first, last))
        if self.body is not None:
            return httpx.Response(200, content=self.body, headers={'Content-Type': 'text/html'})
        rows = [cells for cells in self.rows if first <= datetime.strptime(cells[27], '%d.%m.%Y').date() <= last]
        return httpx.Response(200, content=export(rows), headers={'Content-Type': 'text/csv'})


def collect(api):
    with api.app.state.sessions() as db:
        return sync_source(db, 'egrz', api.app.state.http)


def day(offset):
    return TODAY - timedelta(days=offset)


def test_collection_reads_new_records_daily_and_shares_dedup_with_import(database_url, monkeypatch):
    waits, today = [], [TODAY]
    monkeypatch.setattr(source_base, 'pause', waits.append)
    monkeypatch.setattr(egrz_source, 'clock', lambda: today[0])
    monkeypatch.setenv('EGRZ_START_DAYS', '40')
    factory = portal_row(issued=day(21))
    other_region = portal_row(number='74-2-1-3-000120-2026', issued=day(11), region='Челябинская область - 74', code='74',
                              address='Челябинская область, г. Копейск, ул. Заводская, 1')
    old = portal_row(number='66-2-1-3-000090-2026', issued=day(101))
    fake = FakeRegister(factory, other_region, old)
    with api_client(make_api(database_url, fake)) as api:
        source = next(s for s in api.get('/api/sources').json() if s['id'] == 'egrz')
        assert source['connection'] == 'ready' and source['acceptsFiles'] and source['schedule']
        first = collect(api)
        # The first run reads start_days back in parts of a month, with a pause between the files.
        assert fake.periods == [(day(39), day(9)), (day(8), TODAY)] and waits == [5]
        assert first['status'] == 'ok' and first['inserted'] == 1 and first['rejected'] == 1, 'the other region is dropped'
        assert kinds(api) == ['construction_project_registered', 'project_expertise']
        assert [p['objectName'] for p in api.get('/api/construction-projects').json()['items']] == ['Производственный корпус № 2']
        with api.app.state.sessions() as db:
            assert db.get(SyncStateRecord, 'egrz').sync_cursor == {'through': TODAY.isoformat()}
        # Next day: the window of the last 30 days is read again, a repeat conclusion on the same object comes in.
        today[0] = TODAY + timedelta(days=1)
        fake.periods.clear()
        repeat = portal_row(number='66-2-1-3-000130-2026', issued=TODAY, technical_error='')
        fake.rows.append(repeat)
        second = collect(api)
        assert fake.periods == [(day(30), TODAY), (TODAY + timedelta(days=1), TODAY + timedelta(days=1))]
        assert second['status'] == 'ok' and second['inserted'] == 1 and second['unchanged'] == 1
        assert kinds(api) == ['construction_project_registered', 'project_expertise', 'project_expertise', 'project_expertise_repeat']
        # The manual import of the same export finds the collected records.
        batch = upload(api, export([factory, repeat]), source='egrz', filename='egrz.csv').json()
        assert batch['duplicateRows'] == 2 and batch['validRows'] == 0
        assert collect(api)['inserted'] == 0 and len(egrz_events(api)) == 4


def test_collection_errors_check_and_switch(database_url, monkeypatch):
    monkeypatch.setattr(source_base, 'pause', lambda seconds: None)
    monkeypatch.setattr(egrz_source, 'clock', lambda: TODAY)
    monkeypatch.setenv('EGRZ_START_DAYS', '10')
    fake = FakeRegister(portal_row(issued=day(3)))
    with api_client(make_api(database_url, fake)) as api:
        fake.fail = [503, 503, 503]
        failed = collect(api)
        assert failed['status'] == 'error' and failed['error'] == 'HTTP 503' and failed['retries'] == 2
        check = api.post('/api/sources/egrz/check').json()
        assert check['ok'] is True and check['message'] == 'Реестр доступен: заключений по субъекту 66 — 1.'
        # A page instead of the export (the service changed) is an error of the run, nothing is loaded.
        fake.body = '<html><body>Технические работы</body></html>'.encode()
        broken = collect(api)
        assert broken['status'] == 'error' and 'не разобрана' in broken['error'] and egrz_events(api) == []
        fake.body = None
        assert collect(api)['inserted'] == 1
        # A day without records is an empty file, not an error.
        fake.rows.clear()
        assert collect(api)['status'] == 'ok'
        monkeypatch.setenv('EGRZ_AUTO_COLLECT', '0')
        requests = len(fake.periods)
        assert collect(api)['status'] == 'skipped' and len(fake.periods) == requests
        source = next(s for s in api.get('/api/sources').json() if s['id'] == 'egrz')
        assert source['connection'] == 'manual_only' and source['acceptsFiles'] is True
        batch = upload(api, export([portal_row(number='66-2-1-3-000140-2026', issued=day(2))]), source='egrz', filename='egrz.csv').json()
        assert batch['validRows'] == 1
