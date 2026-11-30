"""Important organisations list: parsing, name keys, atomic import, file sync, API, statistics and confidentiality.
All organisations and INNs here are synthetic: INNs start with region code 00, which no real company has."""
import codecs
import csv
import io
import json
import logging
from datetime import date, timedelta

import pytest
from sqlalchemy import event, select, text

from app import watchlist
from app.agent import Agent
from app.database import CandidateRecord, WatchlistImportRecord, WatchlistOrgRecord, initialize, make_engine, session_factory
from app.main import create_app
from app.sources.base import EventItem
from app.sources.runner import push_events
from app.events import upsert_events
from app.vacancies import SIGNAL_SOURCE, store  # noqa: F401 - store registers the vacancy writer
from app.vacancies.model import Vacancy
from app.watchlist import WatchlistError, name_key, parse
from conftest import api_client
from fakes import add_source, make_inn, set_card

HEADER = ('№', 'Раздел', 'Наименование организации', 'ИНН')
MACHINES, ENERGY, OTHER = 'Тестовое машиностроение', 'Тестовая энергетика', 'Прочие тестовые'
PLANT, ENERGO, BRANCH, LATIN, FACTORY = ('АО «Тестовый станкозавод»', 'ООО «Пример-Энерго» (ПАО «Условный холдинг»)',
                                         'Филиал «Демонстрационная ТЭЦ» АО «Энергия-Тест»', 'OOO «Латинская форма»',
                                         'АО «Тестовый завод»')
NAMES = (PLANT, ENERGO, BRANCH, LATIN, FACTORY, 'Тестовый станкозавод', 'Пример-Энерго', 'Условный холдинг', 'Демонстрационная ТЭЦ')
SECTIONS = (MACHINES, ENERGY, OTHER)
TODAY = date.today()


def inn10(number):
    """Synthetic 10-digit INN with a valid checksum."""
    return make_inn(f'{number:09d}')


def inn12(number):
    digits = [int(c) for c in f'{number:010d}']
    first = sum(w * d for w, d in zip([7, 2, 4, 10, 3, 5, 9, 4, 6, 8], digits)) % 11 % 10
    second = sum(w * d for w, d in zip([3, 7, 2, 4, 10, 3, 5, 9, 4, 6, 8], digits + [first])) % 11 % 10
    return f'{number:010d}{first}{second}'


def broken(inn):
    return inn[:-1] + str((int(inn[-1]) + 1) % 10)


A, B, C, D, E, F = inn10(101), inn10(102), inn10(103), inn12(104), inn10(105), inn10(106)
ALL_INNS = (A, B, C, D, E, F)


def csv_bytes(rows, delimiter=';', encoding='utf-8-sig', header=HEADER, newline='\r\n'):
    output = io.StringIO()
    writer = csv.writer(output, delimiter=delimiter, lineterminator=newline)
    writer.writerow(header)
    writer.writerows(rows)
    return output.getvalue().encode(encoding)


MINISTRY_ROWS = [
    ('1', MACHINES, PLANT, A),                       # line 2
    ('2', MACHINES, ENERGO, B),                      # line 3
    ('2', MACHINES, ENERGO, C),                      # line 4: same number, second INN
    ('', '', '', ''),                                # line 5: empty, skipped
    ('3', ENERGY, BRANCH, D),                        # line 6: 12 digits
    ('4', ENERGY, LATIN, broken(E)),                 # line 7: checksum
    ('5', OTHER, 'ООО «Повтор»', A),                 # line 8: duplicate of line 2
    ('6', OTHER, 'ООО «Без ИНН»', ''),               # line 9
    ('7', OTHER, FACTORY, F + '.0'),                 # line 10: numeric cell saved by Excel
    ('8', OTHER, 'ЗАО «Экспонента»', '6,6E+09'),     # line 11
    ('9', OTHER, 'ООО «Заглушка»', '0' * 10),        # line 12: zeros pass the checksum
]


def assert_no_list_content(value):
    for secret in (*NAMES, *SECTIONS, *ALL_INNS):
        assert secret not in value, 'list content leaked'


