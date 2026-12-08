"""Important organisations list: parsing, name keys, atomic import, file sync, API, statistics and confidentiality.
All organisations and INNs here are synthetic: INNs start with region code 00, which no real company has."""
import codecs
import csv
import fnmatch
import io
import json
import logging
import re
import shutil
import subprocess
from datetime import date, timedelta
from pathlib import Path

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
G, H = inn10(107), inn10(108)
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


def test_line_numbers_are_excel_rows_and_several_inns_are_named():
    rows = [('1', MACHINES, PLANT + '\r\n(ПАО «Условный холдинг»)', A), ('2', MACHINES, FACTORY, B), ('3', OTHER, 'ООО «Тест»', 'нет'),
            ('4', OTHER, 'ООО «Повтор»', B)]
    parsed = parse(csv_bytes(rows))
    assert [(o.inn, o.line) for o in parsed.orgs] == [(A, 2), (B, 3)], 'a line break inside a cell does not shift the numbers'
    assert parsed.rejected == [(4, 'ИНН должен состоять только из цифр'), (5, 'ИНН повторяет строку 3')]
    several = 'несколько ИНН в одной ячейке: разнесите их по отдельным строкам'
    parsed = parse(csv_bytes([('1', MACHINES, PLANT, f'{A}\n{B}'), ('2', MACHINES, FACTORY, f'{A} {C}'), ('3', OTHER, ENERGO, f'{B}, {C}'),
                              ('4', OTHER, 'ООО «Тест»', f'{D[:6]} {D[6:]}')]))
    assert parsed.rejected == [(2, several), (3, several), (4, several)], 'a space or a line break between two INNs'
    assert [(o.inn, o.line) for o in parsed.orgs] == [(D, 5)], 'a space inside one INN is fine'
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
        codecs.BOM_UTF16_LE + '№;Наименование;ИНН\r\n1;ООО «Тест\x00завод»;{}\r\n'.format(A).encode('utf-16-le'): 'не похож на текстовый CSV',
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
    assert name_key(BRANCH) == 'филиал демонстрационная тэц энергия тест', 'a branch is keyed by its own name and its parent'
    assert name_key('Свердловский филиал ПАО «Энергия-Тест»') == name_key('АО «Энергия-Тест»') == 'энергия тест', 'or by its parent'
    assert name_key('Тестовый завод (АО)') == 'тестовый завод', 'a legal form in brackets'
    assert name_key('ООО "Завод "Тест""') == name_key('АО «Завод „Тест“»') == 'завод тест', 'nested quotes'
    assert name_key('АО «Учёба»') == name_key('ао учеба')
    assert name_key('АО «Тестовый завод-2»') != name_key(FACTORY), 'no fuzzy matching'
    assert name_key('АО «Тестовый станкозавод»') != name_key('АО «Тестовый станко завод»')
    assert name_key('') == name_key(None) == name_key('ООО') == ''


def test_name_key_does_not_merge_different_organisations():
    branches = {name_key('Филиал «Центральный» АО «Тест-Энерго»'), name_key('Филиал «Центральный» ПАО «Тест-Связь»'),
                name_key('ООО «Центральный»'), name_key('Филиал «Тестовый завод» АО «Холдинг-Тест»'), name_key(FACTORY)}
    assert len(branches) == 5, 'a branch named like another company'
    assert len({name_key('МУП «Водоканал» (г. Тестовск)'), name_key('МУП «Водоканал» (г. Примерный)'), name_key('ООО «Водоканал»')}) == 3, \
        'brackets without a legal form are part of the name'
    assert len({name_key('ООО «ПК Тест»'), name_key('ООО «ИП Тест»'), name_key('ООО «НАО Тест»'), name_key('ООО «Тест»')}) == 4, \
        'a legal form inside quotes is part of the name'
    assert name_key('ООО ПК «Тест»') == name_key('Тест ООО') == name_key('ООО «Тест»') == 'тест', 'outside quotes or at the edges it is not'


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
    assert report['organisations'] == 4, 'B and C are two INNs of one organisation'
    assert report['sections'] == 3 and report['rejected'][0] == {'line': 7, 'reason': 'не сходится контрольная сумма ИНН'}
    assert stored(sessions) == {A: PLANT, B: ENERGO, C: ENERGO, D: BRANCH, F: FACTORY}
    with sessions() as db:
        assert db.get(WatchlistOrgRecord, D).name_key == 'филиал демонстрационная тэц энергия тест'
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
        assert overview['summary']['total'] == 4 and overview['summary']['inns'] == 5 and overview['lastImport']['source'] == 'file'


