import pytest

from crm import create_app
from crm.db import get_db


@pytest.fixture
def app(tmp_path):
    app = create_app({
        "TESTING": True,
        "DATABASE": str(tmp_path / "test.sqlite3"),
        "SECRET_KEY": "test-secret",
        "CSRF_DISABLED": True,
        "RUN_JOBS_INLINE": True,
        "EMAIL_DRY_RUN": True,
        "SCHEDULER_ENABLED": False,
        "BASE_URL": "https://crm.example.org",
        "EMAIL_FROM_ADDRESS": "group@example.org",
        "SENDS_PER_RUN": 50,
        "RENDER_PAGES": False,
        # Never spend real web-search credits in tests (the key in .env would otherwise be used).
        "BRAVE_SEARCH_API_KEY": "",
    })
    yield app


@pytest.fixture
def client(app):
    return app.test_client()


@pytest.fixture
def admin(client):
    client.post("/setup", data={
        "group_name": "The Test Tones", "mailing_address": "1 Chapel St, New Haven, CT 06511",
        "home_base": "New Haven, CT", "timezone": "America/New_York",
        "name": "Ada Admin", "email": "ada@example.edu", "password": "correct-horse",
    })
    return client


@pytest.fixture
def db(app):
    with app.app_context():
        yield get_db()


def make_lead(client, **fields):
    data = {"name": "Riverside Library", "category": "library", "email": "events@riverside.org",
            "city": "Hamden", "state": "CT", "contact_name": "Maria Lopez"}
    data.update(fields)
    resp = client.post("/leads/new", data=data)
    assert resp.status_code == 302
    return int(resp.location.rstrip("/").split("/")[-1])


@pytest.fixture(autouse=True)
def no_real_websites(monkeypatch):
    """Tests never fetch real venue websites (searches now look up emails automatically)."""
    from crm import enrich

    monkeypatch.setattr(enrich._Fetcher, "get", lambda self, url: None)
    monkeypatch.setattr(enrich._Fetcher, "get_sitemap", lambda self, url: None)
    monkeypatch.setattr(enrich._Fetcher, "sitemaps", lambda self, url: [])
