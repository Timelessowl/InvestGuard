"""Organisations and investment projects: several projects of one legal entity, events from different sources on one
site, confidence levels, identifiers, the analyst's merge, split, link and detach with history, stage history, strict
news matching, and no Kontur.Focus calls without an INN. Names and INNs are synthetic (region code 00)."""
import json
from datetime import date, timedelta
from decimal import Decimal

import httpx
import pytest

from app.focus import FocusSettings
from app.linking import link_pending_events
from app.llm import LlmSettings
from app.main import create_app
from app.sources.base import EventItem
from app.sources.runner import push_events
from conftest import api_client
from fakes import add_source, make_inn, set_card

TODAY = date.today()
COMPANY = 'ООО «Тестовый завод»'


def item(kind, title, inn=None, place=None, key=None, day=None, **fields):
    return EventItem(event_type=kind, title=title, inn=inn, municipality=place, external_id=key or title, event_date=day or TODAY - timedelta(days=5),
                     company_name=fields.pop('company', COMPANY), **fields)


class Focus:
    """Counts Kontur.Focus requests; answers 'company not found'."""

    def __init__(self):
        self.requests = []

    def __call__(self, request):
        self.requests.append(request.url.params.get('inn'))
        return httpx.Response(200, json=[])


@pytest.fixture
def env(database_url, monkeypatch):
    focus = Focus()
    app = create_app(database_url, worker=False, llm_settings=LlmSettings(), focus_transport=httpx.MockTransport(focus),
                     focus_settings=FocusSettings(api_key='test-key'))
    with api_client(app) as api:
        sessions = app.state.sessions
        for source_id, name in (('rosseti', 'Россети Урал'), ('torgi-test', 'Торги'), ('egrz-test', 'Экспертиза')):
            add_source(sessions, source_id, kind='import', name=name)
        yield api, sessions, focus


def push(sessions, source_id, *items):
    with sessions() as db:
        return push_events(db, source_id, list(items))


def link(api):
    return link_pending_events(api.app.state.sessions, focus=api.app.state.focus)


def by_title(api, **params):
    return {e['title']: e for e in api.get('/api/events', params={'limit': 200, **params}).json()['items']}


def cards_of(api, inn):
    return sorted((c for c in api.get('/api/candidates').json() if c['inn'] == inn), key=lambda c: c['city'])


def changes(api, card_id, action=None):
    entries = api.get(f'/api/candidates/{card_id}/history').json()['changes']
    return [e for e in entries if action is None or e['action'] == action]


def test_one_company_three_projects_in_three_places(env):
    api, sessions, _ = env
    inn = make_inn('000000101')
    push(sessions, 'rosseti', item('engineering_connection', 'Заявка на 5 МВт для нового завода', inn, 'Первоуральск'))
    push(sessions, 'torgi-test', item('land_lot_awarded', 'Участок под новый завод', inn, 'Первоуральск'),
         item('land_lot_awarded', 'Участок под склад', inn, 'Нижний Тагил'))
    push(sessions, 'egrz-test', item('construction_permit', 'Реконструкция цеха', inn, 'Екатеринбург', address='г. Екатеринбург, ул. Тестовая, д. 7'),
         item('construction_permit', 'Склад готовой продукции', inn, 'Нижний Тагил'))
    push(sessions, 'rosseti', item('engineering_capacity_increase', 'Увеличение мощности цеха', inn, 'Екатеринбург'))
    link(api)
    cards = cards_of(api, inn)
    assert [c['city'] for c in cards] == ['Екатеринбург', 'Нижний Тагил', 'Первоуральск'], 'one INN, three sites, three projects'
    assert all(c['origin'] == 'events' and len(c['evidence']) == 2 for c in cards)
    found = by_title(api)
    town, tagil, pervo = (c['id'] for c in cards)
    assert {found[t]['candidates'][0]['id'] for t in ('Реконструкция цеха', 'Увеличение мощности цеха')} == {town}
    assert {found[t]['candidates'][0]['id'] for t in ('Участок под склад', 'Склад готовой продукции')} == {tagil}
    assert cards[0]['project']['addresses'] == ['г. Екатеринбург, ул. Тестовая, д. 7'], 'a confirmed event teaches the site'

    # The same address spelled differently is a confirmed match; the municipality alone is only probable with several projects.
    push(sessions, 'rosseti', item('engineering_connection', 'Газ для цеха', inn, 'Екатеринбург', address='Екатеринбург, улица Тестовая, 7'),
         item('investment_equipment', 'Станки', inn, 'Екатеринбург'), item('corporate_expansion', 'Компания объявила о росте', inn))
    link(api)
    found = by_title(api)
    assert found['Газ для цеха']['candidates'] == [{'id': town, 'confidence': 'confirmed'}]
    assert found['Станки']['candidates'] == [{'id': town, 'confidence': 'probable'}]
    company_level = found['Компания объявила о росте']
    assert company_level['processingStatus'] == 'review' and {c['confidence'] for c in company_level['candidates']} == {'manual_review'}
    assert len(company_level['candidates']) == 3, 'an event without a place is offered to every project, linked to none'

    page = api.get('/api/organizations', params={'inn': inn}).json()
    assert page['total'] == 1 and page['items'][0]['projects'] == 3 and page['items'][0]['events'] == 9
    org = api.get(f'/api/organizations/{page["items"][0]["id"]}').json()
    assert org['inn'] == inn and org['name'] == COMPANY and COMPANY in org['names']
    assert sorted(p['id'] for p in org['projects']) == sorted([town, tagil, pervo])
    assert len(api.get(f'/api/organizations/{org["id"]}/projects').json()) == 3
    assert api.get(f'/api/organizations/{org["id"]}/events', params={'limit': 5}).json()['total'] == 9
    assert api.get('/api/organizations', params={'q': 'тестовый'}).json()['total'] == 1
    assert api.get('/api/organizations/999999').status_code == 404
    related = api.get(f'/api/candidates/{pervo}/related').json()
    assert related['organization']['inn'] == inn
    assert sorted(p['id'] for p in related['projects']) == sorted([town, tagil]) and 'Тот же ИНН' in related['projects'][0]['reason']
    assert related['nameMatches'] == []
    suggested = [e for e in related['events'] if e['match'] == 'suggested']
    assert [e['event']['title'] for e in suggested] == ['Компания объявила о росте']


