"""Lead scoring (P8): intent from hiring alone, from land + power + hiring, a refused connection as an infrastructure
barrier, decay of old facts, one fact from two sources counted once, the Focus zone kept apart from the potential and
the GigaChat explanation that cites a fact that does not exist. Names and INNs are synthetic (region code 00)."""
import json
from datetime import date, datetime, timedelta, timezone

import httpx
import pytest
from sqlalchemy import text

from app.linking import link_pending_events
from app.llm import LlmSettings
from app.main import create_app
from app.scoring import refresh_cards
from app.scoring.config import ScoringConfig, check_types, load_config
from app.scoring.engine import CardInfo, Fact, assess
from app.scoring.explain import validate
from app.sources.base import EventItem
from app.sources.runner import push_events
from conftest import api_client
from fakes import add_source, make_inn, set_card

NOW = datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)
TODAY = date(2026, 12, 1)
COMPANY = 'ООО «Тестовый завод»'
TYPES = {
    'vacancy_growth': ('Рост числа вакансий', 'hiring', 'positive', None),
    'vacancy_mass_hiring': ('Массовый найм', 'hiring', 'positive', None),
    'land_lot_awarded': ('Определён победитель торгов', 'site', 'positive', 'Подготовка'),
    'engineering_capacity_increase': ('Запрос на увеличение мощности', 'infrastructure', 'positive', 'Подготовка'),
    'engineering_contract_signed': ('Заключён договор на присоединение', 'infrastructure', 'positive', 'Подготовка'),
    'engineering_refusal': ('Отказ в присоединении', 'infrastructure', 'negative', None),
    'construction_permit': ('Разрешение на строительство', 'construction', 'positive', 'Строительство'),
}
KINDS = {'trudvsem': 'trudvsem', 'hiring-signals': 'derived', 'torgi': 'torgi', 'rosseti': 'import', 'egrz': 'egrz'}


@pytest.fixture(scope='module')
def config():
    return load_config()


def event(event_id, code, source='rosseti', days=10, **fields):
    title, category, polarity, stage = TYPES[code]
    return Fact(ref=f'E{event_id}', kind='event', code=code, type_title=title, title=fields.pop('title', title), category=category,
                polarity=polarity, stage=stage, source_id=source, source_name=source, source_kind=KINDS.get(source, 'import'),
                day=TODAY - timedelta(days=days), event_id=event_id, **fields)


def news(n, outlet, days, text):
    return Fact(ref=f'D{n}', kind='document', code='news_publication', type_title='Публикация', title=text[:60], category='news',
                polarity='positive', source_id=outlet, source_name=outlet, source_kind='rss', source_category='Деловые СМИ',
                link='text', day=TODAY - timedelta(days=days), url=f'https://news.test/{n}', text=text)


CARD = CardInfo(company=COMPANY, city='Первоуральск', stage='Неизвестно', inn=make_inn('000000501'), created=TODAY)


def codes(result):
    return {c['code'] for c in result['leadCategories']}


def test_hiring_alone_is_a_weak_sign_of_intent(config):
    result = assess([event(1, 'vacancy_growth', 'hiring-signals'), event(2, 'vacancy_mass_hiring', 'hiring-signals')], CARD, NOW, config)
    scores = result['scores']
    assert 0 < scores['potential'] <= config.cap('hiring'), 'one category is capped: hiring alone never looks like a project'
    assert 'jobs' in codes(result) and 'infrastructure_barriers' not in codes(result)
    assert scores['barriers'] == 0 and result['barriers'] == [], 'no barrier is invented'
    assert scores['regionalEffect'] is None, 'no measurable values: unknown, not zero'
    assert result['stage'] == 'Неизвестно' and scores['stage'] is None
    repeat = [f for f in result['factors'] if f['code'] == 'vacancy_growth'][0]
    assert repeat['repeat'] == config.repeatFactor and 'повтор категории' in repeat['note']


