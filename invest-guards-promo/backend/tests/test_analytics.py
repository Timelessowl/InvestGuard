"""Live analytics from the database and the assistant's read-only event tools."""
import json
from datetime import date, timedelta

import pytest

from app.agent import Agent, TOOLS
from app.linking import link_pending_events
from app.main import create_app
from app.scoring import refresh_cards
from app.sources.base import EventItem
from app.sources.runner import push_events
from conftest import api_client
from fakes import add_source, make_inn

COMPANY = 'ООО «Тестовый завод»'


def item(kind, title, inn, key, days=5, **fields):
    return EventItem(event_type=kind, title=title, inn=inn, municipality='Первоуральск', external_id=key, company_name=COMPANY,
                     event_date=date.today() - timedelta(days=days), **fields)


@pytest.fixture
def env(database_url):
    app = create_app(database_url, worker=False)
    with api_client(app) as api:
        sessions = app.state.sessions
        add_source(sessions, 'rosseti-test', kind='import', name='Россети (тест)')
        add_source(sessions, 'torgi-test', kind='torgi', name='Торги (тест)')
        yield api, sessions, app


def project(sessions, inn):
    with sessions() as db:
        push_events(db, 'rosseti-test', [item('engineering_capacity_increase', 'Заявка на 5 МВт для нового цеха', inn, 'r1',
                                              value=5, value_unit='МВт', raw={'resource': 'electricity'})])
        push_events(db, 'torgi-test', [item('land_lot_awarded', 'Участок под новый цех', inn, 't1')])
    link_pending_events(sessions)


def test_live_analytics_counts_only_measured_data(env):
    api, sessions, _ = env
    assert api.get('/api/health').json()['mode'] == 'demo', 'only demo cards: the health check does not claim real data'
    empty = api.get('/api/analytics/live').json()
    cards_before = empty['projects']['total']
    assert empty['events'] == {'total': 0, 'last30Days': 0, 'linked': 0, 'review': 0, 'barriers': 0}
    assert empty['projects']['confirmedBySeveral'] == 0 and empty['projects']['withBarriers'] == 0
    assert empty['byBarrier'] == [] and empty['byEventCategory'] == []
    assert {s['id'] for s in empty['sources']} >= {'rosseti-test', 'torgi-test'}
    assert all(s['events'] == 0 and s['cards'] == 0 for s in empty['sources'] if s['id'].endswith('-test'))

    inn = make_inn('000000601')
    project(sessions, inn)
    refresh_cards(sessions)
    assert api.get('/api/health').json()['mode'] == 'live'
    live = api.get('/api/analytics/live').json()
    assert live['events']['total'] == 2 and live['events']['last30Days'] == 2 and live['events']['linked'] == 2
    assert live['projects']['total'] == cards_before + 1 and live['projects']['confirmedBySeveral'] == 1
    assert live['projects']['assessed'] >= 1 and live['companiesWithSignals'] >= 1
    assert {'label': 'Первоуральск', 'value': 1} in live['byMunicipality']
    assert sum(r['value'] for r in live['byEventCategory']) == 2
    assert live['byLeadCategory'], 'categories of the assessed card'
    by_source = {s['id']: s for s in live['sources']}
    assert by_source['rosseti-test']['events'] == 1 and by_source['rosseti-test']['cards'] == 1
    assert by_source['rosseti-test']['approvedCards'] == 0

    # A refused connection: one more barrier event and a card with an active barrier.
    with sessions() as db:
        push_events(db, 'rosseti-test', [item('engineering_refusal', 'Отказ в присоединении 5 МВт', inn, 'r2', days=1,
                                              raw={'resource': 'electricity'})])
    link_pending_events(sessions)
    refresh_cards(sessions)
    live = api.get('/api/analytics/live').json()
    assert live['events']['barriers'] == 1 and live['projects']['withBarriers'] == 1
    assert live['byBarrier'] and live['byBarrier'][0]['value'] == 1


def test_assistant_reads_events_without_the_important_list(env):
    api, sessions, app = env
    inn = make_inn('000000602')
    project(sessions, inn)
    card = next(c for c in api.get('/api/candidates').json() if c['inn'] == inn)
    names = {t['function']['name'] for t in TOOLS}
    assert {'search_events', 'get_candidate_events'} <= names

    agent = Agent(sessions, app.state.llm, app.state.http, app.state.focus)
    found = agent.call('search_events', {'inn': inn})
    assert found['total'] == 2 and {e['type'] for e in found['items']} == {'engineering_capacity_increase', 'land_lot_awarded'}
    assert all(e['candidates'][0]['id'] == card['id'] for e in found['items'])
    assert agent.call('search_events', {'type': 'land_lot_awarded', 'municipality': 'Первоуральск'})['total'] == 1
    assert agent.call('search_events', {'candidate_id': card['id'], 'date_from': (date.today() - timedelta(days=1)).isoformat()})['total'] == 0
    assert 'error' in agent.call('search_events', {'processing': 'everything'})
    assert agent.call('search_events', {'processing': 'linked', 'inn': inn})['total'] == 2

    history = agent.call('get_candidate_events', {'id': card['id']})
    assert history['eventsTotal'] == 2 and history['assessment']['scores']['potential'] > 0
    assert history['assessment']['stage'] == 'Подготовка' and history['assessment']['factors']
    assert 'error' in agent.call('get_candidate_events', {'id': 'INV-99999'})
    sent = json.dumps([found, history], ensure_ascii=False)
    assert 'watchlist' not in sent, 'the important-organisations mark is not passed to AI'