def post_csv(api, data, content_type='text/csv; charset=utf-8'):
    return api.post('/api/watchlist/import', content=data, headers={'Content-Type': content_type})


def test_api_import_list_delete_and_auth(client):
    api, url = client
    assert api.get('/api/watchlist').json() == {'items': [], 'summary': {'total': 0, 'inns': 0, 'withVacancies': 0, 'withSignals': 0,
                                                                         'withEvents': 0, 'withCards': 0},
                                                'sections': [], 'eventDays': 90, 'lastImport': None}
    report = post_csv(api, csv_bytes(MINISTRY_ROWS)).json()
    assert (report['rowsAccepted'], report['rowsRejected'], report['encoding'], report['delimiter']) == (5, 5, 'utf-8', 'semicolon')
    assert report['organisations'] == 4
    assert [r['line'] for r in report['rejected']] == [7, 8, 9, 11, 12]
    overview = api.get('/api/watchlist').json()
    assert [(i['inn'], i['orgId']) for i in overview['items']] == [(A, 1), (B, 2), (C, 2), (D, 3), (F, 4)], 'in list order'
    assert overview['summary']['total'] == 4 and overview['summary']['inns'] == 5, 'organisations, not INNs'
    assert overview['items'][0] == {'inn': A, 'orgId': 1, 'name': PLANT, 'section': MACHINES, 'listNo': '1', 'activeVacancies': 0, 'signals': [],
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
    form = csv_bytes([('1', MACHINES, PLANT, A)])
    assert post_csv(api, form, 'text/plain').status_code == 415, 'a form on another site sends text/plain without a preflight'
    assert api.post('/api/watchlist/import', content=form).status_code == 415, 'and may send no type at all'
    for method, path in [('post', '/api/watchlist/import'), ('delete', '/api/watchlist'), ('post', '/api/exports'),
                         ('patch', '/api/candidates/INV-0254')]:
        response = api.request(method.upper(), path, content=form, headers={'Content-Type': 'text/csv', 'Sec-Fetch-Site': 'cross-site'})
        assert response.status_code == 403, path
    same = api.post('/api/watchlist/import', content=form, headers={'Content-Type': 'text/csv', 'Sec-Fetch-Site': 'same-origin'})
    assert same.status_code == 200 and same.json()['previous'] == 3
    assert post_csv(api, csv_bytes(MINISTRY_ROWS[:3], encoding='cp1251'), 'text/csv').status_code == 200
    nul = codecs.BOM_UTF16_LE + '№;Наименование;ИНН\r\n1;ООО «Тест\x00завод»;{}\r\n'.format(A).encode('utf-16-le')
    assert post_csv(api, nul).status_code == 400, 'NUL in a UTF-16 file is a bad file, not a database failure'
    assert post_csv(api, b'--x\r\n', 'multipart/form-data; boundary=x').status_code == 415
    assert post_csv(api, b'x' * (watchlist.MAX_BYTES + 1)).status_code == 413
    assert api.get('/api/watchlist').json()['summary'] | {'withCards': 0} == {'total': 2, 'inns': 3, 'withVacancies': 0, 'withSignals': 0,
                                                                            'withEvents': 0, 'withCards': 0}, 'refused uploads keep the list'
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
    vacancy(sessions, A, 5)  # a duplicate of wl-1 below: not counted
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
            EventItem(event_type='construction_permit', title='Не из перечня', inn=E, external_id='e-3', event_date=TODAY),
            EventItem(event_type='construction_permit', title='Повтор разрешения на тестовый цех', inn=B, external_id='e-4',
                      event_date=TODAY - timedelta(days=12), municipality='Ревда')])
        ids = dict(db.execute(text("SELECT external_id, id FROM source_events WHERE external_id IN ('wl-1', 'wl-5', 'e-1', 'e-4')")).all())
        db.execute(text('UPDATE vacancy_details SET duplicate_of = :original WHERE event_id = :copy'), {'original': ids['wl-1'], 'copy': ids['wl-5']})
        db.execute(text('UPDATE source_events SET duplicate_of = :original WHERE id = :copy'), {'original': ids['e-1'], 'copy': ids['e-4']})
        db.commit()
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
    assert items[A]['activeVacancies'] == 2, 'closed and duplicate vacancies are not counted'
    assert [(s['type'], s['typeTitle']) for s in items[A]['signals']] == [('vacancy_mass_hiring', 'Массовый найм')], 'ended signals are not'
    assert items[A]['events90d'] == 0, 'vacancies and signals have their own columns'
    assert items[A]['lastEventDate'] == (TODAY - timedelta(days=3)).isoformat()
    assert items[B]['events90d'] == 1 and items[B]['recentEvents'][0]['title'] == 'Разрешение на тестовый цех', 'duplicates are not counted'
    assert [e['title'] for e in items[B]['recentEvents']] == ['Разрешение на тестовый цех']
    assert items[B]['recentEvents'][0]['sourceId'] == 'test-import' and items[B]['lastEventDate'] == (TODAY - timedelta(days=10)).isoformat()
    assert items[A]['cards'] == [{'id': 'INV-0254', 'company': 'Ревдинские приводы', 'status': 'approved', 'match': 'inn'}]
    assert items[F]['cards'] == [{'id': by_name, 'company': 'ООО "Тестовый завод"', 'status': 'new', 'match': 'name'}]
    assert all(card['id'] != other_inn for item in items.values() for card in item['cards']), 'another INN is another company'
    assert overview['summary'] == {'total': 4, 'inns': 5, 'withVacancies': 1, 'withSignals': 1, 'withEvents': 1, 'withCards': 2}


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
    assert listed['total'] == 9 and {e['inn'] for e in listed['items']} == {A, B} and all(e['watchlist'] for e in listed['items'])
    rest = api.get('/api/events?watchlist=false&limit=200').json()
    assert rest['total'] == 2 and {e['inn'] for e in rest['items']} == {E} and not any(e['watchlist'] for e in rest['items'])
    everything = api.get('/api/events?limit=200').json()
    assert everything['total'] == 11 and sum(e['watchlist'] for e in everything['items']) == 9
    detail = api.get(f'/api/events/{listed["items"][0]["id"]}').json()
    assert detail['watchlist'] is True
    api.delete('/api/watchlist')
    assert api.get('/api/candidates/INV-0254').json()['watchlist'] is None
    assert api.get('/api/events?watchlist=true').json()['total'] == 0