def test_events_from_different_sources_join_one_site(env):
    """Hiring, then a land plot, then more power on the same plot: one project card, with stage history."""
    api, sessions, _ = env
    inn = make_inn('000000202')
    plot = '66:21:0101001:77'
    push(sessions, 'hiring-signals', item('vacancy_mass_hiring', 'Массовый найм: ООО «Тестовый завод» — Ревда', inn, 'Ревда',
                                          day=TODAY - timedelta(days=60), raw={'employerKey': f'inn:{inn}'}))
    assert link(api)['waiting'] == 1, 'hiring alone does not make a project'
    push(sessions, 'torgi-test', item('land_lot_awarded', 'Договор аренды участка 4 га', inn, 'Ревда', cadastral_number=plot,
                                      day=TODAY - timedelta(days=30)))
    assert link(api)['linked'] == 1
    card = cards_of(api, inn)[0]
    assert card['stage'] == 'Подготовка' and card['project']['cadastralNumbers'] == [plot]
    # No municipality in the grid operator's record, but the same plot: a confirmed match.
    push(sessions, 'rosseti', item('engineering_capacity_increase', 'Увеличение мощности до 3 МВт', inn, None, cadastral_number=plot,
                                   value=Decimal(3000), value_unit='кВт', day=TODAY - timedelta(days=2)))
    link(api)
    assert by_title(api)['Увеличение мощности до 3 МВт']['candidates'] == [{'id': card['id'], 'confidence': 'confirmed'}]
    events = api.get(f'/api/candidates/{card["id"]}/events').json()
    assert [e['sourceId'] for e in events] == ['hiring-signals', 'torgi-test', 'rosseti']

    push(sessions, 'egrz-test', item('construction_permit', 'Разрешение на строительство цеха', inn, 'Ревда', cadastral_number=plot))
    link(api)
    project = api.get(f'/api/candidates/{card["id"]}/history').json()
    assert project['stage'] == 'Строительство' and project['firstEvent']['title'].startswith('Массовый найм')
    assert project['firstEvent']['date'] == (TODAY - timedelta(days=60)).isoformat()
    assert [t['confidence'] for t in project['timeline']] == ['confirmed'] * 4
    assert len(project['sources']) == 4 and {'Торги', 'Россети Урал', 'Экспертиза'} <= {s['source'] for s in project['sources']}
    stage = project['stageChanges'][-1]
    assert (stage['fromValue'], stage['toValue'], stage['actor']) == ('Подготовка', 'Строительство', 'system')
    assert 'Разрешение на строительство цеха' in stage['reason']
    linked = [c for c in project['changes'] if c['action'] == 'event_linked']
    assert {c['eventTitle'] for c in linked} >= {'Увеличение мощности до 3 МВт', 'Разрешение на строительство цеха'}
    assert changes(api, card['id'], 'created')[0]['reason'].startswith('Порог')

    # The analyst moves the stage on, with a reason; rules never move it back.
    patched = api.patch(f'/api/candidates/{card["id"]}/project', json={'stage': 'Запуск', 'reason': 'Компания сообщила о пуске'})
    assert patched.status_code == 200 and patched.json()['stage'] == 'Запуск'
    push(sessions, 'egrz-test', item('project_expertise', 'Экспертиза проекта', inn, 'Ревда', cadastral_number=plot))
    link(api)
    project = api.get(f'/api/candidates/{card["id"]}/history').json()
    assert project['stage'] == 'Запуск'
    assert [(s['toValue'], s['actor'], s['reason']) for s in project['stageChanges']][-1] == ('Запуск', 'analyst', 'Компания сообщила о пуске')


def test_confidence_levels(env):
    api, sessions, _ = env
    inn = make_inn('000000405')
    set_card(sessions, 'INV-0261', inn=inn, project={'cadastralNumbers': ['66:41:0000001:1']})
    set_card(sessions, 'INV-0258', inn=inn)
    push(sessions, 'rosseti', item('engineering_connection', 'По участку', inn, None, cadastral_number='66:41:0000001:1'),
         item('engineering_connection', 'В Екатеринбурге', inn, 'Екатеринбург'),
         item('engineering_connection', 'В Ревде', inn, 'Ревда'), item('engineering_connection', 'Без места', inn))
    link(api)
    found = by_title(api)
    assert found['По участку']['candidates'] == [{'id': 'INV-0261', 'confidence': 'confirmed'}]
    assert found['В Екатеринбурге']['candidates'] == [{'id': 'INV-0261', 'confidence': 'probable'}]
    for title in ('В Ревде', 'Без места'):
        assert found[title]['processingStatus'] == 'review'
        assert sorted((c['id'], c['confidence']) for c in found[title]['candidates']) == [('INV-0258', 'manual_review'), ('INV-0261', 'manual_review')]
    assert 'другой проект' in found['В Ревде']['processingReason']
    evidence = {e.get('eventId') for e in api.get('/api/candidates/INV-0261').json()['evidence']}
    assert {found['По участку']['id'], found['В Екатеринбурге']['id']} <= evidence
    assert found['В Ревде']['id'] not in evidence, 'a suggestion is not evidence'
    # Same INN alone never merges cards: both stay in the queue.
    assert {c['id'] for c in cards_of(api, inn)} == {'INV-0261', 'INV-0258'}


def test_employer_id_resolves_organisation_only_when_confirmed(env):
    api, sessions, _ = env
    inn, other = make_inn('000000303'), make_inn('000000304')
    set_card(sessions, 'INV-0254', inn=inn)
    push(sessions, 'trudvsem', item('vacancy_opened', 'Оператор линии', inn, 'Ревда', source_company_id='emp-1'),
         item('vacancy_opened', 'Сварщик', inn, 'Ревда', source_company_id='emp-2'))
    push(sessions, 'trudvsem', item('vacancy_opened', 'Токарь', other, 'Ревда', source_company_id='emp-2', company='ООО «Другой завод»'))
    assert link(api)['aggregated'] == 3
    # Hiring signals of employers known only by their id in the job source.
    push(sessions, 'hiring-signals', item('vacancy_mass_hiring', 'Найм emp-1', None, 'Ревда', raw={'employerKey': 'trudvsem:emp-1'}),
         item('vacancy_mass_hiring', 'Найм emp-2', None, 'Ревда', raw={'employerKey': 'trudvsem:emp-2'}))
    link(api)
    found = by_title(api)
    assert found['Найм emp-1']['candidates'] == [{'id': 'INV-0254', 'confidence': 'confirmed'}]
    detail = api.get(f'/api/events/{found["Найм emp-1"]["id"]}').json()
    assert 'ID работодателя' in detail['links'][0]['reason']
    assert found['Найм emp-2']['processingStatus'] == 'review', 'an id seen with two INNs is not trusted'
    org_id = api.get('/api/organizations', params={'inn': inn}).json()['items'][0]['id']
    identifiers = {(i['scheme'], i['value']): i for i in api.get(f'/api/organizations/{org_id}').json()['identifiers']}
    assert identifiers[('trudvsem', 'emp-1')]['verified'] is True
    assert identifiers[('trudvsem', 'emp-2')]['verified'] is False and identifiers[('trudvsem', 'emp-2')]['note']
    # The analyst decides: emp-2 is this organisation. The waiting signal is evaluated again.
    assert api.post(f'/api/organizations/{org_id}/identifiers', json={'scheme': 'nosuch', 'value': 'x'}).status_code == 409
    assert api.post(f'/api/organizations/{org_id}/identifiers', json={'scheme': 'ogrn', 'value': '1234567890123'}).status_code == 409
    confirmed = api.post(f'/api/organizations/{org_id}/identifiers', json={'scheme': 'trudvsem', 'value': 'emp-2'}).json()
    assert {(i['scheme'], i['value'], i['verified']) for i in confirmed['identifiers']} >= {('trudvsem', 'emp-2', True)}
    link(api)
    assert by_title(api)['Найм emp-2']['candidates'] == [{'id': 'INV-0254', 'confidence': 'confirmed'}]
    # Relations between organisations are informational and never merge projects.
    other_id = api.get('/api/organizations', params={'inn': other}).json()['items'][0]['id']
    related = api.post(f'/api/organizations/{org_id}/relations', json={'relatedId': other_id, 'kind': 'parent'}).json()
    assert related['relations'][0]['label'] == 'Дочерняя организация'
    assert api.get(f'/api/organizations/{other_id}').json()['relations'][0]['label'] == 'Материнская организация'
    assert api.post(f'/api/organizations/{org_id}/relations', json={'relatedId': org_id, 'kind': 'group'}).status_code == 409
    removed = api.delete(f'/api/organizations/{org_id}/relations/{related["relations"][0]["id"]}').json()
    assert removed['relations'] == []


