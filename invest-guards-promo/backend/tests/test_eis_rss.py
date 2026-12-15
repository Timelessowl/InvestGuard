from datetime import date

import httpx
import pytest

from app.sources import SourceAccessDenied, SourceError, SourceRateLimited
from app.sources.eis_rss import EisRssAdapter, FEED, parse_feed, SourceDataError


def feed(law, numbers, stamp='15.12.2026'):
    items = ''.join(f"""<item><link>https://zakupki.gov.ru/{law}/info?regNumber={n:011}</link>
    <description>Найденный результат: &lt;strong&gt;Наименование объекта закупки:&lt;/strong&gt;
    Строительство цеха Размещение выполняется по: {law}-ФЗ
    Наименование Заказчика: ООО «Тестовый завод» Начальная цена контракта: 1000000.00
    Размещено: {stamp}</description></item>""" for n in numbers)
    return (f'<rss><channel><link>/results.html?customerPlace=66000000000&amp;customerPlaceCodes=66000000000'
            f'</link>{items}</channel></rss>').encode()


def test_context():
    for law in ('44', '223'):
        event, = parse_feed(feed(law, [1, 1])).events
        assert event.external_id == f'{law}:notice:00000000001'
        assert event.event_type == 'eis_context' and event.inn is None
        assert str(event.event_date) == '2026-12-15'


def test_public_feed(monkeypatch):
    monkeypatch.delenv('EIS_TOKEN', raising=False)

    def respond(request):
        assert str(request.url).split('?')[0] == FEED and 'individualPerson_token' not in request.headers
        q = request.url.params
        assert q['customerPlace'] == q['customerPlaceCodes'] == '66000000000'
        assert q['publishDateFrom'] == q['publishDateTo']
        law = '44' if 'fz44' in q else '223'
        return httpx.Response(200, content=feed(law, [1], q['publishDateFrom']))

    with httpx.Client(transport=httpx.MockTransport(respond)) as http:
        adapter = EisRssAdapter({}, http)
        batches = list(adapter.fetch(None))
        assert len([e for batch in batches for e in batch.events]) == 4
        assert len(list(adapter.fetch(batches[-1].cursor))) == 3
    for data in [b'<html/>', feed('44', [1]).replace(b'66000000000', b'77000000000')]:
        with pytest.raises(SourceDataError):
            parse_feed(data)


def test_ranges():
    adapter = EisRssAdapter({}, None)
    calls = []

    def respond(url, params, **kwargs):
        calls.append(params)
        numbers = range(200)
        if 'priceToGeneral' in params:
            numbers = [0, 200]
        if 'priceFromGeneral' in params:
            numbers = [200, 201]
        return httpx.Response(200, content=feed('44', numbers))

    adapter.request = respond
    batches = list(adapter.collect_day('44', date(2026, 12, 15)))
    assert len(calls) == 3 and all(q['pageNumber'] == '1' for q in calls)
    assert sum(len(b.events) for b in batches) == 202
    assert calls[1]['priceToGeneral'] == calls[2]['priceFromGeneral'] == '1000000'


def test_saturated_range():
    adapter = EisRssAdapter({}, None)
    adapter.request = lambda *a, **kw: httpx.Response(200, content=feed('44', range(200)))
    with pytest.raises(SourceDataError):
        list(adapter.collect_day('44', date(2026, 12, 15)))


@pytest.mark.parametrize('title', [
    'Поставка бумаги', 'Техническое обслуживание станков', 'Текущий ремонт цеха',
    'Поставка канцелярских товаров для завода', 'Поставка оборудования для школы',
])
def test_unrelated_notices(title):
    data = feed('44', [1]).replace('Строительство цеха'.encode(), title.encode())
    assert not parse_feed(data).events


def test_repeated_sync_and_context(database_url):
    from app.linking import link_pending_events
    from conftest import api_client
    from test_source_runner import make_api, run, source

    def respond(request):
        q = request.url.params
        law = '44' if 'fz44' in q else '223'
        return httpx.Response(200, content=feed(law, [1, 1], q['publishDateFrom']))

    with api_client(make_api(database_url, respond)) as api:
        info = source(api, 'eis_rss')
        assert info['connection'] == 'ready' and info['produces'] == 'events'
        for _ in range(2):
            assert run(api, 'eis_rss')['status'] == 'ok'
        link_pending_events(api.app.state.sessions)
        page = api.get('/api/events?source=eis_rss').json()
        assert page['total'] == 2
        assert {e['externalId'] for e in page['items']} == {'44:notice:00000000001', '223:notice:00000000001'}
        assert all(e['processingStatus'] == 'context' for e in page['items'])


@pytest.mark.parametrize('status, error, attempts', [
    (302, SourceDataError, 1),
    (403, SourceAccessDenied, 1),
    (429, SourceRateLimited, 2),
    (500, SourceError, 2),
])
def test_feed_errors(monkeypatch, status, error, attempts):
    monkeypatch.setenv('SOURCE_RETRY_ATTEMPTS', '2')
    monkeypatch.setattr('app.sources.base.pause', lambda seconds: None)
    calls = []

    def respond(request):
        calls.append(request.url)
        return httpx.Response(status, headers={'Location': 'https://example.invalid/'})

    with httpx.Client(transport=httpx.MockTransport(respond), follow_redirects=True) as http:
        with pytest.raises(error) as failure:
            EisRssAdapter({}, http).check()
    assert type(failure.value) is error
    assert len(calls) == attempts
    assert all(url.host == 'zakupki.gov.ru' for url in calls)