def test_list_stays_out_of_assistant_export_and_logs(sample_database_url, caplog):
    from test_pipeline import make_api
    caplog.set_level(logging.DEBUG)
    app, llm = make_api(sample_database_url)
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


def new_card(api, company):
    return api.post('/api/candidates', json={'company': company, 'city': 'Ревда', 'sector': 'Машиностроение',
                                             'signal': 'Компания расширяет тестовое производство', 'source': 'Тестовый источник'}).json()['id']


def test_a_name_matches_one_organisation_or_nothing(client):
    api, _ = client
    post_csv(api, csv_bytes([('1', ENERGY, 'Филиал «Центральный» АО «Тест-Энерго»', A), ('2', ENERGY, 'Филиал «Центральный» ПАО «Тест-Связь»', B),
                             ('3', MACHINES, FACTORY, C), ('4', OTHER, 'МУП «Водоканал» (г. Тестовск)', D), ('5', OTHER, 'ООО «Тест-Альфа»', E),
                             ('6', OTHER, 'АО «Тест-Альфа»', F), ('7', OTHER, 'ООО «Тест-Бета»', G), ('7', OTHER, 'ООО «Тест-Бета»', H)]))
    unmatched = [new_card(api, name) for name in ('ООО «Центральный»', 'ООО «ПК Тестовый завод»', 'МУП «Водоканал» (г. Примерный)',
                                                  'Тест-Альфа')]
    branch, factory, beta = (new_card(api, name) for name in ('Филиал «Центральный» АО «Тест-Энерго»', 'АО «Тестовый завод»', 'Тест-Бета'))
    overview = api.get('/api/watchlist').json()
    cards = {i['inn']: [c['id'] for c in i['cards']] for i in overview['items']}
    assert cards == {A: [branch], B: [], C: [factory], D: [], E: [], F: [], G: [beta], H: [beta]}, \
        'two organisations with one key match nothing; two INNs of one organisation both get the card'
    assert overview['summary'] | {'withVacancies': 0} == {'total': 7, 'inns': 8, 'withCards': 3, 'withVacancies': 0, 'withSignals': 0,
                                                          'withEvents': 0}
    marks = {c['id']: c['watchlist'] for c in api.get('/api/candidates').json()}
    assert [marks[card] for card in unmatched] == [None] * 4
    assert marks[branch]['name'] == 'Филиал «Центральный» АО «Тест-Энерго»' and marks[factory]['name'] == FACTORY
    assert marks[beta] == {'name': 'ООО «Тест-Бета»', 'section': OTHER, 'match': 'name'}