def test_merge_split_link_and_detach_with_history(env):
    api, sessions, _ = env
    inn, other = make_inn('000000506'), make_inn('000000507')
    push(sessions, 'egrz-test', item('construction_permit', 'Разрешение на цех', inn, 'Ревда'))
    push(sessions, 'rosseti', item('engineering_connection', 'Заявка на 2 МВт', inn, 'Ревда'), item('investment_equipment', 'Линия покраски', inn, 'Ревда'))
    link(api)
    card = cards_of(api, inn)[0]['id']
    ids = {title: e['id'] for title, e in by_title(api).items()}
    manual = api.post('/api/candidates', json={'company': 'Тестовый завод', 'sector': 'Металлургия', 'city': 'Ревда',
                                               'signal': 'Компания строит цех в Ревде', 'source': 'Звонок в министерство'}).json()['id']

    merged = api.post(f'/api/candidates/{card}/merge', json={'otherId': manual, 'reason': 'Тот же завод'})
    assert merged.status_code == 200
    assert any(e['source'] == 'Звонок в министерство' for e in merged.json()['evidence'])
    assert manual not in {c['id'] for c in api.get('/api/candidates').json()}, 'a merged card leaves the queue'
    assert manual not in {c['id'] for c in api.get('/api/state').json()['candidates']}
    assert api.get(f'/api/candidates/{manual}').json()['mergedInto'] == card
    assert api.patch(f'/api/candidates/{manual}', json={'status': 'review'}).status_code == 409
    assert api.post(f'/api/candidates/{card}/merge', json={'otherId': manual}).status_code == 409
    assert api.post(f'/api/candidates/{card}/merge', json={'otherId': card}).status_code == 409
    project = api.get(f'/api/candidates/{card}/history').json()
    assert project['mergedFrom'] == [manual]
    assert {(c['cardId'], c['action']) for c in project['changes']} >= {(card, 'merged'), (manual, 'created'), (manual, 'merged_into')}
    stranger = api.post('/api/candidates', json={'company': 'Чужой завод', 'sector': 'Металлургия', 'city': 'Ревда',
                                                 'signal': 'Другая компания строит цех', 'source': 'Пресс-релиз'}).json()['id']
    assert api.patch(f'/api/candidates/{stranger}/project', json={'inn': other, 'reason': 'Из выписки'}).status_code == 200
    refused = api.post(f'/api/candidates/{card}/merge', json={'otherId': stranger})
    assert refused.status_code == 409 and 'разные ИНН' in refused.json()['detail']
    assert changes(api, stranger, 'inn')[0]['toValue'] == other

    # Split: the paint line is another project of the company.
    split = api.post(f'/api/candidates/{card}/split', json={'eventIds': [ids['Линия покраски']], 'reason': 'Отдельная площадка'})
    assert split.status_code == 200
    source, target = split.json()['source'], split.json()['target']
    assert ids['Линия покраски'] not in {e.get('eventId') for e in source['evidence']}
    assert [e.get('eventId') for e in target['evidence']] == [ids['Линия покраски']]
    assert target['inn'] == inn and target['origin'] == 'manual' and target['company'] == source['company']
    assert by_title(api)['Линия покраски']['candidates'] == [{'id': target['id'], 'confidence': 'confirmed'}]
    assert changes(api, card, 'split')[0]['toValue'] == target['id'] and changes(api, target['id'], 'split_from')[0]['toValue'] == card
    # A new version of the event stays with the analyst's choice.
    push(sessions, 'rosseti', item('investment_equipment', 'Линия покраски', inn, 'Ревда', value=Decimal(5)))
    link(api)
    assert by_title(api)['Линия покраски']['candidates'] == [{'id': target['id'], 'confidence': 'confirmed'}]
    emptied = api.post(f'/api/candidates/{target["id"]}/split', json={'eventIds': [ids['Линия покраски']]})
    assert emptied.status_code == 409 and 'ничего не останется' in emptied.json()['detail']
    assert api.post(f'/api/candidates/{card}/split', json={'eventIds': [999999]}).status_code == 409
    assert api.post(f'/api/candidates/{card}/split', json={}).status_code == 422

    # Detach: the analyst says the event is not about this project; rules do not put it back.
    detached = api.delete(f'/api/events/{ids["Заявка на 2 МВт"]}/link/{card}', params={'reason': 'Заявка соседнего цеха'})
    assert detached.status_code == 200 and ids['Заявка на 2 МВт'] not in {e.get('eventId') for e in detached.json()['evidence']}
    assert by_title(api)['Заявка на 2 МВт']['processingStatus'] == 'review'
    push(sessions, 'rosseti', item('engineering_connection', 'Заявка на 2 МВт', inn, 'Ревда', value=Decimal(2)))
    link(api)
    assert card not in {c['id'] for c in by_title(api)['Заявка на 2 МВт']['candidates']}
    assert changes(api, card, 'event_unlinked')[0]['reason'] == 'Заявка соседнего цеха'
    # ...until the analyst links it again.
    relinked = api.post(f'/api/events/{ids["Заявка на 2 МВт"]}/link', json={'candidateId': card})
    assert relinked.status_code == 200 and ids['Заявка на 2 МВт'] in {e.get('eventId') for e in relinked.json()['evidence']}
    links = api.get(f'/api/events/{ids["Заявка на 2 МВт"]}').json()['links']
    assert {(l['id'], l['linkedBy']) for l in links if l['id'] == card} == {(card, 'analyst')}
    assert api.delete(f'/api/events/{ids["Заявка на 2 МВт"]}/link/INV-0241').status_code == 404


def test_event_review_actions_and_no_focus_without_inn(env, monkeypatch):
    api, sessions, focus = env
    monkeypatch.setenv('FOCUS_AUTO_CHECK_EVENTS', '1')
    push(sessions, 'rosseti', item('engineering_connection', 'Заявка без ИНН', None, 'Ревда', company='ООО «Безымянный завод»'),
         item('construction_permit', 'Разрешение без ИНН', None, 'Ревда', company='ООО «Безымянный завод»'),
         item('other', 'Шум', None, 'Ревда', company=None))
    link(api)
    assert not focus.requests, 'no INN, no Focus'
    found = by_title(api)
    assert all(found[t]['processingStatus'] == 'review' for t in found)
    created = api.post(f'/api/events/{found["Заявка без ИНН"]["id"]}/review', json={'action': 'new_card', 'reason': 'Отдельный проект'})
    assert created.status_code == 200
    card = created.json()['links'][0]
    assert card['confidence'] == 'confirmed' and card['linkedBy'] == 'analyst'
    view = api.get(f'/api/candidates/{card["id"]}').json()
    assert view['inn'] is None and view['company'] == 'ООО «Безымянный завод»' and view['city'] == 'Ревда'
    assert not focus.requests, 'a card without an INN is never checked'
    # The name matches, but there is no INN: offered to the analyst, never linked by rules.
    related = api.get(f'/api/candidates/{card["id"]}/related').json()
    assert [(e['event']['title'], e['match']) for e in related['events']] == [('Разрешение без ИНН', 'name')]
    assert api.post(f'/api/events/{found["Шум"]["id"]}/review', json={'action': 'new_card'}).status_code == 409
    ignored = api.post(f'/api/events/{found["Шум"]["id"]}/review', json={'action': 'ignore', 'reason': 'Мусор'}).json()
    assert ignored['processingStatus'] == 'ignored'
    assert api.post(f'/api/events/{found["Заявка без ИНН"]["id"]}/review', json={'action': 'ignore'}).status_code == 409
    relink = api.post(f'/api/events/{found["Шум"]["id"]}/review', json={'action': 'relink'}).json()
    assert relink['processingStatus'] == 'new'

    # With an INN the event card is checked (FOCUS_AUTO_CHECK_EVENTS=1): the control case.
    inn = make_inn('000000608')
    push(sessions, 'rosseti', item('engineering_connection', 'Заявка с ИНН', inn, 'Ревда'), item('construction_permit', 'Разрешение с ИНН', inn, 'Ревда'))
    link(api)
    assert focus.requests and set(focus.requests) == {inn}


