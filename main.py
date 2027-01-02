from flask import Flask, jsonify, request
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy.exc import IntegrityError
from cryptography.hazmat.primitives.asymmetric import ec
from pywebpush import webpush, WebPushException
from apscheduler.schedulers.background import BackgroundScheduler
from models import Event
import config
import requests
import base64
import json
import re
from datetime import datetime, timezone
from flask_cors import cross_origin
from urllib.parse import quote
from zoneinfo import ZoneInfo
import os
import logging
from dotenv import load_dotenv

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s"
)

load_dotenv()
VAPID_PUBLIC_KEY = os.environ.get("VAPID_PUBLIC_KEY")
VAPID_PRIVATE_KEY = os.environ.get("VAPID_PRIVATE_KEY")
VAPID_EMAIL = os.environ.get("VAPID_EMAIL")
CROSS_ORIGIN = os.environ.get("CROSS_ORIGIN")

# Without these every push fails, so refuse to start instead of looking healthy.
for name in ("VAPID_PRIVATE_KEY", "VAPID_EMAIL"):
    if not os.environ.get(name):
        # Not SystemExit: Gunicorn would keep restarting the worker.
        raise RuntimeError(f"Required environment variable is not set: {name}")
if not CROSS_ORIGIN:
    logging.warning("CROSS_ORIGIN is not set; cross-origin browser requests "
                    "will be blocked")

HTTP_TIMEOUT = 10  # seconds
MAX_ENDPOINT_LENGTH = 2048
# Above this many new events, send one summary instead of one push per event.
MAX_EVENT_PUSHES = 3
# How many event titles the summary lists before "ほかn件".
SUMMARY_TITLES = 2
# How long push services keep a notification for a device that is offline.
# With the default of 0 they drop it immediately.
PUSH_TTL = 3 * 24 * 60 * 60  # seconds
WEEKDAYS = "月火水木金土日"
DISPLAY_TIME_ZONE = ZoneInfo(config.TIME_ZONE)

# Push services we are willing to send requests to (SSRF protection).
# An entry starting with "." matches any subdomain.
ALLOWED_PUSH_HOSTS = (
    "fcm.googleapis.com",           # Chrome, Edge (Android), Samsung Internet
    "android.googleapis.com",       # Chrome (legacy)
    "jmt17.google.com",             # Chrome (some versions)
    ".push.services.mozilla.com",   # Firefox
    ".push.apple.com",              # Safari
    ".notify.windows.com",          # Edge (Windows)
)
# Deliberately strict: no userinfo, backslashes or non-default ports, so that
# this check and the HTTP client cannot disagree about the destination host.
# Fragments are never sent, so they would only create duplicate subscriptions.
ENDPOINT_PATTERN = re.compile(r"https://([a-z0-9.-]+)(?::443)?(/[^\s\\#]*)",
                              re.IGNORECASE)


app = Flask(__name__)
app.config['SQLALCHEMY_DATABASE_URI'] = (
    os.environ.get('DATABASE_URI') or 'sqlite:///subscriptions.db')
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
app.config['MAX_CONTENT_LENGTH'] = 16 * 1024

db = SQLAlchemy(app)


class Subscription(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    endpoint = db.Column(db.String, unique=True, nullable=False)
    p256dh = db.Column(db.String, nullable=False)
    auth = db.Column(db.String, nullable=False)


class EventState(db.Model):
    """Single row holding the event UIDs seen by the last check."""
    id = db.Column(db.Integer, primary_key=True)
    last_uids = db.Column(db.JSON, nullable=False)


def check_database_is_writable():
    """Fail at startup rather than on the first write, for example when the
    mounted directory belongs to another user."""
    path = db.engine.url.database
    if not path:
        return
    # Check the directory first: SQLite creates a journal file in it, and the
    # database is not visible at all if the directory cannot be entered.
    directory = os.path.dirname(path)
    if os.path.isdir(directory) and not os.access(directory, os.W_OK | os.X_OK):
        raise RuntimeError(f"Database is not writable: {directory}")
    if os.path.isfile(path) and not os.access(path, os.R_OK | os.W_OK):
        raise RuntimeError(f"Database is not writable: {path}")


with app.app_context():
    # Before create_all(), which fails with a less helpful message if the
    # database cannot even be read.
    check_database_is_writable()
    db.create_all()


class NoRedirectSession(requests.Session):
    def request(self, method, url, **kwargs):
        kwargs['allow_redirects'] = False
        return super().request(method, url, **kwargs)


def parse_endpoint(endpoint):
    """Return (canonical URL, host) for a known push service, else None."""
    if not isinstance(endpoint, str) or len(endpoint) > MAX_ENDPOINT_LENGTH:
        return None
    match = ENDPOINT_PATTERN.fullmatch(endpoint)
    if not match:
        return None
    host = match.group(1).lower()
    for allowed in ALLOWED_PUSH_HOSTS:
        if host == allowed or (allowed.startswith('.') and host.endswith(allowed)):
            return f"https://{host}{match.group(2)}", host
    return None


def are_valid_keys(p256dh, auth):
    try:
        point = base64.urlsafe_b64decode(p256dh + '=' * (-len(p256dh) % 4))
        ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), point)
        secret = base64.urlsafe_b64decode(auth + '=' * (-len(auth) % 4))
    except (TypeError, ValueError):
        return False
    return len(point) == 65 and len(secret) == 16