def test_footnote_numbers_do_not_break_the_api(client):
    api, _ = client
    rows = [('5¹', OTHER, 'ООО «Вставка»', B), ('①', OTHER, 'ООО «Кружок»', C), ('5', OTHER, FACTORY, A), ('1²', MACHINES, PLANT, D)]
    assert post_csv(api, csv_bytes(rows)).json()['rowsAccepted'] == 4
    for path in ('/api/state', '/api/candidates', '/api/candidates/INV-0254', '/api/watchlist'):
        assert api.get(path).status_code == 200, path
    assert [i['listNo'] for i in api.get('/api/watchlist').json()['items']] == ['1²', '5', '5¹', '①']


def test_a_broken_list_costs_the_marks_not_the_cards(client, monkeypatch, caplog):
    api, _ = client
    post_csv(api, csv_bytes(MINISTRY_ROWS))
    set_card(api.app.state.sessions, 'INV-0254', inn=A)

    def broken(row):
        raise ValueError(f'{row.list_no} {row.name} {row.inn}')
    monkeypatch.setattr(watchlist, 'order', broken)
    state = api.get('/api/state')
    assert state.status_code == 200 and all(c['watchlist'] is None for c in state.json()['candidates'])
    assert api.get('/api/candidates/INV-0254').json()['watchlist'] is None
    assert 'Watchlist marks skipped: ValueError' in caplog.text
    assert_no_list_content(caplog.text)


LIST_FILES = ('Важные организации.csv', 'ВАЖНЫЕ ОРГАНИЗАЦИИ.xlsx', 'список_важных_организаций.csv', 'Перечень.csv', 'ПЕРЕЧЕНЬ.csv',
              'перечень организаций.xlsx', 'WATCHLIST.csv', 'watch_list.CSV', 'Watchlist.xlsx', 'my-watchlist.txt', 'list.tsv')
SOURCE_FILES = ('backend/app/watchlist.py', 'frontend/src/pages/WatchlistPage.tsx', 'backend/tests/test_watchlist.py',
                'backend/migrations/009_watchlist.sql', 'frontend/src/components/WatchlistTable.test.ts')


def ignored_by_git(root, paths):
    result = subprocess.run(['git', '-c', 'core.ignorecase=false', '-c', 'core.quotepath=false', 'check-ignore', '--no-index', *paths],
                            cwd=root, capture_output=True, text=True, check=False)
    return set(result.stdout.splitlines())


def test_list_files_stay_out_of_git_and_images():
    """Natural names of the list file, in any case, never reach Git or an image; the feature's source files still do."""
    root = watchlist.repository_root()
    if not (root / '.git').exists() or shutil.which('git') is None:
        pytest.skip('not a git work tree')
    listed = [f'invest-guards-promo/{name}' for name in LIST_FILES[:-1]] + ['invest-guards-promo/private/list.tsv']
    overrides = [f'invest-guards-promo/{name}' for name in ('compose.override.yaml', 'compose.override.yml', 'docker-compose.override.yml',
                                                            'docker-compose.override.yaml')]
    assert ignored_by_git(root, listed + overrides) == set(listed + overrides)
    assert ignored_by_git(root, [f'invest-guards-promo/{name}' for name in SOURCE_FILES]) == set()
    for context in ('invest-guards-promo', 'invest-guards-promo/backend', 'invest-guards-promo/frontend'):
        patterns = [line.strip() for line in (root / context / '.dockerignore').read_text().splitlines() if line.startswith('**/')]

        def excluded(path):
            parts = path.split('/')
            for pattern in (p[3:] for p in patterns):
                if pattern.endswith('/') and any(fnmatch.fnmatchcase(part, pattern[:-1]) for part in parts[:-1]):
                    return True
                if fnmatch.fnmatchcase(parts[-1], pattern):
                    return True
            return False
        assert [name for name in [*LIST_FILES[:-1], 'private/list.tsv'] if not excluded(name)] == [], context
        assert [name for name in SOURCE_FILES if excluded(name)] == [], context


def test_readme_mounts_the_list_into_every_service_that_reads_it():
    project = watchlist.ROOT.parent
    compose, readme = project / 'compose.yaml', project / 'README.md'
    if not compose.exists() or not readme.exists():
        pytest.skip('no compose.yaml next to the backend')
    readers, service, inside = set(), None, False
    for line in compose.read_text().splitlines():
        if re.match(r'\S', line):
            inside, service = line.startswith('services:'), None
        elif inside and (name := re.match(r'  ([a-z][\w-]*):\s*$', line)):
            service = name.group(1)
        elif service and '*backend-env' in line:
            readers.add(service)
    example = re.search(r'x-watchlist: &watchlist\n(.*?)```', readme.read_text(), re.S).group(1)
    assert set(re.findall(r'^  ([\w-]+): \{volumes: \*watchlist\}', example, re.M)) == readers == {'backend', 'worker', 'collector', 'dzen'}
