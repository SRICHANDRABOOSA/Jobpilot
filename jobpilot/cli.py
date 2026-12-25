"""Run the loopback app and background checks, or configure opt-in integrations."""

import getpass
import os
import plistlib
import secrets
import sys
from argparse import ArgumentParser
from datetime import datetime
from pathlib import Path

from apscheduler.schedulers.background import BackgroundScheduler
from waitress import serve

from .config import get_secret, origin, set_secret
from .engine import Engine
from .web import create_app


def scheduler(engine):
    worker = BackgroundScheduler(timezone="UTC", job_defaults={"coalesce": True, "max_instances": 1})

    def tick():
        if engine.signal.is_set():
            engine.signal.clear()
            engine.check()
        else:
            engine.drain()

    worker.add_job(tick, "interval", seconds=2, id="queue")
    for key, seconds in (("feeds", 600), ("mail", 60), ("notifications", 60)):
        if key == "feeds" or engine.enabled("gmail" if key == "mail" else "notifications"):
            worker.add_job(
                engine.discover,
                "interval",
                seconds=seconds,
                args=[key],
                id=key,
                next_run_time=datetime.now().astimezone(),
            )
    return worker


def agent_plist(root):
    return plistlib.dumps(
        {
            "Label": "local.jobpilot.dashboard",
            "ProgramArguments": [sys.executable, "-m", "jobpilot", "serve"],
            "WorkingDirectory": str(root),
            "RunAtLoad": True,
            "KeepAlive": True,
            "ThrottleInterval": 30,
            "Umask": 0o077,
            "StandardErrorPath": str(root / ".jobpilot" / "worker.log"),
        }
    )


def main():
    os.umask(0o077)
    root = Path.cwd()
    parser = ArgumentParser(prog="jobpilot")
    sub = parser.add_subparsers(dest="command")
    server = sub.add_parser("serve", help="Start the dashboard and background runner")
    server.add_argument("--port", type=int, default=8765)
    sub.add_parser("once", help="Check configured sources and drain the queue once")
    sub.add_parser("launch-agent", help="Print a macOS launchd plist for this folder")
    auth = sub.add_parser("gmail-auth")
    auth.add_argument("client", type=Path)
    secret = sub.add_parser("secret")
    secret.add_argument("key", choices=["openai_key", "ntfy_topic", "ntfy_token"])
    token = sub.add_parser("extension-token")
    token.add_argument("--rotate", action="store_true")
    account = sub.add_parser("account")
    account.add_argument("site")
    account.add_argument("username")
    account.add_argument("--generate", action="store_true")
    args = parser.parse_args()
    if args.command == "launch-agent":
        (root / ".jobpilot").mkdir(exist_ok=True)
        sys.stdout.buffer.write(agent_plist(root))
        return
    if args.command == "gmail-auth":
        from .sources import authorize_gmail

        authorize_gmail(get_secret, set_secret, args.client.read_text())
        print("Gmail read-only authorization saved to Keychain.")
        return
    if args.command == "secret":
        set_secret(args.key, getpass.getpass("Value for macOS Keychain: "))
        return
    if args.command == "extension-token":
        token = get_secret("extension_token")
        if args.rotate or not token:
            token = secrets.token_urlsafe(32)
            set_secret("extension_token", token)
        print(token)
        return
    engine = Engine(root)
    if args.command == "account":
        site = origin(args.site)
        ref = "login:" + site
        if args.generate and get_secret(ref):
            parser.error("A password is already stored. Use account without --generate to update it.")
        value = (
            secrets.token_urlsafe(30) + "3!aZ" if args.generate else getpass.getpass("Site password: ")
        )
        set_secret(ref, value)
        with engine.opened() as conn:
            conn.execute("INSERT OR REPLACE INTO accounts VALUES(?,?,?)", (site, args.username, ref))
        print(
            f"Saved {site}. Look up jobpilot-local in Keychain Access to retrieve a generated password."
        )
        return
    if args.command == "once":
        engine.check()
        with engine.opened() as conn:
            print(dict(conn.execute("SELECT status,count(*) FROM applications GROUP BY status")))
        return
    app = create_app(engine=engine)
    worker = scheduler(engine)
    port = getattr(args, "port", 8765)
    print(f"Jobpilot • {engine.config['mode']} • http://127.0.0.1:{port}", flush=True)
    worker.start()
    try:
        serve(app, host="127.0.0.1", port=port, threads=6, max_request_body_size=6 * 1024 * 1024)
    finally:
        worker.shutdown()