def test_parse_ministry_format():
    parsed = parse(csv_bytes(MINISTRY_ROWS))
    assert (parsed.encoding, parsed.delimiter, parsed.total) == ('utf-8', 'semicolon', 10)
    orgs = {o.inn: o for o in parsed.orgs}
    assert list(orgs) == [A, B, C, D, F]
    assert (orgs[A].name, orgs[A].section, orgs[A].list_no, orgs[A].line) == (PLANT, MACHINES, '1', 2)
    assert orgs[B].name == orgs[C].name == ENERGO and orgs[B].list_no == orgs[C].list_no == '2'
    assert orgs[D].section == ENERGY and orgs[F].section == OTHER
    assert dict(parsed.rejected) == {7: 'не сходится контрольная сумма ИНН', 8: 'ИНН повторяет строку 2', 9: 'нет ИНН',
                                     11: 'ИНН в экспоненциальной записи: сохраните колонку ИНН в Excel как текст',
                                     12: 'ИНН из одних нулей'}
    for _, reason in parsed.rejected:
        assert_no_list_content(reason)


def test_merged_cells_captions_and_header_variants():
    rows = [('1', MACHINES, PLANT, A), ('', '', '', B), ('', OTHER, '', ''), ('2', '', FACTORY, C), ('3', '', '', D)]
    parsed = parse(csv_bytes(rows))
    orgs = {o.inn: o for o in parsed.orgs}
    assert (orgs[B].name, orgs[B].list_no, orgs[B].section) == (PLANT, '1', MACHINES), 'merged cells continue the row above'
    assert orgs[C].section == OTHER, 'a row with only a section sets it for the rows below'
    assert parsed.rejected == [(6, 'нет наименования организации')], 'another number does not inherit the name'
    caption = parse(csv_bytes([(MACHINES, '', ''), ('1', PLANT, A), (ENERGY, '', ''), ('2', BRANCH, D)],
                              header=('№ п/п', 'Организация', 'ИНН организации')))
    assert [(o.section, o.inn) for o in caption.orgs] == [(MACHINES, A), (ENERGY, D)], 'caption rows without a section column'
    titled = codecs.BOM_UTF8 + 'Перечень организаций\r\n'.encode() + csv_bytes([('1', '', PLANT, A)], encoding='utf-8')
    assert [o.inn for o in parse(titled).orgs] == [A], 'a title line above the header'


@pytest.mark.parametrize('delimiter, encoding, expected', [(',', 'cp1251', ('cp1251', 'comma')), ('\t', 'cp1251', ('cp1251', 'tab')),
                                                          ('\t', 'utf-16', ('utf-16', 'tab')), (';', 'utf-8', ('utf-8', 'semicolon'))])
def test_excel_resaved_files(delimiter, encoding, expected):
    rows = [('1', MACHINES, 'ООО "Тест, с запятой"', A), ('2', ENERGY, PLANT, D)]
    parsed = parse(csv_bytes(rows, delimiter=delimiter, encoding=encoding, newline='\n'))
    assert (parsed.encoding, parsed.delimiter) == expected
    assert [(o.inn, o.section) for o in parsed.orgs] == [(A, MACHINES), (D, ENERGY)]
    assert parsed.orgs[0].name == 'ООО "Тест, с запятой"' and parsed.orgs[1].name == PLANT
    short = parse(csv_bytes([(PLANT, A)], delimiter=delimiter, encoding=encoding, header=('Наименование', 'ИНН')))
    assert [(o.name, o.section, o.list_no) for o in short.orgs] == [(PLANT, None, None)]


def test_unrecognised_files_are_refused_without_content():
    cases = {
        csv_bytes([('1', PLANT, A)], header=('№', 'Наименование', 'Код')): 'колонкой «ИНН»',
        csv_bytes([('1', PLANT, A)], header=('№', 'Раздел', 'ИНН')): 'колонка с наименованием',
        b'PK\x03\x04' + PLANT.encode(): 'файл Excel',
        csv_bytes([('1', MACHINES, PLANT, broken(A)), ('2', MACHINES, ENERGO, '')]): 'строка 2: не сходится контрольная сумма ИНН; строка 3: нет ИНН',
        b'': 'колонкой «ИНН»',
    }
    for data, reason in cases.items():
        with pytest.raises(WatchlistError) as error:
            parse(data)
        assert reason in str(error.value)
        assert_no_list_content(str(error.value))


