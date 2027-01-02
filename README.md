# Yamanashi Tech Events Notify Backend

## About the Project

This is a backend service that periodically fetches event information for Yamanashi Prefecture and delivers notifications to users via Web Push.  
Built with Flask, Gunicorn, APScheduler, Web Push, and SQLite.

## Features

- Periodically fetches new events from the Yamanashi event API
- Sends Web Push notifications for new events
- Manages push subscriptions (subscribe/unsubscribe API)
- Includes a VAPID key pair generator

## Requirements

- Python 3.11 or higher
- Docker / Docker Compose (recommended)

## Setup

### 1. Clone the repository

```bash
git clone https://github.com/yuukis/yamanashi-event-notify-backend.git
cd yamanashi-event-notify-backend
```

### 2. Generate VAPID keys

```bash
pip install -r requirements.txt
python vapid_helper.py
```

Copy the output `VAPID_PUBLIC_KEY` and `VAPID_PRIVATE_KEY` to your `.env` file.

### 3. Create a `.env` file

Copy `.env.sample` to `.env` and fill in the required values.

```bash
cp .env.sample .env
```

### 4. Start with Docker
```bash
mkdir -p instance
sudo chown -R 10001:10001 instance
docker-compose up --build
```

The container runs as an unprivileged user (UID 10001), so that user must own `instance/`, which holds the subscription database. The API listens on `127.0.0.1:5000` only; put a reverse proxy in front of it to publish it. Set `BIND_ADDRESS` or `PORT` in `.env` to change this, but do not use a public address: ports published by Docker can bypass ufw.

See [docs/deployment.ja.md](docs/deployment.ja.md) (Japanese) for production setup and moving to another server.

The image contains neither `.env` nor the subscription database. If you use plain `docker run` instead of Compose, pass the environment and mount a volume for `/app/instance`; without the volume, all subscriptions are lost when the container is recreated:

```bash
docker build -t yamanashi-event-notify-backend .
docker run -p 127.0.0.1:5000:5000 --env-file .env \
  -v "$(pwd)/instance:/app/instance" yamanashi-event-notify-backend
```

If an existing container keeps its database only inside the container, copy it out before replacing it:

```bash
mkdir -p instance
docker cp <container>:/app/instance/. ./instance
sudo chown -R 10001:10001 instance
```

Or run locally:

```bash
pip install -r requirements.txt
python main.py
```

## Running Tests

```bash
pip install -r requirements-dev.txt
python -m pytest
```

The tests use a temporary database and never contact real push services.

## Updating Dependencies

`requirements.txt` pins every package and is generated from `requirements.in`. To update to the latest versions and check them for known vulnerabilities:

```bash
pip install uv pip-audit
uv pip compile requirements.in --universal --python-version 3.11 --upgrade -o requirements.txt
pip-audit -r requirements.txt --no-deps --disable-pip
```

Then rebuild the image as described below.

Dependabot also opens pull requests for weekly updates and for known vulnerabilities (see `.github/dependabot.yml`). Merging one does not update a running server; rebuild the image to apply it.

### Rebuilding the image

Dependabot does not cover the Python base image. Use `--pull` to get its latest security fixes; without it, Docker may reuse an old local copy. Run this about once a month, even if the code has not changed:

```bash
docker-compose build --pull
docker-compose up -d
```

## Using it for another region

Fork this repository and edit `config.py`: the API URL, the site URL, the time zone and the title of the notification that confirms a subscription. Set `CROSS_ORIGIN` in `.env` to the origin of your site. `config.py` is part of the image, so rebuild it after a change.

The container, directory and backup names contain `yamanashi`, but they are only used on the server and can stay as they are.

## API Endpoints
### Subscribe
```
POST /subscribe
Content-Type: application/json

{
  "endpoint": "...",
  "keys": {
    "p256dh": "...",
    "auth": "..."
  }
}
```

### Unsubscribe
```
POST /unsubscribe
Content-Type: application/json

{
  "endpoint": "..."
}
```

## License

Distributed under the Apache License, Version 2.0. See `LICENSE` for more information.

## Contact

Yuuki Shimizu - [@yuuki_maxio](https://x.com/yuuki_maxio) 

## Acknowledgements

* [shingen.py](https://shingenpy.connpass.com)
  - python user community in Yamanashi, Japan