def get_json_object():
    data = request.get_json(force=True, silent=True)
    return data if isinstance(data, dict) else {}


@app.route('/', methods=['GET'])
def index():
    return jsonify({"status": "ok"})


@app.route('/subscribe', methods=['POST', 'OPTIONS'])
@cross_origin(origins=[CROSS_ORIGIN], methods=['POST'],
              supports_credentials=True)
def subscribe():
    data = get_json_object()
    parsed = parse_endpoint(data.get('endpoint'))
    keys = data.get('keys')
    if not isinstance(keys, dict):
        keys = {}
    p256dh = keys.get('p256dh')
    auth = keys.get('auth')

    if parsed is None:
        logging.warning('Subscription rejected: endpoint not allowed')
        return jsonify({'error': 'Invalid endpoint'}), 400
    endpoint, host = parsed
    if not (isinstance(p256dh, str) and isinstance(auth, str)
            and are_valid_keys(p256dh, auth)):
        logging.warning('Subscription rejected: invalid keys')
        return jsonify({'error': 'Invalid keys'}), 400

    subscription = Subscription(endpoint=endpoint, p256dh=p256dh, auth=auth)
    try:
        db.session.add(subscription)
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        logging.info('Subscription already exists')
        return jsonify({}), 200
    except Exception as ex:
        # DB error messages include the bound parameters; log the type only.
        db.session.rollback()
        logging.error(f'Error adding subscription: {type(ex).__name__}')
        return jsonify({'error': 'Internal server error'}), 500

    logging.info(f'Subscription added successfully ({host})')
    # Send a test push notification
    payload = json.dumps({
        "title": config.NOTIFICATION_TITLE,
        "body": "今後、新着イベントがあれば通知します",
        "url": config.SITE_URL
    })
    if push_data(subscription, payload):
        return jsonify({'error': 'Subscription is no longer valid'}), 410
    return jsonify({}), 201


@app.route('/unsubscribe', methods=['POST'])
@cross_origin(origins=[CROSS_ORIGIN], methods=['POST'],
              supports_credentials=True)
def unsubscribe():
    endpoint = get_json_object().get('endpoint')
    if not isinstance(endpoint, str):
        return jsonify({'error': 'Invalid endpoint'}), 400
    # Rows saved before URLs were normalized may hold the URL as it was sent.
    candidates = {endpoint}
    parsed = parse_endpoint(endpoint)
    if parsed:
        candidates.add(parsed[0])
    subscriptions = Subscription.query.filter(
        Subscription.endpoint.in_(candidates)).all()
    if subscriptions:
        for subscription in subscriptions:
            db.session.delete(subscription)
        db.session.commit()
        logging.info('Subscription deleted successfully')
    return jsonify({}), 200


def push_data(subscription, payload, ttl=0):
    """Send one notification. Never raises, so one bad subscription cannot
    stop delivery to the others.

    ttl is how many seconds the push service keeps it for an offline device.

    Returns True if the push service reported the subscription as gone."""
    # Endpoints are effectively credentials, so only log the row id and host.
    label = 'subscription'
    try:
        label = f"subscription {subscription.id}"
        parsed = parse_endpoint(subscription.endpoint)
        if parsed is None:
            logging.warning(f"Skipped {label}: endpoint not allowed")
            return False
        endpoint, host = parsed
        label = f"{label} ({host})"

        with NoRedirectSession() as session:
            webpush(
                subscription_info={
                    "endpoint": endpoint,
                    "keys": {
                        "p256dh": subscription.p256dh,
                        "auth": subscription.auth
                    }
                },
                data=payload,
                vapid_private_key=VAPID_PRIVATE_KEY,
                vapid_claims={
                    "sub": f"mailto:{VAPID_EMAIL}",
                    "aud": f"https://{host}"
                },
                ttl=ttl,
                timeout=HTTP_TIMEOUT,
                requests_session=session
            )
        logging.info(f"Push notification sent to {label}")

    except WebPushException as ex:
        # Response is falsy for 4xx/5xx, so compare with None explicitly.
        status = ex.response.status_code if ex.response is not None else None
        # The message includes the response body, which may echo the endpoint.
        logging.error(f"Failed to send push notification to {label}: "
                      f"WebPushException (status {status})")
        if status in (404, 410):
            delete_expired(subscription, label)
            return True

    except Exception as ex:
        # The message may contain the full endpoint URL; log the type only.
        db.session.rollback()
        logging.error(f"Failed to send push notification to {label}: "
                      f"{type(ex).__name__}")

    return False