def test_name_key_normalisation():
    assert name_key('OOO «Тестовый завод»') == name_key('ООО "Тестовый завод"') == 'тестовый завод', 'Latin look-alike letters'
    assert name_key('Общество с ограниченной ответственностью «ТЕСТОВЫЙ   завод»') == 'тестовый завод'
    assert name_key('AO «Тестовый завод»') == name_key('ПАО «Тестовый завод»') == name_key('Тестовый завод')
    assert name_key(ENERGO) == 'пример энерго', 'parent company in brackets is dropped'
    assert name_key('ООО «Пример-Энерго» (ПАО «Условный холдинг»') == 'пример энерго', 'unclosed bracket'
    assert name_key(BRANCH) == 'демонстрационная тэц', 'a branch is keyed by its own name'
    assert name_key('Свердловский филиал ПАО «Энергия-Тест»') == name_key('АО «Энергия-Тест»') == 'энергия тест', 'or by its parent'
    assert name_key('АО «Учёба»') == name_key('ао учеба')
    assert name_key('АО «Тестовый завод-2»') != name_key(FACTORY), 'no fuzzy matching'
    assert name_key('АО «Тестовый станкозавод»') != name_key('АО «Тестовый станко завод»')
    assert name_key('') == name_key(None) == name_key('ООО') == ''


@pytest.fixture
def sessions(database_url):
    engine = make_engine(database_url)
    initialize(engine)
    yield session_factory(engine)
    engine.dispose()


def stored(sessions):
    with sessions() as db:
        return {o.inn: o.name for o in db.scalars(select(WatchlistOrgRecord))}


def imports(sessions):
    with sessions() as db:
        return [(r.source, r.rows_total, r.rows_accepted, r.rows_rejected, r.sha256)
                for r in db.scalars(select(WatchlistImportRecord).order_by(WatchlistImportRecord.id))]


def test_import_replaces_the_whole_list_atomically(sessions, monkeypatch):
    first = csv_bytes(MINISTRY_ROWS)
    with sessions() as db:
        report = watchlist.import_csv(db, first)
    assert (report['rowsTotal'], report['rowsAccepted'], report['rowsRejected'], report['previous']) == (10, 5, 5, 0)
    assert report['sections'] == 3 and report['rejected'][0] == {'line': 7, 'reason': 'не сходится контрольная сумма ИНН'}
    assert stored(sessions) == {A: PLANT, B: ENERGO, C: ENERGO, D: BRANCH, F: FACTORY}
    with sessions() as db:
        assert db.get(WatchlistOrgRecord, D).name_key == 'демонстрационная тэц'
    second = csv_bytes([('1', MACHINES, PLANT, A), ('2', OTHER, 'ООО «Новое»', E)])
    with sessions() as db:
        assert watchlist.import_csv(db, second)['previous'] == 5
    assert stored(sessions) == {A: PLANT, E: 'ООО «Новое»'}

    def fail(*args, **kwargs):
        raise RuntimeError('journal is down')
    monkeypatch.setattr(watchlist, 'journal', fail)
    with sessions() as db, pytest.raises(RuntimeError):
        watchlist.import_csv(db, first)
    monkeypatch.undo()
    with sessions() as db, pytest.raises(WatchlistError):
        watchlist.import_csv(db, b'not a list')
    assert stored(sessions) == {A: PLANT, E: 'ООО «Новое»'}, 'a failed import leaves the previous list'
    with sessions() as db:
        assert watchlist.clear(db) == {'removed': 2}
    assert stored(sessions) == {}
    journal = imports(sessions)
    assert [row[:4] for row in journal] == [('upload', 10, 5, 5), ('upload', 2, 2, 0), ('clear', 0, 0, 0)]
    assert journal[0][4] == watchlist.digest(first) and journal[2][4] is None
    assert_no_list_content(repr(journal))


