"""Disposable Render pilot. Never use with real records or an external database."""
import base64
import json
import pyotp
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile

from cryptography.fernet import Fernet
import psycopg
from psycopg.conninfo import make_conninfo
from psycopg.rows import dict_row
from centre_admin import provision, account

CENTRES = {"maple": "Maple Learning", "cedar": "Cedar Academy"}
ROLES = {"manager": "Office Manager", "admin": "Admin", "teacher": "Staff", "owner": "Owner"}


def seed(c, code, password, key, users):
    provision(c, code, CENTRES[code], password)
    factor = pyotp.random_base32()
    for login, role in ROLES.items():
        account(c, login+"@example.test", secrets.token_urlsafe(32), role, key,
                factor if role == "Owner" else None)
        if not users[login].startswith("$argon2id$"):
            raise ValueError("Expected a password hash")
        c.execute("""UPDATE credentials SET password_hash=%s FROM app_users u
                     WHERE credentials.account=u.id AND u.email=%s""",
                  (users[login], login+"@example.test"))
    c.execute("""INSERT INTO students(organization_id,branch_id,number,student_name,
        parent_guardian,enrol_date,subjects,rate_type,std_monthly_fee)
        SELECT organization_id,id,1,%s,'Synthetic parent','2026-05-01',ARRAY['Math'],'R',165 FROM branches""",
        (code.title()+" Student",))


    public = serialization.load_der_public_key(base64.b64decode(users["public"]))
    encrypted = public.encrypt(factor.encode(),padding.OAEP(
        mgf=padding.MGF1(hashes.SHA256()),algorithm=hashes.SHA256(),label=code.encode()))
    return base64.b64encode(encrypted).decode()


def main():
    import pwd
    if any(os.getenv(k) for k in ("DATABASE_URL","CENTRE_ADMIN_DSN","CENTRE_DATABASE_DSN","CENTRE_LOCAL_TEST")):
        raise RuntimeError("Pilot requires a fresh private cluster")
    code = os.environ["PILOT_CODE"]
    name = CENTRES[code]
    origin = os.environ["RENDER_EXTERNAL_URL"].rstrip("/")
    if not origin.startswith("https://") or not origin.endswith(".onrender.com"):
        raise RuntimeError("Expected a Render HTTPS origin")
    users = json.loads(os.environ.pop("PILOT_VERIFIERS"))
    pg = pwd.getpwnam("postgres")
    web = pwd.getpwnam("nobody")
    root = Path(tempfile.mkdtemp(prefix="pilot-"))
    secret = secrets.token_urlsafe(32)
    pw = root / "pw"
    pw.write_text(secret, encoding="ascii")
    pw.chmod(0o600)
    for p in (root,pw):
        os.chown(p,pg.pw_uid,pg.pw_gid)

    def run(tool,*args):
        subprocess.run(["/usr/lib/postgresql/15/bin/"+tool,"-D",root/"data",*args],
                       check=True, user=pg.pw_uid, group=pg.pw_gid, extra_groups=[],
                       env={"PATH":"/usr/bin:/bin","LANG":"C.UTF-8","HOME":str(root)})
    run("initdb","-U","pilot_admin","-A","scram-sha-256","--pwfile",pw,"-E","UTF8","--locale=C")
    pw.unlink()
    run("pg_ctl","-w","-o",f"-h 127.0.0.1 -k {root} -p 55439 -c shared_buffers=24MB -c max_connections=15","start")
    local = dict(host="127.0.0.1", port=55439, dbname="postgres")
    password = secrets.token_urlsafe(32)
    key = Fernet.generate_key().decode()
    with psycopg.connect(**local,user="pilot_admin",password=secret,row_factory=dict_row) as c:
        c.execute("REVOKE CREATE,TEMP ON DATABASE postgres FROM PUBLIC")
        c.execute("REVOKE ALL ON SCHEMA public FROM PUBLIC")
        envelope = seed(c, code, password, key, users)
    for file in ("centre-login.html","index.html","staff-scheduler.html"):
        path = Path(file)
        html = path.read_text(encoding="utf-8")
        html = html.replace("Centre sign in",name)
        if file == "centre-login.html":
            html = html.replace("</head>",f'<meta name="pilot-envelope" content="{envelope}"></head>')
        start = html.index(">",html.index("<body"))+1
        banner = f"<aside role='alert'><strong>{name} test site &#183; Fictional records only. Data resets on restart.</strong></aside>"
        path.write_text(html[:start]+banner+html[start:],encoding="utf-8")
    os.setgroups([])
    os.setgid(web.pw_gid)
    os.setuid(web.pw_uid)
    os.execve(sys.executable,[sys.executable,"centre_server.py"],dict(
        PATH=os.environ["PATH"],PORT=os.environ.get("PORT","10000"),CENTRE_BIND="0.0.0.0",
        CENTRE_ORIGIN=origin,CENTRE_CODE=code,CENTRE_MFA_KEY=key,SMP_DATA_DIR="/tmp",
        CENTRE_DATABASE_DSN=make_conninfo(**local,user="web_"+code,password=password)))


if __name__ == "__main__":
    main()