def test_land_power_and_hiring_together(config):
    hiring = [event(1, 'vacancy_growth', 'hiring-signals', municipality='Первоуральск')]
    facts = hiring + [event(2, 'land_lot_awarded', 'torgi', municipality='Первоуральск'),
                      event(3, 'engineering_capacity_increase', municipality='Первоуральск', value=5, unit='МВт', resource='electricity')]
    alone, together = assess(hiring, CARD, NOW, config), assess(facts, CARD, NOW, config)
    assert together['scores']['potential'] > alone['scores']['potential'] + 30
    bonuses = {f['code']: f['contribution'] for f in together['factors'] if f['category'] == 'bonus'}
    assert bonuses == {'bonus_sources': 10, 'bonus_categories': 10, 'bonus_place': 5}
    assert {'site_search', 'jobs', 'expansion'} <= codes(together) and 'construction_prep' not in codes(together)
    assert together['stage'] == 'Подготовка' and together['scores']['stage'] == 40
    assert together['measures'][0]['measure'] == 'power' and together['measures'][0]['value'] == 5000
    assert together['scores']['regionalEffect'] == 70, '5 MW reaches the 5000 kW threshold'
    assert together['facts']['independentSources'] == 3 and not together['facts']['placeConflict']
    assert together['scores']['evidence'] > alone['scores']['evidence']


def test_refused_connection_is_an_infrastructure_barrier(config):
    facts = [event(1, 'engineering_capacity_increase', days=60, resource='electricity'),
             event(2, 'engineering_refusal', days=20, resource='electricity', title='Отказ: нет свободной мощности')]
    result = assess(facts, CARD, NOW, config)
    without = assess(facts[:1], CARD, NOW, config)
    barrier = result['barriers'][0]
    assert barrier['kind'] == 'power' and barrier['eventId'] == 2 and not barrier['resolved']
    assert barrier['severity'] > 50 and result['scores']['barriers'] == round(barrier['severity'])
    assert 'infrastructure_barriers' in codes(result) and 'refusal_risk' not in codes(result)
    assert result['scores']['potential'] == without['scores']['potential'], 'a barrier is scored apart from the potential'
    assert result['scores']['urgency'] > without['scores']['urgency'], 'a barrier makes the contact more urgent'

    # A contract signed after the refusal: the barrier is probably removed and weighs less.
    resolved = assess(facts + [event(3, 'engineering_contract_signed', days=5, resource='electricity')], CARD, NOW, config)
    assert resolved['barriers'][0]['resolved'] and resolved['barriers'][0]['severity'] < barrier['severity'] / 2
    assert 'infrastructure_barriers' not in codes(resolved)


def test_old_facts_decay(config):
    fresh = assess([event(1, 'construction_permit', 'egrz', days=0)], CARD, NOW, config)
    old = assess([event(1, 'construction_permit', 'egrz', days=540)], CARD, NOW, config)
    factor = old['factors'][0]
    assert factor['decay'] == 0.5 and fresh['factors'][0]['decay'] == 1
    assert old['scores']['potential'] == round(fresh['factors'][0]['contribution'] / 2)
    assert old['scores']['urgency'] < fresh['scores']['urgency']


def test_one_fact_from_two_sources_counts_once(config):
    original = event(1, 'vacancy_mass_hiring', 'trudvsem', title='Набор 120 операторов')
    copy = event(2, 'vacancy_mass_hiring', 'hiring-signals', title='Набор 120 операторов (перепубликация)', duplicate_of=1)
    single, double = assess([original], CARD, NOW, config), assess([original, copy], CARD, NOW, config)
    facts = [f for f in double['factors'] if f['category'] != 'bonus']
    assert len(facts) == 1 and facts[0]['sources'] == 2 and 'тот же факт в 2 записях' in facts[0]['note']
    assert facts[0]['contribution'] == single['factors'][0]['contribution'], 'the fact itself is not counted twice'
    assert double['facts']['unique'] == 1 and double['facts']['independentSources'] == 2
    assert [f['code'] for f in double['factors'] if f['category'] == 'bonus'] == ['bonus_sources'], 'the second source adds only the bonus'

    # The same news story in two outlets within a week is one publication fact; a month later it is another one.
    story = 'Компания построит новый цех и создаст рабочие места'
    stories = assess([news(1, 'Деловое издание', 30, story), news(2, 'Городской портал', 28, story)], CARD, NOW, config)
    assert len([f for f in stories['factors'] if f['category'] == 'news']) == 1
    later = assess([news(1, 'Деловое издание', 60, story), news(2, 'Городской портал', 10, story)], CARD, NOW, config)
    assert len([f for f in later['factors'] if f['category'] == 'news']) == 2