def test_watchlist_path_is_reread_only_when_changed(sessions, tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    path = tmp_path / 'private' / 'watchlist.csv'
    monkeypatch.setenv('WATCHLIST_PATH', str(path))
    assert watchlist.sync_file(sessions) is None and watchlist.sync_file(sessions) is None
    assert caplog.text.count('file is missing') == 1, 'a missing file is reported once, not every tick'
    path.parent.mkdir()
    path.write_bytes(csv_bytes(MINISTRY_ROWS))
    assert watchlist.sync_file(sessions)['rowsAccepted'] == 5
    assert watchlist.sync_file(sessions) is None, 'same digest: not read again'
    assert len(imports(sessions)) == 1
    with sessions() as db:
        watchlist.import_csv(db, csv_bytes([('1', MACHINES, PLANT, A)]), 'upload')
    assert watchlist.sync_file(sessions) is None and set(stored(sessions)) == {A}, 'an upload stays until the file changes'
    path.write_bytes(csv_bytes([('1', MACHINES, PLANT, A), ('2', ENERGY, BRANCH, D)], encoding='cp1251', delimiter=','))
    assert watchlist.sync_file(sessions)['rowsAccepted'] == 2 and set(stored(sessions)) == {A, D}
    path.write_bytes(csv_bytes([('1', MACHINES, PLANT, broken(A))]))
    assert watchlist.sync_file(sessions) is None and watchlist.sync_file(sessions) is None
    assert set(stored(sessions)) == {A, D}, 'a broken file does not wipe the list'
    assert caplog.text.count('Watchlist file rejected') == 1
    assert [row[0] for row in imports(sessions)] == ['file', 'upload', 'file']
    inside = watchlist.ROOT / 'private' / 'watchlist.csv'
    assert watchlist.sync_file(sessions, str(inside)) is None and 'inside the repository' in caplog.text
    assert_no_list_content(caplog.text)
    assert str(tmp_path) not in caplog.text, 'the path is not logged either'


def test_api_startup_loads_the_file(database_url, tmp_path, monkeypatch):
    path = tmp_path / 'list.csv'
    path.write_bytes(csv_bytes(MINISTRY_ROWS))
    monkeypatch.setenv('WATCHLIST_PATH', str(path))
    with api_client(create_app(database_url, worker=False)) as api:
        overview = api.get('/api/watchlist').json()
        assert overview['summary']['total'] == 5 and overview['lastImport']['source'] == 'file'


def post_csv(api, data, content_type='text/csv; charset=utf-8'):
    return api.post('/api/watchlist/import', content=data, headers={'Content-Type': content_type})


def test_api_import_list_delete_and_auth(client):
    api, url = client
    assert api.get('/api/watchlist').json() == {'items': [], 'summary': {'total': 0, 'withVacancies': 0, 'withSignals': 0,
                                                                         'withEvents': 0, 'withCards': 0},
                                                'sections': [], 'eventDays': 90, 'lastImport': None}
    report = post_csv(api, csv_bytes(MINISTRY_ROWS)).json()
    assert (report['rowsAccepted'], report['rowsRejected'], report['encoding'], report['delimiter']) == (5, 5, 'utf-8', 'semicolon')
    assert [r['line'] for r in report['rejected']] == [7, 8, 9, 11, 12]
    overview = api.get('/api/watchlist').json()
    assert [i['inn'] for i in overview['items']] == [A, B, C, D, F], 'in list order'
    assert overview['items'][0] == {'inn': A, 'name': PLANT, 'section': MACHINES, 'listNo': '1', 'activeVacancies': 0, 'signals': [],
                                    'events90d': 0, 'recentEvents': [], 'cards': [], 'lastEventDate': None}
    assert overview['sections'] == [OTHER, ENERGY, MACHINES]
    assert overview['lastImport'] | {'importedAt': None} == {'importedAt': None, 'source': 'upload', 'rowsTotal': 10, 'rowsAccepted': 5,
                                                              'rowsRejected': 5}
    cp1251 = post_csv(api, csv_bytes(MINISTRY_ROWS[:3], encoding='cp1251'), 'text/csv').json()
    assert (cp1251['encoding'], cp1251['rowsAccepted'], cp1251['previous']) == ('cp1251', 3, 5)
    refused = post_csv(api, csv_bytes([('1', PLANT, A)], header=('№', 'Наименование', 'Код')))
    assert refused.status_code == 400 and 'ИНН' in refused.json()['detail']
    assert_no_list_content(refused.text)
    assert post_csv(api, b'   ').status_code == 400
    assert post_csv(api, b'{"inn": 1}', 'application/json').status_code == 415
    assert post_csv(api, b'--x\r\n', 'multipart/form-data; boundary=x').status_code == 415
    assert post_csv(api, b'x' * (watchlist.MAX_BYTES + 1)).status_code == 413
    assert api.get('/api/watchlist').json()['summary']['total'] == 3, 'refused uploads keep the list'
    assert api.delete('/api/watchlist').json() == {'removed': 3}
    cleared = api.get('/api/watchlist').json()
    assert cleared['items'] == [] and cleared['lastImport']['source'] == 'clear'
    with api_client(create_app(url, worker=False), auth=None) as anonymous:
        for method, path in [('get', '/api/watchlist'), ('post', '/api/watchlist/import'), ('delete', '/api/watchlist')]:
            assert getattr(anonymous, method)(path).status_code == 401


def vacancy(sessions, inn, number, closed=False):
    with sessions() as db:
        item = Vacancy(source_id='trudvsem', external_id=f'wl-{number}', title='Токарь', employer_name='Тестовый работодатель', inn=inn,
                       source_employer_id=f'emp-{inn}', municipality='Ревда', published_at=TODAY - timedelta(days=5),
                       url=f'https://trudvsem.test/{number}')
        upsert_events(db, 'trudvsem', [item.event({'id': f'wl-{number}'})])
        if closed:
            db.execute(text("UPDATE vacancy_details SET closed_at = now() WHERE event_id = "
                            "(SELECT id FROM source_events WHERE external_id = :id)"), {'id': f'wl-{number}'})
        db.commit()


def fill_data(api):
    """Synthetic vacancies, hiring signals, events and cards around the uploaded list."""
    sessions = api.app.state.sessions
    post_csv(api, csv_bytes(MINISTRY_ROWS))
    vacancy(sessions, A, 1)
    vacancy(sessions, A, 2)
    vacancy(sessions, A, 3, closed=True)
    vacancy(sessions, E, 4)
    signal = dict(event_type='vacancy_mass_hiring', title='Массовый найм: тестовый работодатель', inn=A, municipality='Ревда',
                  event_date=TODAY - timedelta(days=3), raw={'employerKey': f'inn:{A}'})
    add_source(sessions, 'test-import', kind='import')
    with sessions() as db:
        push_events(db, SIGNAL_SOURCE, [EventItem(**signal, external_id='s-1', status='active'),
                                        EventItem(**{**signal, 'event_type': 'vacancy_growth'}, external_id='s-2', status='ended')])
        push_events(db, 'test-import', [
            EventItem(event_type='construction_permit', title='Разрешение на тестовый цех', inn=B, external_id='e-1',
                      event_date=TODAY - timedelta(days=10), municipality='Ревда'),
            EventItem(event_type='land_lot_published', title='Старый тестовый лот', inn=B, external_id='e-2',
                      event_date=TODAY - timedelta(days=200)),
            EventItem(event_type='construction_permit', title='Не из перечня', inn=E, external_id='e-3', event_date=TODAY)])
    set_card(sessions, 'INV-0254', inn=A)
    by_name = api.post('/api/candidates', json={'company': 'ООО "Тестовый завод"', 'city': 'Ревда', 'sector': 'Машиностроение',
                                                'signal': 'Компания расширяет тестовое производство', 'source': 'Тестовый источник'}).json()
    other_inn = api.post('/api/candidates', json={'company': FACTORY, 'city': 'Ревда', 'sector': 'Машиностроение',
                                                  'signal': 'Однофамилец с другим ИНН в тестах', 'source': 'Тестовый источник'}).json()
    set_card(sessions, other_inn['id'], inn=E)
    return by_name['id'], other_inn['id']


def test_overview_statistics(client):
    api, _ = client
    by_name, other_inn = fill_data(api)
    overview = api.get('/api/watchlist').json()
    items = {i['inn']: i for i in overview['items']}
    assert items[A]['activeVacancies'] == 2, 'closed vacancies are not counted'
    assert [(s['type'], s['typeTitle']) for s in items[A]['signals']] == [('vacancy_mass_hiring', 'Массовый найм')], 'ended signals are not'
    assert items[A]['events90d'] == 0, 'vacancies and signals have their own columns'
    assert items[A]['lastEventDate'] == (TODAY - timedelta(days=3)).isoformat()
    assert items[B]['events90d'] == 1 and items[B]['recentEvents'][0]['title'] == 'Разрешение на тестовый цех'
    assert items[B]['recentEvents'][0]['sourceId'] == 'test-import' and items[B]['lastEventDate'] == (TODAY - timedelta(days=10)).isoformat()
    assert items[A]['cards'] == [{'id': 'INV-0254', 'company': 'Ревдинские приводы', 'status': 'approved', 'match': 'inn'}]
    assert items[F]['cards'] == [{'id': by_name, 'company': 'ООО "Тестовый завод"', 'status': 'new', 'match': 'name'}]
    assert all(card['id'] != other_inn for item in items.values() for card in item['cards']), 'another INN is another company'
    assert overview['summary'] == {'total': 5, 'withVacancies': 1, 'withSignals': 1, 'withEvents': 1, 'withCards': 2}


def test_overview_queries_do_not_grow_with_the_list(database_url):
    engine = make_engine(database_url)
    initialize(engine)
    sessions = session_factory(engine)
    statements = []
    event.listen(engine, 'before_cursor_execute', lambda *args: statements.append(args[2]))
    counts = []
    for size in (2, 40):
        with sessions() as db:
            watchlist.import_csv(db, csv_bytes([(str(n), MACHINES, f'АО «Тест {n}»', inn10(500 + n)) for n in range(size)]))
            for n in range(size):
                vacancy(sessions, inn10(500 + n), 1000 * size + n)
            statements.clear()
            assert len(watchlist.overview(db)['items']) == size
            counts.append(len(statements))
    engine.dispose()
    assert counts[0] == counts[1] <= 10, counts


def test_card_marks_and_event_filter(client):
    api, _ = client
    by_name, other_inn = fill_data(api)
    cards = {c['id']: c for c in api.get('/api/candidates').json()}
    assert cards['INV-0254']['watchlist'] == {'name': PLANT, 'section': MACHINES, 'match': 'inn'}
    assert cards[by_name]['watchlist'] == {'name': FACTORY, 'section': OTHER, 'match': 'name'}
    assert cards[other_inn]['watchlist'] is None and cards['INV-0261']['watchlist'] is None
    assert api.get('/api/candidates/INV-0254').json()['watchlist']['match'] == 'inn'
    assert api.get(f'/api/candidates/{by_name}').json()['watchlist']['section'] == OTHER
    state = {c['id']: c for c in api.get('/api/state').json()['candidates']}
    assert state['INV-0254']['watchlist']['name'] == PLANT and state['INV-0249']['watchlist'] is None
    assert api.patch('/api/candidates/INV-0254', json={'owner': 'И. Титов'}).status_code == 200
    with api.app.state.sessions() as db:
        assert not any('watchlist' in r.payload for r in db.scalars(select(CandidateRecord))), 'the mark is never stored in a card'
    listed = api.get('/api/events?watchlist=true&limit=200').json()
    assert listed['total'] == 7 and {e['inn'] for e in listed['items']} == {A, B} and all(e['watchlist'] for e in listed['items'])
    rest = api.get('/api/events?watchlist=false&limit=200').json()
    assert rest['total'] == 2 and {e['inn'] for e in rest['items']} == {E} and not any(e['watchlist'] for e in rest['items'])
    everything = api.get('/api/events?limit=200').json()
    assert everything['total'] == 9 and sum(e['watchlist'] for e in everything['items']) == 7
    detail = api.get(f'/api/events/{listed["items"][0]["id"]}').json()
    assert detail['watchlist'] is True
    api.delete('/api/watchlist')
    assert api.get('/api/candidates/INV-0254').json()['watchlist'] is None
    assert api.get('/api/events?watchlist=true').json()['total'] == 0


def test_list_stays_out_of_assistant_export_and_logs(database_url, caplog):
    from test_pipeline import make_api
    caplog.set_level(logging.DEBUG)
    app, llm = make_api(database_url)
    with api_client(app) as api:
        post_csv(api, csv_bytes(MINISTRY_ROWS))
        set_card(api.app.state.sessions, 'INV-0254', inn=A)
        assert api.get('/api/candidates/INV-0254').json()['watchlist']['name'] == PLANT
        reply = api.post('/api/chat', json={'messages': [{'role': 'user', 'content': 'Что есть по Ревде?'}]}).json()
        assert reply['trace'][0]['name'] == 'search_candidates'
        agent = Agent(api.app.state.sessions, api.app.state.llm, api.app.state.http, api.app.state.focus)
        card = agent.get_candidate('INV-0254')
        assert 'watchlist' not in card and 'watchlist' not in json.dumps(agent.search_candidates('Ревда'), ensure_ascii=False)
        exported = api.post('/api/exports').json()['csv']
    sent = json.dumps(llm.calls, ensure_ascii=False)
    for secret in (*NAMES, *SECTIONS, B, C, D, F, 'watchlist', 'Важн'):
        assert secret not in sent, 'the list never goes to the AI'
        assert secret not in exported, 'nor to the CSV export'
    assert_no_list_content(caplog.text)
