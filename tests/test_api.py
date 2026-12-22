import json

import pytest

from conftest import LEGACY_ENDPOINT, LEGACY_ROWS

FCM = "https://fcm.googleapis.com/fcm/send/"


def test_index(client):
    assert client.get("/").get_json() == {"status": "ok"}


def test_existing_database_is_kept():
    assert LEGACY_ROWS == [LEGACY_ENDPOINT]


@pytest.mark.parametrize("endpoint", [
    FCM + "a",
    "https://updates.push.services.mozilla.com/wpush/v2/a",
    "https://web.push.apple.com/a",
    "https://wns2-par02p.notify.windows.com/w/?token=a%2B",
])
def test_subscribe_accepts_push_services(subscribe, endpoints, push_service, endpoint):
    assert subscribe(endpoint).status_code == 201
    assert endpoints() == [endpoint]
    assert push_service.sent == [endpoint]


@pytest.mark.parametrize("endpoint", [
    "http://127.0.0.1/",
    "http://fcm.googleapis.com/a",
    "https://evil.example/",
    "https://fcm.googleapis.com.evil.example/",
    "https://evilpush.apple.com/",
    "https://fcm.googleapis.com@evil.example/",
    "https://evil.example\\@fcm.googleapis.com/",
    "https://fcm.googleapis.com:22/",
    FCM + "a\n",
    FCM + "a#1",
    FCM + "a" * 3000,
    ["a"],
    None,
])
def test_subscribe_rejects_other_endpoints(subscribe, endpoints, push_service, endpoint):
    assert subscribe(endpoint).status_code == 400
    assert endpoints() == []
    assert push_service.sent == []


@pytest.mark.parametrize("keys", [
    {"p256dh": "AAAA"}, {"p256dh": "あ"}, {"p256dh": None},
    {"auth": "AA"}, {"auth": 1},
])
def test_subscribe_rejects_invalid_keys(subscribe, endpoints, keys):
    assert subscribe(FCM + "a", **keys).status_code == 400
    assert endpoints() == []


@pytest.mark.parametrize("path", ["/subscribe", "/unsubscribe"])
@pytest.mark.parametrize("body", ["x", "[]", "{}", '{"endpoint": 1, "keys": []}'])
def test_malformed_body(client, path, body):
    assert client.post(path, data=body).status_code == 400


def test_body_size_limit(client):
    assert client.post("/subscribe", data="x" * 20000).status_code == 413


def test_equivalent_urls_share_one_subscription(client, subscribe, endpoints):
    variant = "https://FCM.googleapis.com:443/fcm/send/AbC"
    assert subscribe(variant).status_code == 201
    assert subscribe(FCM + "AbC").status_code == 200
    assert endpoints() == [FCM + "AbC"]
    assert client.post("/unsubscribe", json={"endpoint": variant}).status_code == 200
    assert endpoints() == []


@pytest.mark.parametrize("endpoint", [
    "https://FCM.googleapis.com:443/fcm/send/a", FCM + "a#1"])
def test_unsubscribe_rows_saved_before_normalization(client, add_row, endpoints, endpoint):
    add_row(endpoint)
    client.post("/unsubscribe", json={"endpoint": endpoint})
    assert endpoints() == []


def test_unsubscribe_keeps_others(client, add_row, endpoints):
    add_row(FCM + "a")
    add_row(FCM + "b")
    client.post("/unsubscribe", json={"endpoint": FCM + "a"})
    assert endpoints() == [FCM + "b"]


@pytest.mark.parametrize("name", ["gone", "missing"])
def test_subscribe_reports_expired_subscription(subscribe, endpoints, name):
    assert subscribe(FCM + name).status_code == 410
    assert endpoints() == []


@pytest.mark.parametrize("name", ["unreachable", "denied"])
def test_subscribe_survives_failed_first_push(subscribe, endpoints, name):
    assert subscribe(FCM + name).status_code == 201
    assert endpoints() == [FCM + name]


def test_database_errors_are_not_exposed(subscribe, monkeypatch, caplog):
    import main

    def fail():
        raise RuntimeError("SECRET DETAIL")
    monkeypatch.setattr(main.db.session, "commit", fail)
    response = subscribe(FCM + "token")
    assert response.status_code == 500
    assert response.get_json() == {"error": "Internal server error"}
    assert "SECRET DETAIL" not in caplog.text


def test_cors_allows_only_the_configured_origin(client):
    response = client.post("/subscribe", data=json.dumps({}),
                           headers={"Origin": "https://good.example"})
    assert response.headers["Access-Control-Allow-Origin"] == "https://good.example"
    response = client.post("/subscribe", data=json.dumps({}),
                           headers={"Origin": "https://evil.example"})
    assert "Access-Control-Allow-Origin" not in response.headers
