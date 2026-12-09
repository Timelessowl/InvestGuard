"""Migration 015 removes demo cards of the first start from working data."""
from pathlib import Path

from sqlalchemy import create_engine, text

from test_api import INPUT

MIGRATION = Path(__file__).resolve().parents[1] / 'migrations/015_drop_demo_cards.sql'
DEMO = ['INV-0241', 'INV-0246', 'INV-0249', 'INV-0254', 'INV-0258', 'INV-0261']


def run_migration(database_url):
    engine = create_engine(database_url)
    with engine.begin() as connection:
        for statement in MIGRATION.read_text().split(';'):
            if statement.strip():
                connection.execute(text(statement))
    engine.dispose()


def test_demo_cards_removed_merge_targets_kept(client):
    api, database_url = client
    assert all(api.get('/api/candidates/' + card).status_code == 200 for card in DEMO)
    real = api.post('/api/candidates', json=INPUT).json()['id']
    other = api.post('/api/candidates', json={**INPUT, 'company': 'ООО «Тестовый завод — 2»'}).json()['id']
    # A demo card merged into a real one goes; a demo card that a real one was merged into stays.
    assert api.post(f'/api/candidates/{real}/merge', json={'otherId': 'INV-0249'}).status_code == 200
    assert api.post('/api/candidates/INV-0261/merge', json={'otherId': other}).status_code == 200

    run_migration(database_url)

    gone = [card for card in DEMO if api.get('/api/candidates/' + card).status_code == 404]
    assert gone == ['INV-0241', 'INV-0246', 'INV-0249', 'INV-0254', 'INV-0258']
    assert api.get('/api/candidates/INV-0261').status_code == 200
    assert api.get('/api/candidates/' + real).status_code == 200
    assert api.get(f'/api/candidates/{other}').json()['mergedInto'] == 'INV-0261'
    history = api.get(f'/api/candidates/{real}/history').json()
    assert any(change.get('action') == 'merged' for change in history['changes'])
    ids = {card['id'] for card in api.get('/api/candidates').json()}
    assert real in ids and not ids & set(DEMO[:5])


def test_migration_keeps_real_cards_on_numbers_of_demo(client):
    api, database_url = client
    engine = create_engine(database_url)
    with engine.begin() as connection:
        connection.execute(text("UPDATE candidates SET payload = jsonb_set(payload, '{origin}', '\"manual\"') WHERE number = 254"))
    engine.dispose()
    run_migration(database_url)
    assert api.get('/api/candidates/INV-0254').status_code == 200
    assert api.get('/api/candidates/INV-0241').status_code == 404
