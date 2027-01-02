import logging
from datetime import datetime, timezone
from unittest import mock

import pytest

import main
from conftest import P256DH

FCM = "https://fcm.googleapis.com/fcm/send/"
NOW = datetime(2027, 1, 3, 0, 0, tzinfo=timezone.utc)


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


def make_event(title="甲斐国もくもく会 #35", started_at="2027-01-31T13:30:00+09:00",
               ended_at="2027-01-31T17:00:00+09:00", place="山梨県立図書館"):
    return main.Event("event-0", title, "https://example.com/0", started_at,
                      ended_at, place)


def test_event_message():
    assert main.build_messages([make_event()], NOW) == [({
        "title": "甲斐国もくもく会 #35",
        "body": "✨新着 ・ 1/31(日) 13:30〜17:00\n📍山梨県立図書館",
        "url": f"{main.config.SITE_URL}/event/event-0"}, main.PUSH_TTL)]


@pytest.mark.parametrize("fields, body", [
    ({"place": None}, "✨新着 ・ 1/31(日) 13:30〜17:00"),
    ({"place": ""}, "✨新着 ・ 1/31(日) 13:30〜17:00"),
    ({"ended_at": None, "place": None}, "✨新着 ・ 1/31(日) 13:30〜"),
    ({"ended_at": "", "place": None}, "✨新着 ・ 1/31(日) 13:30〜"),
    ({"ended_at": "2027-02-01T09:05:00+09:00", "place": None},
     "✨新着 ・ 1/31(日) 13:30〜2/1(月) 9:05"),
    ({"started_at": "2028-01-10T09:00:00+09:00",
      "ended_at": "2028-01-10T10:00:00+09:00", "place": None},
     "✨新着 ・ 2028/1/10(月) 9:00〜10:00"),
])
def test_event_message_body(fields, body):
    assert main.build_event_message(make_event(**fields), NOW)["body"] == body


def test_year_is_compared_in_the_display_time_zone():
    new_year_in_japan = datetime(2026, 12, 31, 15, 0, tzinfo=timezone.utc)
    assert main.format_period(make_event(), new_year_in_japan).startswith("1/31")


def test_times_are_shown_in_the_display_time_zone():
    event = make_event(started_at="2027-01-30T16:30:00+00:00",
                       ended_at="2027-01-30T20:00:00+00:00")
    assert main.format_period(event, NOW) == "1/31(日) 1:30〜5:00"


def test_summary_message():
    parsed = main.Event.from_json(events(4))
    assert main.build_messages(parsed, NOW) == [({
        "title": "✨新着イベントが4件あります",
        "body": "Title 0、Title 1 ほか2件",
        "url": main.config.SITE_URL}, main.PUSH_TTL)]


def test_event_is_not_delivered_after_it_starts():
    event = make_event(started_at="2027-01-03T11:00:00+09:00")
    [(_, ttl)] = main.build_messages([event], NOW)
    assert ttl == 2 * 60 * 60


def test_summary_is_not_delivered_after_the_last_event_starts():
    # Not in order of start time; 2, 5, 3 and 4 hours from NOW.
    new = [make_event(started_at=f"2027-01-03T{hour}:00:00+09:00")
           for hour in (11, 14, 12, 13)]
    [(_, ttl)] = main.build_messages(new, NOW)
    assert ttl == 5 * 60 * 60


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


def test_push_services_keep_event_pushes(add_row, check, push_service):
    add_row(FCM + "a")
    check([])
    check(events(1))
    assert push_service.ttls == [main.PUSH_TTL]


def test_endpoints_are_not_logged(add_row, check, caplog):
    caplog.set_level(logging.INFO)
    for name in ("good", "unreachable", "denied", "gone"):
        add_row(FCM + name + "-TOKEN")
    check([])
    check(events(1))
    assert "status 410" in caplog.text
    assert "TOKEN" not in caplog.text
