from sqlalchemy import text

from app.database import make_engine
from app.main import create_app
from conftest import api_client
from test_api import INPUT


def test_upgrade_removes_demo_cards_and_keeps_real_project_data(client):
    api, database_url = client
    old_ids = {card['id'] for card in api.get('/api/candidates').json()}
    assert len(old_ids) == 6

    kept, absorbed, reopened = [
        api.post('/api/candidates', json={**INPUT, 'company': f'ООО «Тестовый проект {index}»'}).json()['id']
        for index in range(3)
    ]
    for target, source in [('INV-0261', absorbed), ('INV-0258', 'INV-0261'), (kept, 'INV-0258'), ('INV-0241', reopened)]:
        assert api.post(f'/api/candidates/{target}/merge', json={'otherId': source}).status_code == 200

    engine = make_engine(database_url)
    try:
        # Cover an explicit demo outside the original seed IDs and an unmarked card within them.
        with engine.begin() as connection:
            connection.execute(text("DELETE FROM schema_versions WHERE version = '015_drop_demo_cards.sql'"))
            connection.execute(text("INSERT INTO candidates (number, payload) SELECT 900, "
                                    "jsonb_set(payload, '{id}', to_jsonb('INV-0900'::text)) FROM candidates WHERE number = 249"))
            connection.execute(text("UPDATE candidates SET payload = payload - 'origin' WHERE number = 249"))
            connection.execute(text("UPDATE candidates SET payload = jsonb_set(payload, '{origin}', to_jsonb('manual'::text)) "
                                    'WHERE number = 254'))
            connection.execute(text("INSERT INTO documents (source_id, url, title, body, stage, candidate_number) "
                                    "VALUES ('oblgazeta', 'https://example.test/1', 'Тест', 'Текст', 'merged', 241)"))
            event_ids = connection.execute(text(
                'INSERT INTO source_events (source_id, dedup_key, event_type, title, raw, content_hash, processing_status) '
                "VALUES ('egrz', 'demo-only', 'construction_permit', 'Тест 1', '{}', 'first', 'linked'), "
                "('egrz', 'also-real', 'construction_permit', 'Тест 2', '{}', 'second', 'linked') RETURNING id"
            )).scalars().all()
            connection.execute(text(
                'INSERT INTO candidate_events (candidate_number, event_id, confidence, linked_by) '
                "VALUES (241, :first, 'confirmed', 'rule'), (241, :second, 'confirmed', 'rule'), "
                "(254, :second, 'confirmed', 'rule')"
            ), {'first': event_ids[0], 'second': event_ids[1]})

        surviving_ids = {'INV-0249', 'INV-0254'}
        for _ in range(2):
            with api_client(create_app(database_url, worker=False)) as upgraded:
                assert all(upgraded.get(f'/api/candidates/{card_id}').status_code == 404
                           for card_id in (old_ids - surviving_ids) | {'INV-0900'})
                assert upgraded.get(f'/api/candidates/{absorbed}').json()['mergedInto'] == kept
                assert {card['id'] for card in upgraded.get('/api/candidates').json()} == {kept, reopened} | surviving_ids
                assert upgraded.get(f'/api/candidates/{reopened}/history').status_code == 200
                assert upgraded.get('/api/analytics').json()['confirmationRate'] == '41%'
        with engine.connect() as connection:
            assert connection.execute(text("SELECT candidate_number FROM documents WHERE url = 'https://example.test/1'")).one() == (None,)
            assert dict(connection.execute(text('SELECT dedup_key, processing_status FROM source_events')).all()) == {
                'demo-only': 'new', 'also-real': 'linked',
            }
    finally:
        engine.dispose()
