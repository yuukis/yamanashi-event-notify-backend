"""Test setup. main.py reads its settings and creates tables on import, so the
environment must be prepared before importing it."""
import base64
import io
import os
import sqlite3
import sys
import tempfile
from pathlib import Path

import pytest
import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from vapid_helper import generate_vapid_keypair  # noqa: E402

_tmp = tempfile.TemporaryDirectory()
DB_PATH = Path(_tmp.name) / "test.db"
LEGACY_ENDPOINT = "https://fcm.googleapis.com/fcm/send/legacy"

_keys = generate_vapid_keypair()
P256DH = _keys["public_key"].decode()
AUTH = base64.urlsafe_b64encode(b"0" * 16).rstrip(b"=").decode()

os.environ.update(
    DATABASE_URI=f"sqlite:///{DB_PATH}",
    VAPID_PRIVATE_KEY=_keys["private_key"].decode(),
    VAPID_PUBLIC_KEY=P256DH,
    VAPID_EMAIL="test@example.com",
    CROSS_ORIGIN="https://good.example",
)

# Start from a database created before EventState existed.
_db = sqlite3.connect(DB_PATH)
_db.execute("CREATE TABLE subscription (id INTEGER NOT NULL PRIMARY KEY, "
            "endpoint VARCHAR NOT NULL UNIQUE, p256dh VARCHAR NOT NULL, "
            "auth VARCHAR NOT NULL)")
_db.execute("INSERT INTO subscription (endpoint, p256dh, auth) VALUES (?, ?, ?)",
            (LEGACY_ENDPOINT, P256DH, AUTH))
_db.commit()
_db.close()

import main  # noqa: E402

main.scheduler.shutdown(wait=False)
with main.app.app_context():
    # Never let the tests touch a real subscription database.
    assert Path(main.db.engine.url.database) == DB_PATH
    LEGACY_ROWS = [s.endpoint for s in main.Subscription.query]


class PushService:
    """Stands in for the network. The last path segment picks the outcome."""

    def __init__(self):
        self.sent = []
        self.timeouts = []
        self.ttls = []

    def send(self, _adapter, request, **kwargs):
        self.sent.append(request.url)
        self.timeouts.append(kwargs.get("timeout"))
        self.ttls.append(int(request.headers["ttl"]))
        if "unreachable" in request.url:
            raise requests.ConnectionError(request.url)
        response = requests.Response()
        response.request = request
        response.url = request.url
        response.raw = io.BytesIO()
        response._content = f"echo {request.url}".encode()
        response.status_code = 201
        for marker, status in (("gone", 410), ("missing", 404),
                               ("denied", 403), ("redirect", 307)):
            if marker in request.url:
                response.status_code = status
        if response.status_code == 307:
            response.headers["Location"] = "http://127.0.0.1/internal"
        return response


@pytest.fixture(autouse=True)
def push_service(monkeypatch):
    service = PushService()
    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send",
                        lambda self, request, **kw: service.send(self, request, **kw))
    return service


@pytest.fixture(autouse=True)
def clean_database():
    with main.app.app_context():
        main.Subscription.query.delete()
        main.EventState.query.delete()
        main.db.session.commit()


@pytest.fixture
def client():
    return main.app.test_client()


@pytest.fixture
def subscribe(client):
    def _subscribe(endpoint, p256dh=P256DH, auth=AUTH):
        return client.post("/subscribe", json={
            "endpoint": endpoint, "keys": {"p256dh": p256dh, "auth": auth}})
    return _subscribe


@pytest.fixture
def add_row():
    """Insert a row directly, bypassing the validation in /subscribe."""
    def _add_row(endpoint, p256dh=P256DH):
        with main.app.app_context():
            main.db.session.add(main.Subscription(
                endpoint=endpoint, p256dh=p256dh, auth=AUTH))
            main.db.session.commit()
    return _add_row


@pytest.fixture
def endpoints():
    def _endpoints():
        with main.app.app_context():
            return [s.endpoint for s in main.Subscription.query]
    return _endpoints