def test_text_barriers_and_empty_card(config):
    text = 'Директор рассказал, что компания может перенести производство в другой регион из-за нехватки электрической мощности.'
    result = assess([news(1, 'Деловое издание', 3, text)], CARD, NOW, config)
    kinds = {b['kind'] for b in result['barriers']}
    assert kinds == {'power'} or kinds == {'relocation'}, 'one barrier per publication'
    assert result['barriers'][0]['basis'] == 'text' and result['barriers'][0]['quote']

    empty = assess([], CARD, NOW, config)
    assert all(value is None for key, value in empty['scores'].items() if key != 'stage') and empty['scores']['stage'] is None
    assert codes(empty) == {'manual_review'} and empty['factors'] == []

    amount = assess([news(1, 'Деловое издание', 3, 'Компания вложит средства в цех')],
                    CardInfo(company=COMPANY, amount='1,2 млрд ₽', created=TODAY), NOW, config)
    assert amount['measures'][0]['measure'] == 'money' and amount['scores']['regionalEffect'] == 65


def test_probable_links_and_places_need_review(config):
    facts = [event(1, 'land_lot_awarded', 'torgi', municipality='Первоуральск', link='probable'),
             event(2, 'construction_permit', 'egrz', municipality='Ревда', link='probable')]
    result = assess(facts, CARD, NOW, config)
    review = next(c for c in result['leadCategories'] if c['code'] == 'manual_review')
    assert 'разным муниципалитетам' in review['reason'] and 'только вероятно' in review['reason']
    assert result['facts']['placeConflict'] and result['facts']['onlyProbable']
    probable = next(f for f in result['factors'] if f['code'] == 'land_lot_awarded')
    assert probable['confidence'] == config.linkConfidence['probable']


def test_config_is_checked(config):
    with pytest.raises(ValueError, match='неизвестные типы'):
        check_types(config.model_copy(update={'weights': {**config.weights, 'no_such_type': 5}}), list(config.weights))
    broken = json.loads(json.dumps(config.model_dump()))
    broken['regionalEffect']['measures']['jobs']['thresholds'] = [[100, 10], [50, 20]]
    with pytest.raises(ValueError):
        ScoringConfig.model_validate(broken)


def test_explanation_keeps_only_supported_statements():
    facts = [event(7, 'engineering_capacity_increase', value=5, unit='МВт', title='Заявка на 5 МВт для нового цеха'),
             news(1, 'Деловое издание', 3, 'ООО «Тестовый завод» построит цех в 2027 году')]
    answer = {'facts': [{'text': 'Компания запросила 5 МВт под новый цех [E7].', 'refs': ['E7']},
                        {'text': 'Цех построят в 2027 году.', 'refs': ['D1']},
                        {'text': 'Компания получила участок.', 'refs': ['E999']},
                        {'text': 'Инвестиции составят 3 млрд рублей.', 'refs': ['E7']},
                        {'text': 'Партнёр проекта — АО «Другая компания».', 'refs': ['D1']},
                        {'text': 'Проект крупный.', 'refs': []}],
              'stage': 'Подготовка', 'barriers': [], 'ministryHelp': ['Помочь с мощностью 5 МВт.', 'Выделить 40 га.']}
    result = validate(answer, facts, {COMPANY})
    assert [f['text'] for f in result['facts']] == ['Компания запросила 5 МВт под новый цех [E7].', 'Цех построят в 2027 году.']
    assert result['facts'][0]['eventIds'] == [7] and result['facts'][1]['urls'] == ['https://news.test/1']
    assert result['ministryHelp'] == ['Помочь с мощностью 5 МВт.']
    reasons = ' | '.join(result['dropped'])
    assert 'нет факта E999' in reasons and 'числа 3 нет' in reasons and 'не организация карточки' in reasons
    assert 'нет ссылок' in reasons and 'числа 40 нет' in reasons
    assert validate({'stage': 'Почти готово'}, facts, {COMPANY})['stage'] == 'Неизвестно'


