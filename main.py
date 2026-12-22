from flask import Flask, jsonify, request
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy.exc import IntegrityError
from cryptography.hazmat.primitives.asymmetric import ec
from pywebpush import webpush, WebPushException
from apscheduler.schedulers.background import BackgroundScheduler
from models import Event
import requests
import base64
import json
import re
from datetime import datetime, timezone
from flask_cors import cross_origin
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

HTTP_TIMEOUT = 10  # seconds
MAX_ENDPOINT_LENGTH = 2048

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
ENDPOINT_PATTERN = re.compile(r"https://([a-z0-9.-]+)(?::443)?/[^\s\\]*",
                              re.IGNORECASE)


app = Flask(__name__)
app.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite:///subscriptions.db'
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


with app.app_context():
    db.create_all()


class NoRedirectSession(requests.Session):
    def request(self, method, url, **kwargs):
        kwargs['allow_redirects'] = False
        return super().request(method, url, **kwargs)


def allowed_push_host(endpoint):
    """Return the endpoint's host if it is a known push service, else None."""
    if not isinstance(endpoint, str) or len(endpoint) > MAX_ENDPOINT_LENGTH:
        return None
    match = ENDPOINT_PATTERN.fullmatch(endpoint)
    if not match:
        return None
    host = match.group(1).lower()
    for allowed in ALLOWED_PUSH_HOSTS:
        if host == allowed or (allowed.startswith('.') and host.endswith(allowed)):
            return host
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
    endpoint = data.get('endpoint')
    keys = data.get('keys')
    if not isinstance(keys, dict):
        keys = {}
    p256dh = keys.get('p256dh')
    auth = keys.get('auth')

    host = allowed_push_host(endpoint)
    if host is None:
        logging.warning('Subscription rejected: endpoint not allowed')
        return jsonify({'error': 'Invalid endpoint'}), 400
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
        "title": "山梨の新着イベント",
        "body": "今後、新着イベントがあれば通知します",
        "url": "https://hub.yamanashi.dev"
    })
    push_data(subscription, payload)
    return jsonify({}), 201


@app.route('/unsubscribe', methods=['POST'])
@cross_origin(origins=[CROSS_ORIGIN], methods=['POST'],
              supports_credentials=True)
def unsubscribe():
    endpoint = get_json_object().get('endpoint')
    if not isinstance(endpoint, str):
        return jsonify({'error': 'Invalid endpoint'}), 400
    subscription = Subscription.query.filter_by(endpoint=endpoint).first()
    if subscription:
        db.session.delete(subscription)
        db.session.commit()
        logging.info('Subscription deleted successfully')
    return jsonify({}), 200


def push_data(subscription, payload):
    """Send one notification. Never raises, so one bad subscription cannot
    stop delivery to the others."""
    # Endpoints are effectively credentials, so only log the row id and host.
    label = 'subscription'
    try:
        endpoint = subscription.endpoint
        label = f"subscription {subscription.id}"
        host = allowed_push_host(endpoint)
        if host is None:
            logging.warning(f"Skipped {label}: endpoint not allowed")
            return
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
                timeout=HTTP_TIMEOUT,
                requests_session=session
            )
        logging.info(f"Push notification sent to {label}")

    except WebPushException as ex:
        logging.error(f"Failed to send push notification to {label}: {ex}")
        # Response is falsy for 4xx/5xx, so compare with None explicitly.
        if ex.response is not None and ex.response.status_code in (404, 410):
            delete_expired(subscription, label)

    except Exception as ex:
        # The message may contain the full endpoint URL; log the type only.
        db.session.rollback()
        logging.error(f"Failed to send push notification to {label}: "
                      f"{type(ex).__name__}")


def delete_expired(subscription, label):
    try:
        db.session.delete(subscription)
        db.session.commit()
        logging.info(f"Deleted expired {label}")
    except Exception as ex:
        db.session.rollback()
        logging.error(f"Failed to delete {label}: {type(ex).__name__}")


def is_new_event(e, last_uids):
    if last_uids is None:
        return False

    started_at = datetime.strptime(e.started_at, '%Y-%m-%dT%H:%M:%S%z')
    now = datetime.now(timezone.utc)
    return e.uid not in last_uids and started_at > now


def check_new_events():
    host = "https://api.event.yamanashi.dev"
    path = "/events"
    query = "?fields=uid,title,event_url,started_at"
    url = f"{host}{path}{query}"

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
            payload = json.dumps({
                "title": "山梨の新着イベント",
                "body": event.title,
                "url": event.event_url
            })

            subscriptions = Subscription.query.all()
            for subscription in subscriptions:
                push_data(subscription, payload)


scheduler = BackgroundScheduler()
scheduler.add_job(func=check_new_events, trigger="interval", minutes=60)
scheduler.start()


if __name__ == '__main__':
    try:
        app.run(host='0.0.0.0', port=5000)
    finally:
        scheduler.shutdown()