class Newsroom:
    """RSS feed and GigaChat stand-in: each article has its own triage answer and an embedding far from the others."""

    def __init__(self):
        self.items, self.triage, self.vectors = [], {}, {}

    def add(self, url, title, body, company, place, signal_type='Новый объект'):
        self.items.append((title, url, body))
        self.triage[title] = {'is_investment_signal': True, 'in_sverdlovsk_region': True, 'company': company, 'municipality': place,
                              'signal_title': title, 'signal_type': signal_type, 'amount_rub': None, 'key_quote': body[:100],
                              'confidence': 85, 'reason': 'Компания объявила о проекте', 'inn': ''}

    def feed(self, request):
        body = ''.join(f'<item><title>{t}</title><link>{u}</link><pubDate>Thu, 29 Oct 2026 10:00:00 +0500</pubDate>'
                       f'<description>{b}</description></item>' for t, u, b in self.items)
        return httpx.Response(200, text=f'<?xml version="1.0"?><rss><channel>{body}</channel></rss>')

    def vector(self, text):
        index = self.vectors.setdefault(text, len(self.vectors))
        return [1.0 if i == index else 0.0 for i in range(64)]

    def llm(self, request):
        body = json.loads(request.content)
        if request.url.path.endswith('/embeddings'):
            data = [{'index': i, 'embedding': self.vector(t)} for i, t in enumerate(body['input'])]
            return httpx.Response(200, json={'data': data, 'usage': {'prompt_tokens': 10}})
        user = body['messages'][-1]['content']
        title = next(t for t in self.triage if f'Заголовок: {t}\n' in user)
        triage = self.triage[title]
        if 'is_investment_signal' in body['response_format']['json_schema']['schema']['properties']:
            result = triage
        else:
            result = {'company': triage['company'], 'sector': 'Металлургия', 'summary': 'Компания строит объект.', 'amount_display': 'Не указано',
                      'stage': 'Анонс', 'relevance': 80, 'confidence': 70, 'regional_effect': 60, 'urgency': 60,
                      'recommendation': 'Связаться с компанией', 'rationale': 'Ранняя стадия.', 'next_action': 'Связаться с компанией'}
        return httpx.Response(200, json={'choices': [{'message': {'content': json.dumps(result, ensure_ascii=False)}}],
                                         'usage': {'prompt_tokens': 100, 'completion_tokens': 50}}, headers={'x-litellm-response-cost': '0'})


def news_api(database_url, room, focus):
    settings = LlmSettings(base_url='https://llm.test/v1', api_key='test', budget_usd=10, daily_budget_usd=10)
    return create_app(database_url, llm_transport=httpx.MockTransport(room.llm), fetch_transport=httpx.MockTransport(room.feed),
                      llm_settings=settings, worker=False, focus_transport=httpx.MockTransport(focus),
                      focus_settings=FocusSettings(api_key='test-key', auto_check=True))


def publish(api, room, *article):
    room.add(*article)
    api.post('/api/sources/oblgazeta/collect')
    result = api.post('/api/pipeline/process', json={'limit': 5}).json()
    doc = next(d for d in api.get('/api/documents').json() if d['url'] == article[0])
    return result, doc


def body(company, place, extra=''):
    return f'{company} начинает строительство нового производства в {place}. Инвестиции в завод составят 2 млрд рублей. {extra}'


def test_news_items_join_a_project_only_when_certain(database_url, monkeypatch):
    monkeypatch.setenv('NEWS_MERGE_STRICT', '1')
    room, focus = Newsroom(), Focus()
    inn = make_inn('000000709')
    with api_client(news_api(database_url, room, focus)) as api:
        _, first = publish(api, room, 'https://oblgazeta.ru/n1', 'Тестовый литейный завод построит цех в Ревде',
                           body('АО «Тестовый литейный завод»', 'Ревде'), 'АО «Тестовый литейный завод»', 'Ревда')
        assert first['stage'] == 'signal' and not focus.requests, 'no INN in the text, no Focus'
        card = first['candidateId']
        _, second = publish(api, room, 'https://oblgazeta.ru/n2', 'Тестовый литейный завод откроет склад в Серове',
                            body('АО «Тестовый литейный завод»', 'Серове', 'Склад и логистика.'), 'АО «Тестовый литейный завод»', 'Серов')
        assert second['stage'] == 'signal' and second['candidateId'] != card, 'another municipality: another project'
        assert card in second['reason']
        assert changes(api, second['candidateId'], 'possible_duplicate')[0]['toValue'] == card
        assert changes(api, card, 'possible_duplicate')[0]['toValue'] == second['candidateId']
        _, third = publish(api, room, 'https://oblgazeta.ru/n3', 'Тестовый литейный завод расширяет цех в Ревде',
                           body('Тестовый литейный завод', 'Ревде', 'Вторая очередь цеха.'), 'Тестовый литейный завод', 'Ревда')
        assert third['stage'] == 'merged' and third['candidateId'] == card and 'вероятное совпадение' in third['reason']
        assert changes(api, card, 'evidence')[0]['toValue'] == 'probable'

        # «Уральский завод» and «Уральский» are different names: no merge (the old key dropped the word «завод»).
        _, plant = publish(api, room, 'https://oblgazeta.ru/n4', 'Уральский завод построит цех в Ревде',
                           body('ООО «Уральский завод»', 'Ревде'), 'ООО «Уральский завод»', 'Ревда')
        _, short = publish(api, room, 'https://oblgazeta.ru/n5', 'Компания Уральский запускает производство в Ревде',
                           body('ООО «Уральский»', 'Ревде', 'Новая площадка.'), 'ООО «Уральский»', 'Ревда')
        assert plant['stage'] == short['stage'] == 'signal' and plant['candidateId'] != short['candidateId']

        # An INN in the text: matched by INN even under another spelling; only then Focus is asked.
        _, with_inn = publish(api, room, 'https://oblgazeta.ru/n6', 'Тестовые приводы строят завод в Ревде',
                              body('ООО «Тестовые приводы»', 'Ревде', f'ИНН {inn}.'), 'ООО «Тестовые приводы»', 'Ревда')
        assert with_inn['stage'] == 'signal' and set(focus.requests) == {inn}
        _, same_inn = publish(api, room, 'https://oblgazeta.ru/n7', 'Приводы-Урал расширяют завод в Ревде',
                              body('Тестовые приводы-Урал', 'Ревде', f'ИНН: {inn}.'), 'Тестовые приводы-Урал', 'Ревда')
        assert same_inn['stage'] == 'merged' and same_inn['candidateId'] == with_inn['candidateId']
        assert 'подтверждённое совпадение' in same_inn['reason']
        assert api.get(f'/api/candidates/{with_inn["candidateId"]}').json()['inn'] == inn
        assert changes(api, with_inn['candidateId'], 'inn')[0]['toValue'] == inn


def test_legacy_news_matching_by_name(database_url, monkeypatch):
    monkeypatch.setenv('NEWS_MERGE_STRICT', '0')
    room, focus = Newsroom(), Focus()
    with api_client(news_api(database_url, room, focus)) as api:
        _, first = publish(api, room, 'https://oblgazeta.ru/l1', 'Тестовый литейный завод построит цех в Ревде',
                           body('АО «Тестовый литейный завод»', 'Ревде'), 'АО «Тестовый литейный завод»', 'Ревда')
        _, second = publish(api, room, 'https://oblgazeta.ru/l2', 'Тестовый литейный завод откроет склад в Серове',
                            body('АО «Тестовый литейный завод»', 'Серове', 'Склад.'), 'АО «Тестовый литейный завод»', 'Серов')
        assert second['stage'] == 'merged' and second['candidateId'] == first['candidateId'], 'as before projects: by name only'
        # Another INN in a news item merged by name: the card keeps its INN, goes to review, Focus is not asked about the other one.
        inn, other = make_inn('000000911'), make_inn('000000912')
        _, third = publish(api, room, 'https://oblgazeta.ru/l3', 'Тестовые станки построят завод в Ревде',
                           body('ООО «Тестовые станки»', 'Ревде', f'ИНН {inn}.'), 'ООО «Тестовые станки»', 'Ревда')
        _, fourth = publish(api, room, 'https://oblgazeta.ru/l4', 'Тестовые станки расширят завод в Ревде',
                            body('ООО «Тестовые станки»', 'Ревде', f'ИНН {other}.'), 'ООО «Тестовые станки»', 'Ревда')
        card = api.get(f'/api/candidates/{third["candidateId"]}').json()
        assert fourth['candidateId'] == card['id'] and card['inn'] == inn and card['status'] == 'review'
        conflict = changes(api, card['id'], 'inn_conflict')[0]
        assert (conflict['fromValue'], conflict['toValue']) == (inn, other)
        assert set(focus.requests) == {inn}


