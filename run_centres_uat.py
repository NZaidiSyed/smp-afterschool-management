"""Local-only, synthetic two-centre trial in a fresh disposable database."""
import os
from pathlib import Path
import secrets
import subprocess
import sys

from cryptography.fernet import Fernet
import psycopg
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.rows import dict_row
import pyotp

from centre_admin import provision, account, migrate

ROOT = Path(__file__).resolve().parent
HOME = ROOT / ".localpg"
DB = "smp_centres_demo"
CENTRES = [("maple", "Maple Learning",8787),("cedar","Cedar Academy",8788)]


def main():
    dsn = os.environ["SMP_TEST_POSTGRES_DSN"]
    if conninfo_to_dict(dsn).get("host") != "127.0.0.1":
        raise SystemExit("Loopback test PostgreSQL only.")
    HOME.mkdir(exist_ok=True)
    config = HOME / "trial.json"
    import json
    if not config.exists():
        with psycopg.connect(dsn,autocommit=True) as c:
            c.execute("CREATE DATABASE smp_centres_demo")
        settings = {}
        with psycopg.connect(make_conninfo(dsn,dbname=DB),row_factory=dict_row) as c:
            c.execute("REVOKE CREATE,TEMP ON DATABASE smp_centres_demo FROM PUBLIC")
            c.execute("REVOKE ALL ON SCHEMA public FROM PUBLIC")
            for code,name,port in CENTRES:
                key = Fernet.generate_key().decode()
                password = secrets.token_urlsafe(32)
                provision(c,code,name,password)
                account(c,"manager@example.test",f"Fictional-{code}-2026","Office Manager",key)
                account(c,"owner@example.test",secrets.token_urlsafe(32),"Owner",key,pyotp.random_base32())
                account(c,"teacher@example.test",f"Fictional-{code}-2026","Staff",key)
                c.execute("""INSERT INTO students(organization_id,branch_id,number,student_name,
                    parent_guardian,enrol_date,subjects,rate_type,std_monthly_fee)
                    SELECT organization_id,id,1,%s,'Synthetic parent','2026-05-01',ARRAY['Math'],'R',165 FROM branches""",
                    (code.title()+" Student",))
                settings[code] = {"key":key,"password":password}
        with config.open("x") as f:
            json.dump(settings,f)
    settings = json.loads(config.read_text())
    with psycopg.connect(make_conninfo(dsn,dbname=DB),row_factory=dict_row) as c:
        for code,_,_ in CENTRES:
            migrate(c,code)
            if not c.execute("SELECT 1 FROM app_users WHERE email='admin@example.test'").fetchone():
                account(c,"admin@example.test",f"Fictional-{code}-2026","Admin",settings[code]["key"])
    processes = []
    try:
        for code,name,port in CENTRES:
            origin = "http://127.0.0.1:"+str(port)
            url = make_conninfo(dsn,dbname=DB,user="web_"+code,password=settings[code]["password"])
            env = {k:v for k,v in os.environ.items() if k in
                   ("PATH","SYSTEMROOT","USERPROFILE","TEMP","TMP","APPDATA","LOCALAPPDATA","WINDIR")}
            env.update(CENTRE_DATABASE_DSN=url,CENTRE_CODE=code,CENTRE_ORIGIN=origin,CENTRE_LOCAL_TEST="1",
                       CENTRE_MFA_KEY=settings[code]["key"], PORT=str(port))
            folder = HOME/"operations"/code
            folder.mkdir(parents=True,exist_ok=True)
            with (folder/"server.log").open("ab") as stream:
                processes.append(subprocess.Popen([sys.executable,"centre_server.py"],env=env,cwd=ROOT,
                                                  stdout=stream,stderr=stream))
            print(name,origin,flush=True)
        import time
        import threading
        from trial_monitor import run
        def watch():
            time.sleep(8)
            run()
        monitor = threading.Thread(target=watch,daemon=True)
        monitor.start()
        while all(proc.poll() is None for proc in processes):
            if not monitor.is_alive():
                raise RuntimeError("Local backup and health monitor stopped")
            time.sleep(1)
    finally:
        for proc in processes:
            if proc.poll() is None:
                proc.terminate()
            proc.wait()


if __name__ == "__main__":
    main()
