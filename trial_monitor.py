"""Loopback UAT supervisor. Run only on the synthetic cluster created for this trial."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import time
from urllib.request import build_opener, ProxyHandler

from cryptography.fernet import Fernet
import psycopg
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from centre_backup import snapshot
from centre_admin import MIGRATIONS
from run_centres_uat import HOME, CENTRES, DB


def perform_backup(dsn, code, folder, key, now):
    name = now.strftime("%Y-%m-%d") + "-" + MIGRATIONS[-1].stem
    target = folder / (name + ".enc")
    if target.exists():
        # Check the existing archive once after a restart.
        header, _ = json.loads(Fernet(key).decrypt(target.read_bytes()))
        if header["schema"] != "centre_" + code:
            raise ValueError("Archive does not belong to this centre")
        return
    with psycopg.connect(dsn, connect_timeout=10) as conn:
        payload = snapshot(conn, code, key)
    partial = target.with_suffix(".partial")
    partial.write_bytes(payload)
    header, _ = json.loads(Fernet(key).decrypt(partial.read_bytes()))
    if header["schema"] != "centre_" + code:
        raise ValueError("Archive does not belong to this centre")
    partial.replace(target)


def run(once=False):
    source = os.environ["SMP_TEST_POSTGRES_DSN"]
    if conninfo_to_dict(source).get("host") != "127.0.0.1" or not (HOME/"trial.json").exists():
        raise RuntimeError("Local fictional centre configuration required")
    dsn = make_conninfo(source, dbname=DB)
    # Do not send local traffic to any configured proxy.
    http = build_opener(ProxyHandler({}))
    verified = {}
    while True:
        now = datetime.now(timezone.utc)
        states = {}
        for code, _, port in CENTRES:
            folder = HOME/"operations"/code
            folder.mkdir(parents=True,exist_ok=True)
            state = dict(utc=now.isoformat(), healthy=False, backup_verified=False)
            try:
                with http.open(f"http://127.0.0.1:{port}/healthz",timeout=12) as response:
                    state["healthy"] = json.load(response).get("ok") is True
            except Exception as exc:
                state["health_error"] = type(exc).__name__
            try:
                if verified.get(code) != now.date() or not (folder / (now.strftime("%Y-%m-%d")+"-"+MIGRATIONS[-1].stem+".enc")).exists():
                    # Only for disposable fixtures. Real restore keys must live off-host.
                    keyfile = HOME/(code+".trial-backup-key")
                    if not keyfile.exists():
                        with keyfile.open("xb") as f:
                            f.write(Fernet.generate_key())
                    perform_backup(dsn,code,folder,keyfile.read_bytes(),now)
                    verified[code] = now.date()
                state["backup_verified"] = True
            except Exception as exc:
                state["backup_error"] = type(exc).__name__
            new = folder/"status.tmp"
            new.write_text(json.dumps(state),encoding="utf8")
            new.replace(folder/"status.json")
            if not state["healthy"] or not state["backup_verified"]:
                with (folder/"alerts.log").open("a",encoding="utf8") as output:
                    print(json.dumps(state),file=output)
            states[code] = state
        if once:
            print(json.dumps(states))
            return
        time.sleep(120)


if __name__ == "__main__":
    import sys
    run("--once" in sys.argv)