def test_merged_cards_leave_export_and_linking(env):
    api, sessions, _ = env
    inn = make_inn('000000810')
    set_card(sessions, 'INV-0261', inn=inn)
    api.patch('/api/candidates/INV-0249', json={'status': 'approved'})
    assert api.post('/api/candidates/INV-0261/merge', json={'otherId': 'INV-0249'}).status_code == 200
    assert api.get('/api/candidates/INV-0261').json()['inn'] == inn
    exported = api.post('/api/exports').json()['csv']
    assert 'INV-0249' not in exported and 'INV-0254' in exported, 'a merged card is not exported'
    assert api.post('/api/candidates/INV-0261/merge', json={'otherId': 'INV-0246'}).status_code == 409, 'exported cards stay'
    push(sessions, 'rosseti', item('engineering_connection', 'Заявка', inn, 'Полевской'))
    link(api)
    assert {c['id'] for c in by_title(api)['Заявка']['candidates']} == {'INV-0261'}
    history = api.get('/api/candidates/INV-0249/history').json()
    assert history['mergedInto'] == 'INV-0261' and api.get('/api/candidates/INV-0249/related').status_code == 409


def test_old_cards_have_history_and_related(env):
    api, _, _ = env
    card = api.get('/api/candidates/INV-0254').json()
    assert card['project'] is None and card['mergedInto'] is None
    project = api.get('/api/candidates/INV-0254/history').json()
    assert project['organization'] is None and project['changes'] == [] and project['firstEvent']['kind'] in ('document', 'manual')
    assert len(project['timeline']) == len(card['evidence'])
    related = api.get('/api/candidates/INV-0254/related').json()
    assert related == {'organization': None, 'projects': [], 'nameMatches': [], 'events': [], 'organizationMatches': []}
    assert api.get('/api/candidates/INV-9999/history').status_code == 404
    assert api.patch('/api/candidates/INV-0254/project', json={'reason': 'нет изменений'}).status_code == 422
    assert api.patch('/api/candidates/INV-0254/project', json={'cadastralNumbers': ['не номер']}).status_code == 422
    saved = api.patch('/api/candidates/INV-0254/project', json={'projectType': 'Новый объект', 'objectName': 'Цех приводов',
                                                                'cadastralNumbers': ['66:58:0101001:15', '66:58:0101001:15']}).json()
    assert saved['project'] == {'projectType': 'Новый объект', 'objectName': 'Цех приводов', 'addresses': [],
                                'cadastralNumbers': ['66:58:0101001:15']}
    entry = changes(api, 'INV-0254', 'project')[0]
    assert entry['actor'] == 'analyst' and 'объект: Цех приводов' in entry['toValue']
    api.patch('/api/candidates/INV-0254', json={'owner': 'М. Орлова'})
    owner = changes(api, 'INV-0254', 'owner')[0]
    assert (owner['fromValue'], owner['toValue'], owner['actor']) == ('И. Титов', 'М. Орлова', 'analyst')


def test_migration_backfills_organisations(database_url):
    """A database at migration 009 with events and a card: 010 builds organisations, confirmed identifiers and links
    events to them, and leaves stored cards as they were."""
    from sqlalchemy import create_engine, text
    from app.database import ROOT, initialize
    engine = create_engine(database_url)
    inn, twice, other = make_inn('000001013'), make_inn('000001014'), make_inn('000001015')
    card = {**json.loads((ROOT / 'seed/candidates.json').read_text())[0], 'id': 'INV-1001', 'origin': 'ai', 'inn': inn}
    rows = [('e1', inn, 'emp-1', 'ООО «Тестовый завод»'), ('e2', inn, 'emp-1', 'Тестовый завод'), ('e3', twice, 'emp-2', None),
            ('e4', other, 'emp-2', 'ООО «Другой»')]
    with engine.begin() as connection:
        connection.execute(text('CREATE TABLE schema_versions (version TEXT PRIMARY KEY)'))
        for migration in sorted((ROOT / 'migrations').glob('00[1-9]_*.sql')):
            for statement in migration.read_text().split(';'):
                if statement.strip():
                    connection.execute(text(statement))
            connection.execute(text('INSERT INTO schema_versions VALUES (:v)'), {'v': migration.name})
        connection.execute(text("INSERT INTO event_types (code, title, category, polarity, link_policy) "
                                "VALUES ('other', 'Прочее', 'other', 'neutral', 'company')"))
        for key, event_inn, employer, name in rows:
            connection.execute(text("INSERT INTO source_events (source_id, dedup_key, event_type, title, inn, source_company_id, company_name, "
                                    "raw, content_hash) VALUES ('trudvsem', :key, 'other', 'Событие', :inn, :employer, :name, '{}', 'h')"),
                               {'key': key, 'inn': event_inn, 'employer': employer, 'name': name})
        connection.execute(text('INSERT INTO candidates (number, payload) VALUES (1001, CAST(:p AS jsonb))'), {'p': json.dumps(card)})
    initialize(engine)
    with engine.connect() as connection:
        orgs = {row.inn: row for row in connection.execute(text('SELECT id, inn, name FROM organizations'))}
        identifiers = {(row.scheme, row.value): (row.organization_id, row.verified)
                       for row in connection.execute(text('SELECT * FROM organization_identifiers'))}
        unlinked = connection.execute(text('SELECT count(*) FROM source_events WHERE organization_id IS NULL')).scalar()
        names = set(connection.execute(text('SELECT name FROM organization_names WHERE organization_id = :id'), {'id': orgs[inn].id}).scalars())
        stored = connection.execute(text('SELECT payload FROM candidates WHERE number = 1001')).scalar()
    engine.dispose()
    assert set(orgs) == {inn, twice, other} and orgs[twice].name == f'ИНН {twice}'
    assert identifiers == {('trudvsem', 'emp-1'): (orgs[inn].id, True), ('trudvsem', 'emp-2'): (orgs[min(twice, other)].id, False)}, \
        'an employer id seen with two INNs is kept, but not trusted'
    assert unlinked == 0 and names == {'ООО «Тестовый завод»', 'Тестовый завод', card['company']}
    assert stored == card


# --- review fixes: decisions that must survive source updates, sites within a town, identities that lose trust ---

def evidence_ids(api, card_id):
    return {e.get('eventId') for e in api.get(f'/api/candidates/{card_id}').json()['evidence']}