def delete_expired(subscription, label):
    try:
        db.session.delete(subscription)
        db.session.commit()
        logging.info(f"Deleted expired {label}")
    except Exception as ex:
        db.session.rollback()
        logging.error(f"Failed to delete {label}: {type(ex).__name__}")


def parse_time(value):
    return datetime.strptime(value, '%Y-%m-%dT%H:%M:%S%z')


def is_new_event(e, last_uids):
    if last_uids is None:
        return False

    now = datetime.now(timezone.utc)
    return e.uid not in last_uids and parse_time(e.started_at) > now


def build_event_page_url(uid):
    # The site redirects this to the event's own page, or to its card on the
    # top page if it has none.
    return f"{config.SITE_URL.rstrip('/')}/event/{quote(uid, safe='')}"


def format_date(date, current_year):
    year = f"{date.year}/" if date.year != current_year else ""
    return f"{year}{date.month}/{date.day}({WEEKDAYS[date.weekday()]})"


def format_period(event, now):
    """Such as "1/31(日) 13:30〜17:00", in config.TIME_ZONE. The API may
    return times in another zone, such as UTC from some calendar feeds."""
    start = parse_time(event.started_at).astimezone(DISPLAY_TIME_ZONE)
    year = now.astimezone(DISPLAY_TIME_ZONE).year
    text = f"{format_date(start, year)} {start.hour}:{start.minute:02}〜"
    try:
        end = parse_time(event.ended_at).astimezone(DISPLAY_TIME_ZONE)
    except (TypeError, ValueError):
        return text  # The end is optional; never lose a notification over it.
    if end.date() != start.date():
        text += f"{format_date(end, year)} "
    return f"{text}{end.hour}:{end.minute:02}"


def build_event_message(event, now):
    lines = [f"✨新着 ・ {format_period(event, now)}"]
    if event.place:
        lines.append(f"📍{event.place}")
    return {
        "title": event.title,
        "body": "\n".join(lines),
        "url": build_event_page_url(event.uid)
    }


def build_summary_message(events):
    titles = "、".join(event.title for event in events[:SUMMARY_TITLES])
    return {
        "title": f"✨新着イベントが{len(events)}件あります",
        "body": f"{titles} ほか{len(events) - SUMMARY_TITLES}件",
        "url": config.SITE_URL
    }


def get_ttl(events, now):
    """Up to PUSH_TTL, but not past the start of the last of the events."""
    last_start = max(parse_time(event.started_at) for event in events)
    until_start = int((last_start - now).total_seconds())
    return max(0, min(PUSH_TTL, until_start))


def build_messages(new_events, now):
    """Return (message, ttl) pairs."""
    if len(new_events) > MAX_EVENT_PUSHES:
        return [(build_summary_message(new_events), get_ttl(new_events, now))]
    return [(build_event_message(event, now), get_ttl([event], now))
            for event in new_events]


def check_new_events():
    path = "/events"
    query = "?fields=uid,title,event_url,started_at,ended_at,place"
    url = f"{config.API_ORIGIN}{path}{query}"

    response = requests.get(url, timeout=HTTP_TIMEOUT)
    response.raise_for_status()
    data = response.json()
    events = Event.from_json(data)

    with app.app_context():
        # Persisted so that events added around a restart are still notified.
        state = db.session.get(EventState, 1)
        last_uids = state.last_uids if state else None
        new_events = [e for e in events if is_new_event(e, last_uids)]
        if state is None:
            state = EventState(id=1)
            db.session.add(state)
        state.last_uids = [e.uid for e in events]
        db.session.commit()

        for event in new_events:
            logging.info(f"New event found: {event.title} ({event.event_url})")

        now = datetime.now(timezone.utc)
        for message, ttl in build_messages(new_events, now):
            payload = json.dumps(message)
            subscriptions = Subscription.query.all()
            for subscription in subscriptions:
                push_data(subscription, payload, ttl)


scheduler = BackgroundScheduler()
scheduler.add_job(func=check_new_events, trigger="interval", minutes=60)
scheduler.start()


if __name__ == '__main__':
    try:
        app.run(host='0.0.0.0', port=5000)
    finally:
        scheduler.shutdown()
