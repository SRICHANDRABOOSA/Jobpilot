"""Private local workspace and macOS Keychain access."""

import os
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

import yaml

DEFAULT_FILE = Path(__file__).with_name("settings.yml")
PREFERENCES = ("roles", "cities", "min_years", "max_years", "min_salary", "max_salary")
ANSWER_LABELS = {
    "current_salary": "Current salary",
    "expected_salary": "Expected salary",
    "notice_period": "Notice period",
    "work_authorization": "Work authorization",
    "relocation": "Willing to relocate",
    "address_line_1": "Address (Line 1)",
    "address_line_2": "Address (Line 2)",
    "Mode of work": "Mode of work",
}


def private_write(path: Path, data: bytes):
    path.parent.mkdir(exist_ok=True, parents=True, mode=0o700)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        tmp.write(data)
        tmp.flush()
        os.fsync(tmp.fileno())
    os.replace(tmp.name, path)


def load_settings(root: Path) -> dict:
    path = root / "settings.yml"
    if not path.exists():
        private_write(path, DEFAULT_FILE.read_bytes())
    config = yaml.safe_load(DEFAULT_FILE.read_bytes())
    config.update(yaml.safe_load(path.read_bytes()) or {})
    if config["mode"] != "live":
        raise ValueError("Only live workspaces are supported. Check settings.yml.")
    for name in ("forms", "gmail", "notifications", "openai", "ntfy"):
        if not isinstance(config[name], dict) or type(config[name].get("enabled")) is not bool:
            raise ValueError(f"Set {name}.enabled to true or false")
    for key in ("roles", "cities", "companies"):
        if not isinstance(config[key], list):
            raise TypeError(f"Expected list for {key}")
    return config


def origin(site: str):
    p = urlsplit(site)
    if (
        p.scheme != "https"
        or not p.hostname
        or p.netloc != p.hostname
        or p.path not in ("", "/")
        or p.query
        or p.fragment
        or "\\" in site
        or not all(c.isalnum() or c in "-." for c in p.hostname)
    ):
        raise ValueError("Enter the exact HTTPS site origin, e.g. https://careers.example.org")
    return f"https://{p.hostname}"


def _keyring():
    if sys.platform != "darwin":
        raise RuntimeError("Credentials require macOS Keychain.")
    from keyring.backends.macOS import Keyring

    return Keyring()


def get_secret(key: str):
    return _keyring().get_password("jobpilot-local", key)


def set_secret(key: str, value: str):
    if not value.strip():
        raise ValueError("Secret cannot be empty")
    _keyring().set_password("jobpilot-local", key, value)
