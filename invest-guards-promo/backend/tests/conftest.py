"""API integration tests use a disposable PostgreSQL database, never the demo database."""
import json
import os
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.database import CandidateRecord, initialize, make_engine
from app.llm import LlmSettings
from app.main import create_app
from app.schemas import Candidate

USERNAME = 'poc_user'
PASSWORD = os.environ.get('AUTH_PASSWORD') or 'local-test'


@pytest.fixture(autouse=True)
def auth_env(monkeypatch):
    # The API fails closed without credentials; tests log in like the frontend does.
    monkeypatch.setenv('AUTH_USERNAME', USERNAME)
    monkeypatch.setenv('AUTH_PASSWORD', PASSWORD)


def api_client(app, auth=(USERNAME, PASSWORD)):
    client = TestClient(app)
    if auth:
        client.auth = auth
    return client


@pytest.fixture
def database_url():
    admin = make_engine()
    name = 'investsignal_test_' + uuid4().hex
    with admin.connect().execution_options(isolation_level='AUTOCOMMIT') as connection:
        connection.execute(text(f'CREATE DATABASE {name}'))
    try:
        yield admin.url.set(database=name).render_as_string(hide_password=False)
    finally:
        with admin.connect().execution_options(isolation_level='AUTOCOMMIT') as connection:
            connection.execute(text(f'DROP DATABASE {name} WITH (FORCE)'))
        admin.dispose()


def sample_candidates():
    return json.loads((Path(__file__).parent / 'fixtures/demo_candidates.json').read_text())


@pytest.fixture
def sample_database_url(database_url):
    engine = make_engine(database_url)
    try:
        initialize(engine)
        cards = [Candidate.model_validate(card) for card in sample_candidates()]
        with engine.begin() as connection:
            connection.execute(CandidateRecord.__table__.insert(),
                               [{'number': int(card.id.split('-')[1]), 'payload': card.model_dump()} for card in cards])
    finally:
        engine.dispose()
    return database_url


@pytest.fixture
def client(sample_database_url):
    with api_client(create_app(sample_database_url, worker=False, llm_settings=LlmSettings())) as api:
        yield api, sample_database_url