def test_merge_survives_source_updates(env):
    """The merge is the analyst's decision about the events too: new versions of moved events stay in the merged project,
    and the moved site keeps matching events there."""
    api, sessions, _ = env
    inn = make_inn('000001101')
    push(sessions, 'egrz-test', item('construction_permit', 'Цех в Ревде', inn, 'Ревда'))
    push(sessions, 'rosseti', item('engineering_connection', 'Сети в Ревде', inn, 'Ревда'))
    push(sessions, 'torgi-test', item('land_lot_awarded', 'Участок в Серове', inn, 'Серов', address='ул. Ленина, д. 1'))
    push(sessions, 'rosseti', item('engineering_connection', 'Сети в Серове', inn, 'Серов'))
    link(api)
    found = by_title(api)
    revda, serov = found['Цех в Ревде']['candidates'][0]['id'], found['Участок в Серове']['candidates'][0]['id']
    assert revda != serov
    assert api.post(f'/api/candidates/{revda}/merge', json={'otherId': serov, 'reason': 'Один проект: площадка в Серове'}).status_code == 200
    links = api.get(f'/api/events/{found["Сети в Серове"]["id"]}').json()['links']
    assert [(l['id'], l['linkedBy']) for l in links] == [(revda, 'analyst')]
    assert 'Серов, ул. Ленина, д. 1' in api.get(f'/api/candidates/{revda}').json()['project']['addresses']

    push(sessions, 'rosseti', item('engineering_connection', 'Сети в Серове', inn, 'Серов', value=Decimal(1)))
    push(sessions, 'torgi-test', item('land_lot_awarded', 'Участок в Серове', inn, 'Серов', address='ул. Ленина, д. 1', value=Decimal(4)))
    link(api)
    found = by_title(api)
    for title in ('Сети в Серове', 'Участок в Серове'):
        assert found[title]['processingStatus'] == 'linked' and found[title]['candidates'] == [{'id': revda, 'confidence': 'confirmed'}]
    assert {found['Сети в Серове']['id'], found['Участок в Серове']['id']} <= evidence_ids(api, revda)
    assert [c['id'] for c in cards_of(api, inn)] == [revda], 'the rules do not open the Серов card again'
    # A new event on the moved site joins the merged project by its address.
    push(sessions, 'rosseti', item('engineering_capacity_increase', 'Мощность на участке', inn, 'Серов', address='улица Ленина, 1'))
    link(api)
    joined = by_title(api)['Мощность на участке']
    assert joined['candidates'] == [{'id': revda, 'confidence': 'confirmed'}]
    assert 'адрес' in api.get(f'/api/events/{joined["id"]}').json()['links'][0]['reason']


def test_same_street_in_another_town_is_another_site(env):
    api, sessions, _ = env
    inn = make_inn('000001102')
    push(sessions, 'egrz-test', item('construction_permit', 'Цех в Екатеринбурге', inn, 'Екатеринбург', address='ул. Ленина, д. 1'))
    push(sessions, 'rosseti', item('engineering_connection', 'Сети в Екатеринбурге', inn, 'Екатеринбург'))
    link(api)
    card = cards_of(api, inn)[0]
    assert card['project']['addresses'] == ['Екатеринбург, ул. Ленина, д. 1'], 'the address is kept with its municipality'
    push(sessions, 'torgi-test', item('land_lot_awarded', 'Участок в Первоуральске', inn, 'Первоуральск', address='улица Ленина, 1'),
         item('land_lot_awarded', 'Участок у цеха', inn, 'Екатеринбург', address='улица Ленина, 1'))
    link(api)
    found = by_title(api)
    assert found['Участок в Первоуральске']['processingStatus'] == 'review'
    assert found['Участок в Первоуральске']['candidates'] == [{'id': card['id'], 'confidence': 'manual_review'}], 'another town, not the site'
    assert found['Участок у цеха']['candidates'] == [{'id': card['id'], 'confidence': 'confirmed'}]
    assert 'адрес' in api.get(f'/api/events/{found["Участок у цеха"]["id"]}').json()['links'][0]['reason']


def test_analyst_decision_takes_the_event_off_rule_cards(env):
    api, sessions, _ = env
    inn = make_inn('000001103')
    set_card(sessions, 'INV-0254', inn=inn, city='Ревда')
    set_card(sessions, 'INV-0258', inn=inn, city='Серов')
    push(sessions, 'rosseti', item('engineering_connection', 'Заявка в Ревде', inn, 'Ревда'), item('construction_permit', 'Разрешение в Ревде', inn, 'Ревда'))
    link(api)
    found = by_title(api)
    request, permit = found['Заявка в Ревде']['id'], found['Разрешение в Ревде']['id']
    assert found['Заявка в Ревде']['candidates'] == [{'id': 'INV-0254', 'confidence': 'probable'}]
    assert api.post(f'/api/events/{request}/link', json={'candidateId': 'INV-0258', 'reason': 'Это проект в Серове'}).status_code == 200
    assert by_title(api)['Заявка в Ревде']['candidates'] == [{'id': 'INV-0258', 'confidence': 'confirmed'}], 'moved, not added'
    assert request not in evidence_ids(api, 'INV-0254')
    unlinked = changes(api, 'INV-0254', 'event_unlinked')[0]
    assert (unlinked['fromValue'], unlinked['actor'], unlinked['eventId']) == ('probable', 'analyst', request) and 'INV-0258' in unlinked['reason']
    # A new project from an event the rules put elsewhere: the event leaves that card.
    created = api.post(f'/api/events/{permit}/review', json={'action': 'new_card', 'reason': 'Второй цех'}).json()
    assert [(l['linkedBy'], l['confidence']) for l in created['links']] == [('analyst', 'confirmed')]
    assert created['links'][0]['id'] not in ('INV-0254', 'INV-0258') and permit not in evidence_ids(api, 'INV-0254')


def test_detached_event_stays_in_review_until_another_card(env):
    """The veto is about one card: a new version of a detached event stays in review instead of waiting forever, and
    once the company has another card there the event is offered to it."""
    api, sessions, _ = env
    inn = make_inn('000001104')
    push(sessions, 'egrz-test', item('construction_permit', 'Разрешение на цех', inn, 'Ревда'))
    push(sessions, 'rosseti', item('engineering_connection', 'Заявка на 2 МВт', inn, 'Ревда'))
    link(api)
    found = by_title(api)
    card, request = found['Разрешение на цех']['candidates'][0]['id'], found['Заявка на 2 МВт']['id']
    assert api.delete(f'/api/events/{request}/link/{card}', params={'reason': 'Соседний цех'}).status_code == 200
    push(sessions, 'rosseti', item('engineering_connection', 'Заявка на 2 МВт', inn, 'Ревда', value=Decimal(2)))
    link(api)
    detached = by_title(api)['Заявка на 2 МВт']
    assert detached['processingStatus'] == 'review' and detached['candidates'] == []
    assert 'Отделено аналитиком' in detached['processingReason']
    assert link(api)['woken'] == 0, 'no other card: nothing to wake it for'
    # The analyst opens the company's second project in Ревда from another event.
    push(sessions, 'torgi-test', item('land_lot_awarded', 'Участок под второй цех', inn, 'Ревда'))
    link(api)
    second = api.post(f'/api/events/{by_title(api)["Участок под второй цех"]["id"]}/review', json={'action': 'new_card'}).json()['links'][0]['id']
    assert link(api)['woken'] == 1
    assert by_title(api)['Заявка на 2 МВт']['candidates'] == [{'id': second, 'confidence': 'probable'}], 'never back to the vetoed card'