# --- API: stored assessment, refresh, Focus zone, explanation ---------------------------------------------------------

class Llm:
    def __init__(self, answer):
        self.answer, self.calls = answer, []

    def __call__(self, request):
        body = json.loads(request.content)
        self.calls.append(body)
        return httpx.Response(200, json={'choices': [{'message': {'content': json.dumps(self.answer, ensure_ascii=False)}}],
                                         'usage': {'prompt_tokens': 500, 'completion_tokens': 200}}, headers={'x-litellm-response-cost': '0.001'})


def item(kind, title, inn, place, key, days=5, **fields):
    return EventItem(event_type=kind, title=title, inn=inn, municipality=place, external_id=key, company_name=COMPANY,
                     event_date=date.today() - timedelta(days=days), **fields)


@pytest.fixture
def env(database_url):
    llm = Llm({'facts': [], 'stage': 'Подготовка', 'barriers': [], 'ministryHelp': []})
    app = create_app(database_url, worker=False, llm_transport=httpx.MockTransport(llm),
                     llm_settings=LlmSettings(base_url='https://llm.test/v1', api_key='test', budget_usd=5, daily_budget_usd=5))
    with api_client(app) as api:
        sessions = app.state.sessions
        add_source(sessions, 'rosseti-test', kind='import', name='Россети (тест)')
        add_source(sessions, 'torgi-test', kind='torgi', name='Торги (тест)')
        yield api, sessions, llm


def project(api, sessions, inn):
    with sessions() as db:
        push_events(db, 'rosseti-test', [item('engineering_capacity_increase', 'Заявка на 5 МВт для нового цеха', inn, 'Первоуральск', 'r1',
                                              value=5, value_unit='МВт', raw={'resource': 'electricity'})])
        push_events(db, 'torgi-test', [item('land_lot_awarded', 'Участок под новый цех', inn, 'Первоуральск', 't1')])
    link_pending_events(sessions)
    return next(c for c in api.get('/api/candidates').json() if c['inn'] == inn)


def test_assessment_api_refreshes_only_when_needed(env):
    api, sessions, _ = env
    card = project(api, sessions, make_inn('000000502'))
    assert card['assessment'] is None, 'computed by the worker step or on request, not by linking'
    first = api.get(f'/api/candidates/{card["id"]}/assessment').json()
    assert first['scores']['potential'] > 0 and first['stage'] == 'Подготовка' and first['facts']['events'] == 2
    assert {f['eventId'] for f in first['factors'] if f['eventId']} == {e['id'] for e in api.get(f'/api/candidates/{card["id"]}/events').json()}
    assert api.get(f'/api/candidates/{card["id"]}/assessment').json()['computedAt'] == first['computedAt'], 'unchanged card: no recompute'
    stored = api.get(f'/api/candidates/{card["id"]}').json()['assessment']
    assert stored['scores'] == first['scores'], 'kept in the card for the queue'

    # A refused connection linked to the same site: the card changed, the assessment follows.
    inn = card['inn']
    with sessions() as db:
        push_events(db, 'rosseti-test', [item('engineering_refusal', 'Отказ в присоединении 5 МВт', inn, 'Первоуральск', 'r2', days=1,
                                              raw={'resource': 'electricity'})])
    link_pending_events(sessions)
    second = api.get(f'/api/candidates/{card["id"]}/assessment').json()
    assert second['computedAt'] != first['computedAt'] and second['barriers'][0]['kind'] == 'power'
    assert 'infrastructure_barriers' in {c['code'] for c in second['leadCategories']}
    assert second['scores']['potential'] == first['scores']['potential']
    assert api.get('/api/candidates/INV-99999/assessment').status_code == 404
    config = api.get('/api/scoring/config').json()
    assert config['version'] == load_config().version and config['weights']['construction_permit'] > 0


