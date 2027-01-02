import logging
from unittest import mock

import pytest

import main
from conftest import P256DH

FCM = "https://fcm.googleapis.com/fcm/send/"


def events(count, started_at="2099-01-01T00:00:00+09:00"):
    return [{"uid": f"event-{i}", "title": f"Title {i}",
             "event_url": f"https://example.com/{i}", "started_at": started_at}
            for i in range(count)]


@pytest.fixture
def check(monkeypatch, push_service):
    """Run the periodic check and return the endpoints that were pushed to."""
    def _check(data):
        response = mock.Mock()
        response.json.return_value = data
        monkeypatch.setattr(main.requests, "get", lambda *a, **kw: response)
        push_service.sent.clear()
        main.check_new_events()
        return list(push_service.sent)
    return _check


def test_first_check_only_records_events(add_row, check):
    add_row(FCM + "a")
    assert check(events(2)) == []


def test_new_event_is_sent_once(add_row, check):
    add_row(FCM + "a")
    check(events(1))
    assert check(events(2)) == [FCM + "a"]
    assert check(events(2)) == []


def test_past_events_are_not_sent(add_row, check):
    add_row(FCM + "a")
    check([])
    assert check(events(1, "2000-01-01T00:00:00+09:00")) == []


@pytest.mark.parametrize("new, pushes", [(3, 3), (4, 1), (25, 1)])
def test_many_events_become_one_summary(add_row, check, new, pushes):
    add_row(FCM + "a")
    check([])
    assert len(check(events(new))) == pushes


def test_message_contents():
    parsed = main.Event.from_json(events(4))
    assert main.build_messages(parsed[:1]) == [{
        "title": main.config.NOTIFICATION_TITLE, "body": "Title 0",
        "url": f"{main.config.SITE_URL}/event/event-0"}]
    assert main.build_messages(parsed) == [{
        "title": main.config.NOTIFICATION_TITLE, "body": "新着イベントが4件あります",
        "url": main.config.SITE_URL}]


def test_event_page_url_escapes_uid():
    assert main.build_event_page_url("event_415940@connpass.com") == (
        f"{main.config.SITE_URL}/event/event_415940%40connpass.com")


def test_bad_subscriptions_do_not_block_others(add_row, endpoints, check):
    add_row("http://127.0.0.1:1/internal")
    add_row(FCM + "bad-key", p256dh=P256DH[:-4] + "AAAA")
    for name in ("unreachable", "denied", "gone", "missing", "good"):
        add_row(FCM + name)
    check([])
    sent = check(events(1))
    assert sent[-1] == FCM + "good"
    assert not any("127.0.0.1" in url for url in sent)
    # Only subscriptions the push service reported as gone are removed.
    assert endpoints() == ["http://127.0.0.1:1/internal", FCM + "bad-key",
                           FCM + "unreachable", FCM + "denied", FCM + "good"]


def test_redirects_are_not_followed(add_row, check):
    add_row(FCM + "redirect")
    check([])
    assert check(events(1)) == [FCM + "redirect"]


def test_pushes_have_a_timeout(add_row, check, push_service):
    add_row(FCM + "a")
    check([])
    check(events(1))
    assert push_service.timeouts == [main.HTTP_TIMEOUT]


def test_endpoints_are_not_logged(add_row, check, caplog):
    caplog.set_level(logging.INFO)
    for name in ("good", "unreachable", "denied", "gone"):
        add_row(FCM + name + "-TOKEN")
    check([])
    check(events(1))
    assert "status 410" in caplog.text
    assert "TOKEN" not in caplog.text