def test_card_without_inn_offers_same_name_companies(env):
    """A news card has no INN: companies from the sources with the same name are offered, never linked by name. The
    analyst's pick ties the card to the company, and its waiting events join the project by the usual rules."""
    api, sessions, _ = env
    inn, other = make_inn('000001201'), make_inn('000001202')
    push(sessions, 'rosseti', item('engineering_connection', 'Заявка на 3 МВт', inn, 'Ревда'))
    push(sessions, 'rosseti', item('engineering_connection', 'Заявка соседа', other, 'Ревда', company='ООО «Тестовый завод-2»'))
    link(api)
    assert by_title(api)['Заявка на 3 МВт']['processingStatus'] == 'waiting'
    set_card(sessions, 'INV-0254', company='Тестовый завод')
    offered = api.get('/api/candidates/INV-0254/related').json()['organizationMatches']
    assert [(o['inn'], o['projects'], o['events']) for o in offered] == [(inn, 0, 1)]
    assert offered[0]['lastEventDate'] == (TODAY - timedelta(days=5)).isoformat()
    assert by_title(api)['Заявка на 3 МВт']['candidates'] == [], 'a name match alone links nothing'
    assert api.patch('/api/candidates/INV-0254/project', json={'inn': inn, 'reason': 'Совпало название'}).status_code == 200
    assert link(api)['woken'] == 1
    assert by_title(api)['Заявка на 3 МВт']['candidates'] == [{'id': 'INV-0254', 'confidence': 'confirmed'}]
    related = api.get('/api/candidates/INV-0254/related').json()
    assert related['organization']['inn'] == inn and related['organizationMatches'] == []
    listed = api.get('/api/organizations', params={'withProjects': 'true'}).json()
    assert inn in {o['inn'] for o in listed['items']} and other not in {o['inn'] for o in listed['items']}
    assert all(o['projects'] > 0 for o in listed['items']) and listed['total'] == len(listed['items'])
    company = next(o for o in listed['items'] if o['inn'] == inn)
    detail = api.get(f"/api/organizations/{company['id']}").json()
    assert [(p['id'], p['signal']) for p in detail['projects']] == [('INV-0254', api.get('/api/candidates/INV-0254').json()['signal'])]
    assert api.get(f"/api/organizations/{company['id']}/events", params={'vacancies': 'false'}).json()['total'] == 1


def test_identifier_that_lost_trust_releases_events(env):
    """An employer id came with a second INN: events known only by it lose the organisation, rule links by it go, and
    they no longer count for a new project of that organisation."""
    api, sessions, _ = env
    a, b = make_inn('000001105'), make_inn('000001106')
    set_card(sessions, 'INV-0254', inn=a, city='Ревда')
    push(sessions, 'trudvsem', item('vacancy_opened', 'Вакансия A', a, 'Ревда', source_company_id='emp-5'))
    link(api)
    key = {'employerKey': 'trudvsem:emp-5'}
    push(sessions, 'hiring-signals', item('vacancy_mass_hiring', 'Найм emp-5', None, 'Ревда', raw=key),
         item('vacancy_growth', 'Найм emp-5 в Серове', None, 'Серов', raw=key))
    link(api)
    hiring = by_title(api)['Найм emp-5']
    assert hiring['candidates'] == [{'id': 'INV-0254', 'confidence': 'confirmed'}] and hiring['id'] in evidence_ids(api, 'INV-0254')
    push(sessions, 'trudvsem', item('vacancy_opened', 'Вакансия B', b, 'Ревда', source_company_id='emp-5', company='ООО «Другой завод»'))
    link(api)
    link(api)
    found = by_title(api)
    for title in ('Найм emp-5', 'Найм emp-5 в Серове'):
        assert found[title]['processingStatus'] == 'review' and found[title]['candidates'] == []
        assert 'известен только по ID' in found[title]['processingReason']
    assert hiring['id'] not in evidence_ids(api, 'INV-0254')
    assert changes(api, 'INV-0254', 'event_unlinked')[0]['eventId'] == hiring['id']
    # A permit of A in Серов alone is one category: the released hiring signal does not make it a project.
    push(sessions, 'egrz-test', item('construction_permit', 'Разрешение A в Серове', a, 'Серов'))
    link(api)
    assert [c['city'] for c in cards_of(api, a)] == ['Ревда']
    assert by_title(api)['Найм emp-5 в Серове']['candidates'] == []


def test_same_organisation_link_rechecks_the_employer_events(env):
    api, sessions, _ = env
    inn = make_inn('000001107')
    set_card(sessions, 'INV-0254', inn=inn, company=COMPANY, city='Ревда')
    key = {'employerKey': 'trudvsem:emp-77'}
    push(sessions, 'hiring-signals', item('vacancy_mass_hiring', 'Найм 1', None, 'Ревда', raw=key), item('vacancy_growth', 'Найм 2', None, 'Ревда', raw=key))
    link(api)
    first = by_title(api)['Найм 1']['id']
    linked = api.post(f'/api/events/{first}/link', json={'candidateId': 'INV-0254', 'sameOrganization': True})
    assert linked.status_code == 200
    link(api)
    assert by_title(api)['Найм 2']['candidates'] == [{'id': 'INV-0254', 'confidence': 'confirmed'}]
    assert by_title(api)['Найм 1']['processingStatus'] == 'linked'


def test_stage_changes_are_the_card_own(env):
    api, sessions, _ = env
    inn = make_inn('000001108')
    set_card(sessions, 'INV-0254', inn=inn, city='Ревда')
    set_card(sessions, 'INV-0258', inn=inn, city='Серов')
    api.patch('/api/candidates/INV-0254/project', json={'stage': 'Строительство', 'reason': 'Получено разрешение'})
    api.patch('/api/candidates/INV-0258/project', json={'stage': 'Подготовка', 'reason': 'Подобран участок в Серове'})
    assert api.post('/api/candidates/INV-0254/merge', json={'otherId': 'INV-0258'}).status_code == 200
    project = api.get('/api/candidates/INV-0254/history').json()
    assert [(c['cardId'], c['toValue'], c['reason']) for c in project['stageChanges']] == [('INV-0254', 'Строительство', 'Получено разрешение')]
    assert ('INV-0258', 'Подготовка') in {(c['cardId'], c['toValue']) for c in project['changes'] if c['action'] == 'stage'}, 'still in the journal'


class FocusClientStub:
    """Stands in for FocusClient itself (not its transport), so the linker's own INN guard is what is tested."""
    settings = type('Settings', (), {'configured': True})()

    def __init__(self):
        self.calls = []

    def check(self, inn):
        self.calls.append(inn)
        return {'inn': inn}


def test_focus_is_never_asked_without_an_inn(env, monkeypatch):
    from app.database import CandidateRecord
    from app.linking import Linker
    api, sessions, focus = env
    monkeypatch.setenv('FOCUS_AUTO_CHECK_EVENTS', '1')
    inn = make_inn('000001109')
    stub = FocusClientStub()
    with sessions() as db:
        record = db.get(CandidateRecord, 254)
        linker = Linker(db, focus=stub)
        linker.check_focus(record)
        assert stub.calls == [] and not record.payload.get('risk'), 'a card without an INN is never checked'
        record.payload = {**record.payload, 'inn': inn}
        linker.check_focus(record)
        assert stub.calls == [inn] and record.payload['risk'] == {'inn': inn}, 'the control case: with an INN it is'
        db.rollback()
    # A project the analyst opens from an event with an INN is checked like any event card.
    other = make_inn('000001110')
    push(sessions, 'rosseti', item('engineering_connection', 'Заявка', other, 'Ревда'))
    link(api)
    assert api.post(f'/api/events/{by_title(api)["Заявка"]["id"]}/review', json={'action': 'new_card'}).status_code == 200
    assert set(focus.requests) == {other}


def test_object_name_and_unknown_municipality(env):
    """Several projects of a company in one town: the object name in the event picks one (probable). A card without a
    municipality and an event with one: only the INN matched, the analyst decides."""
    api, sessions, _ = env
    inn, other = make_inn('000001111'), make_inn('000001112')
    set_card(sessions, 'INV-0254', inn=inn, city='Ревда', project={'objectName': 'Склад готовой продукции'})
    set_card(sessions, 'INV-0249', inn=inn, city='Ревда', project={'objectName': 'Литейный цех'})
    set_card(sessions, 'INV-0261', inn=other, city='Свердловская область')
    push(sessions, 'egrz-test', item('construction_permit', 'Разрешение на строительство: Литейный цех', inn, 'Ревда'),
         item('construction_permit', 'Разрешение на реконструкцию', inn, 'Ревда'),
         item('construction_permit', 'Разрешение в Серове', other, 'Серов'))
    link(api)
    found = by_title(api)
    assert found['Разрешение на строительство: Литейный цех']['candidates'] == [{'id': 'INV-0249', 'confidence': 'probable'}]
    assert sorted(c['id'] for c in found['Разрешение на реконструкцию']['candidates']) == ['INV-0249', 'INV-0254']
    assert found['Разрешение на реконструкцию']['processingStatus'] == 'review'
    assert found['Разрешение в Серове']['candidates'] == [{'id': 'INV-0261', 'confidence': 'manual_review'}]
    assert 'Совпал только ИНН' in found['Разрешение в Серове']['processingReason']


