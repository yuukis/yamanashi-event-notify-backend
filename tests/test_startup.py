import base64
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from py_vapid import Vapid

from vapid_helper import generate_vapid_keypair

ROOT = Path(__file__).resolve().parent.parent


@pytest.mark.parametrize("name", ["VAPID_PRIVATE_KEY", "VAPID_EMAIL"])
def test_refuses_to_start_without_vapid_settings(name):
    # An empty value also keeps a developer's .env from filling it in.
    result = subprocess.run([sys.executable, "-c", "import main"], cwd=ROOT,
                            env={**os.environ, name: ""},
                            capture_output=True, text=True, timeout=30)
    assert result.returncode != 0
    assert f"Required environment variable is not set: {name}" in result.stderr


@pytest.mark.parametrize("value", [None, ""])
def test_default_database_when_uri_is_not_set(tmp_path, value):
    # Run a copy, so that the default path is not the real database.
    for name in ("main.py", "models.py"):
        shutil.copy(ROOT / name, tmp_path)
    env = {k: v for k, v in os.environ.items() if k != "DATABASE_URI"}
    if value is not None:
        env["DATABASE_URI"] = value
    result = subprocess.run([sys.executable, "-c", "import main"], cwd=tmp_path,
                            env=env, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "instance" / "subscriptions.db").exists()


def test_generated_keys_work_with_py_vapid():
    for _ in range(100):
        keys = generate_vapid_keypair()
        public = keys["public_key"] + b"=" * (-len(keys["public_key"]) % 4)
        vapid = Vapid.from_string(keys["private_key"].decode())
        assert vapid.public_key.public_bytes(
            serialization.Encoding.X962,
            serialization.PublicFormat.UncompressedPoint
        ) == base64.urlsafe_b64decode(public)