def test_worker_step_and_daily_decay(env):
    api, sessions, _ = env
    card = project(api, sessions, make_inn('000000503'))
    result = refresh_cards(sessions)
    assert result['refreshed'] >= 1
    assert refresh_cards(sessions)['refreshed'] == 0, 'fresh assessments are left alone'
    state = {c['id']: c for c in api.get('/api/state').json()['candidates']}
    assert state[card['id']]['assessment']['scores']['potential'] > 0
    tomorrow = datetime.now(timezone.utc) + timedelta(days=1)
    assert refresh_cards(sessions, now=tomorrow)['refreshed'] >= 1, 'once a day for the decay'


def test_focus_zone_does_not_change_the_potential(env):
    api, sessions, _ = env
    card = project(api, sessions, make_inn('000000504'))
    clean = api.get(f'/api/candidates/{card["id"]}/assessment').json()
    risk = {'verdict': 'red', 'inn': card['inn'], 'company': COMPANY, 'status': 'Действующее', 'checkedAt': '2026-12-01T00:00:00Z',
            'flags': [{'level': 'red', 'code': 'bankruptcy', 'title': 'Банкротство', 'detail': ''}]}
    set_card(sessions, card['id'], risk=risk)
    with sessions() as db:
        db.execute(text('UPDATE candidates SET updated_at = now() WHERE number = :n'), {'n': int(card['id'].split('-')[1])})
        db.commit()
    red = api.get(f'/api/candidates/{card["id"]}/assessment').json()
    assert red['computedAt'] != clean['computedAt'], 'the card changed: the assessment is computed again'
    assert red['scores'] == clean['scores'], 'the Focus zone is a risk of its own, never a part of the potential'
    assert red['leadCategories'] == clean['leadCategories'] and red['barriers'] == clean['barriers']


def test_explanation_drops_unknown_facts(env):
    api, sessions, llm = env
    card = project(api, sessions, make_inn('000000505'))
    events = api.get(f'/api/candidates/{card["id"]}/events').json()
    power = next(e for e in events if e['type'] == 'engineering_capacity_increase')['id']
    llm.answer = {'facts': [{'text': 'Компания запросила 5 МВт под новый цех.', 'refs': [f'E{power}']},
                            {'text': 'Компания уже построила цех.', 'refs': ['E999999']}],
                  'stage': 'Подготовка', 'barriers': [], 'ministryHelp': ['Помочь с подключением мощности.']}
    result = api.post(f'/api/candidates/{card["id"]}/explain').json()
    explanation = result['explanation']
    assert [f['eventIds'] for f in explanation['facts']] == [[power]]
    assert any('E999999' in reason for reason in explanation['dropped'])
    assert explanation['stage'] == 'Подготовка' and explanation['ministryHelp'] == ['Помочь с подключением мощности.']
    assert explanation['factsHash'] == result['factsHash']
    sent = llm.calls[-1]
    assert sent['response_format']['json_schema']['schema']['required'] == ['facts', 'stage', 'barriers', 'ministryHelp']
    prompt = sent['messages'][-1]['content']
    assert f'[E{power}]' in prompt and 'перечн' not in prompt.lower() and 'watchlist' not in prompt.lower()
    usage = api.get('/api/llm/usage').json()
    assert usage['byPurpose'].get('explain', 0) > 0
    assert api.get(f'/api/candidates/{card["id"]}').json()['assessment']['explanation']['facts'][0]['refs'] == [f'E{power}']


def test_explanation_needs_configured_ai(database_url):
    app = create_app(database_url, worker=False, llm_settings=LlmSettings())
    with api_client(app) as api:
        add_source(app.state.sessions, 'rosseti-test', kind='import')
        add_source(app.state.sessions, 'torgi-test', kind='torgi')
        card = project(api, app.state.sessions, make_inn('000000506'))
        response = api.post(f'/api/candidates/{card["id"]}/explain')
        assert response.status_code == 502 and 'не настроен' in response.json()['detail']
        assert api.get(f'/api/candidates/{card["id"]}').json()['assessment'] is None