def test_analyst_sets_the_municipality(env):
    api, sessions, _ = env
    inn = make_inn('000001113')
    news = [{'source': f'E1.ru · Новость {n}', 'date': '1 дек', 'excerpt': f'Новость {n}', 'highlights': [], 'url': f'https://e1.ru/{n}',
             'kind': 'document'} for n in (1, 2)]
    set_card(sessions, 'INV-0261', inn=inn, city='Свердловская область', evidence=news)
    assert api.patch('/api/candidates/INV-0261/project', json={'city': 'Тюмень'}).status_code == 409
    saved = api.patch('/api/candidates/INV-0261/project', json={'city': 'серов', 'reason': 'Площадка в Серове'}).json()
    assert saved['city'] == 'Серов' and saved['location']['precision'] == 'municipality'
    entry = changes(api, 'INV-0261', 'city')[0]
    assert (entry['fromValue'], entry['toValue'], entry['reason'], entry['title']) == ('Свердловская область', 'Серов', 'Площадка в Серове', 'Муниципалитет')
    push(sessions, 'rosseti', item('engineering_connection', 'Заявка в Серове', inn, 'Серов'))
    link(api)
    assert by_title(api)['Заявка в Серове']['candidates'] == [{'id': 'INV-0261', 'confidence': 'confirmed'}]
    # A project split off by its news gets the municipality the analyst gives, not the original card's.
    split = api.post('/api/candidates/INV-0261/split', json={'evidenceUrls': ['https://e1.ru/2'], 'city': 'Ирбит'})
    assert split.status_code == 200 and split.json()['target']['city'] == 'Ирбит'
    assert api.post('/api/candidates/INV-0261/split', json={'evidenceUrls': ['https://e1.ru/1'], 'targetId': 'INV-0258',
                                                            'city': 'Ирбит'}).status_code == 409
    assert api.patch('/api/candidates/INV-0261/project', json={'city': ''}).json()['city'] == 'Не указан'


def test_news_with_an_inn_never_takes_a_card_by_name(database_url, monkeypatch):
    monkeypatch.setenv('NEWS_MERGE_STRICT', '1')
    room, focus = Newsroom(), Focus()
    inn = make_inn('000001114')
    with api_client(news_api(database_url, room, focus)) as api:
        _, first = publish(api, room, 'https://oblgazeta.ru/i1', 'Тестовый литейный завод построит цех в Ревде',
                           body('АО «Тестовый литейный завод»', 'Ревде'), 'АО «Тестовый литейный завод»', 'Ревда')
        _, second = publish(api, room, 'https://oblgazeta.ru/i2', 'Тестовый литейный завод купит оборудование',
                            body('ООО «Тестовый литейный завод»', 'Ревде', f'ИНН {inn}.'), 'ООО «Тестовый литейный завод»', 'Ревда')
        assert second['stage'] == 'signal' and second['candidateId'] != first['candidateId'], 'a name match does not give the card an INN'
        assert api.get(f'/api/candidates/{first["candidateId"]}').json()['inn'] is None
        assert api.get(f'/api/candidates/{second["candidateId"]}').json()['inn'] == inn
        assert changes(api, first['candidateId'], 'possible_duplicate')[0]['toValue'] == second['candidateId']
        assert changes(api, first['candidateId'], 'inn') == []


def test_news_without_a_known_municipality_joins_the_only_card(database_url, monkeypatch):
    """«Свердловская область» or an empty answer is no place, as for events: no duplicate cards and scoring calls."""
    monkeypatch.setenv('NEWS_MERGE_STRICT', '1')
    room, focus = Newsroom(), Focus()
    with api_client(news_api(database_url, room, focus)) as api:
        _, first = publish(api, room, 'https://oblgazeta.ru/r1', 'Тестовый литейный завод построит цех в Екатеринбурге',
                           body('АО «Тестовый литейный завод»', 'Екатеринбурге'), 'АО «Тестовый литейный завод»', 'Екатеринбург')
        _, region = publish(api, room, 'https://oblgazeta.ru/r2', 'Тестовый литейный завод вложит 2 млрд в новый цех',
                            body('АО «Тестовый литейный завод»', 'Свердловской области'), 'АО «Тестовый литейный завод»', 'Свердловская область')
        _, empty = publish(api, room, 'https://oblgazeta.ru/r3', 'Тестовый литейный завод наращивает выпуск',
                           body('АО «Тестовый литейный завод»', 'регионе'), 'АО «Тестовый литейный завод»', '')
        for doc in (region, empty):
            assert doc['stage'] == 'merged' and doc['candidateId'] == first['candidateId']
            assert 'муниципалитет в публикации не указан' in doc['reason']


def test_migration_keeps_ids_with_two_inns_untrusted(database_url):
    """Events stored before 010 were processed already: an employer id seen with two INNs stays untrusted, so an event
    without an INN is not matched to whichever INN comes first after the migration."""
    from sqlalchemy import create_engine, text
    from app.database import ROOT, initialize
    engine = create_engine(database_url)
    a, b = make_inn('000001115'), make_inn('000001116')
    with engine.begin() as connection:
        connection.execute(text('CREATE TABLE schema_versions (version TEXT PRIMARY KEY)'))
        for migration in sorted((ROOT / 'migrations').glob('00[1-9]_*.sql')):
            for statement in migration.read_text().split(';'):
                if statement.strip():
                    connection.execute(text(statement))
            connection.execute(text('INSERT INTO schema_versions VALUES (:v)'), {'v': migration.name})
        connection.execute(text("INSERT INTO event_types (code, title, category, polarity, link_policy) "
                                "VALUES ('other', 'Прочее', 'other', 'neutral', 'company')"))
        for key, inn in (('k1', a), ('k2', b)):
            connection.execute(text("INSERT INTO source_events (source_id, dedup_key, event_type, title, inn, source_company_id, raw, "
                                    "content_hash, processing_status) VALUES ('rosseti', :key, 'other', 'Заявка', :inn, 'emp-7', '{}', 'h', 'linked')"),
                               {'key': key, 'inn': inn})
    initialize(engine)
    engine.dispose()
    with api_client(create_app(database_url, worker=False, llm_settings=LlmSettings())) as api:
        sessions = api.app.state.sessions
        add_source(sessions, 'rosseti', kind='import', name='Россети Урал')
        push(sessions, 'rosseti', item('engineering_connection', 'Заявка B', b, 'Ревда', source_company_id='emp-7'))
        link(api)
        push(sessions, 'rosseti', item('construction_permit', 'Разрешение без ИНН', None, 'Ревда', source_company_id='emp-7'))
        link(api)
        permit = by_title(api)['Разрешение без ИНН']
        assert permit['processingStatus'] == 'review' and permit['candidates'] == [] and 'известен только по ID' in permit['processingReason']
        assert cards_of(api, b) == [], 'no card for B by an ambiguous id'
        org = api.get('/api/organizations', params={'inn': min(a, b)}).json()['items'][0]
        assert [(i['scheme'], i['value'], i['verified']) for i in api.get(f'/api/organizations/{org["id"]}').json()['identifiers']] \
            == [('rosseti', 'emp-7', False)]
