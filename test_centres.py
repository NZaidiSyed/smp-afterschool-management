"""Run only on a disposable local cluster with CREATEDB and CREATEROLE."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from http.client import HTTPConnection, HTTPSConnection
import tempfile
from trial_tls import configure_test_tls
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import time
import unittest
import uuid

from cryptography.fernet import Fernet
import psycopg
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.rows import dict_row
import pyotp

from centre_admin import account, migrate, provision

DSN = os.getenv("SMP_TEST_POSTGRES_DSN")
ROOT = Path(__file__).parent


def port():
    with closing(socket.socket()) as sock:
        sock.bind(("127.0.0.1",0))
        return sock.getsockname()[1]


@unittest.skipUnless(DSN, "Requires a disposable local PostgreSQL cluster")
class Centres(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if conninfo_to_dict(DSN).get("host") != "127.0.0.1":
            raise RuntimeError("Use a loopback test database")
        suffix = secrets.token_hex(5)
        cls.database = "uat_"+suffix
        cls.codes = ["maple_"+suffix,"cedar_"+suffix]
        cls.admin = make_conninfo(DSN, dbname=cls.database)
        cls.apps = []
        with psycopg.connect(DSN,autocommit=True) as root:
            root.execute("CREATE DATABASE "+cls.database)
        cls.addClassCleanup(cls.cleanup)
        with psycopg.connect(cls.admin) as c:
            c.execute("REVOKE ALL ON SCHEMA public FROM PUBLIC")
            c.execute("REVOKE CREATE,TEMP ON DATABASE "+cls.database+" FROM PUBLIC")
        for code in cls.codes:
            pwd, secret = secrets.token_urlsafe(32), pyotp.random_base32()
            key, dbpwd = Fernet.generate_key(), secrets.token_urlsafe(32)
            with psycopg.connect(cls.admin,row_factory=dict_row) as c:
                provision(c,code,code,dbpwd)
                account(c,"same@example.test",pwd,"Owner",key,secret)
                account(c,"manager@example.test",pwd,"Office Manager",key)
                account(c,"teacher@example.test",pwd,"Staff",key)
                migrate(c,code)
            dsn = make_conninfo(cls.admin,user="web_"+code,password=dbpwd)
            p = port()
            origin = "http://127.0.0.1:"+str(p)
            env = dict(os.environ, CENTRE_LOCAL_TEST="1", PORT=str(p), CENTRE_DATABASE_DSN=dsn,
                       CENTRE_MFA_KEY=key.decode(), CENTRE_ORIGIN=origin,CENTRE_CODE=code)
            tls_context = None
            if code == cls.codes[1]:
                temp = tempfile.TemporaryDirectory()
                cls.addClassCleanup(temp.cleanup)
                origin = "https://127.0.0.1:"+str(p)
                env.update(CENTRE_LOCAL_TEST="0",CENTRE_ORIGIN=origin)
                tls_context = configure_test_tls(Path(temp.name),env)
            for k in ("SMP_TEST_POSTGRES_DSN","CENTRE_ADMIN_DSN","DATABASE_URL","SUPABASE_DB_URL"):
                env.pop(k,None)
            proc = subprocess.Popen([sys.executable,"centre_server.py"],cwd=ROOT,env=env)
            row = dict(port=p,proc=proc,tls=tls_context,dsn=dsn,origin=origin,password=pwd,secret=secret,code=code)
            cls.apps.append(row)
            for _ in range(200):
                try:
                    cls.request(row,"GET","/healthz")
                    break
                except OSError:
                    if proc.poll() is not None:
                        raise RuntimeError("Centre failed to start")
                    time.sleep(.1)
            cls.request(row,"POST","/api/login",dict(email="same@example.test",password=pwd),401)
            creds = dict(email="same@example.test",password=pwd,otp=pyotp.TOTP(secret).now())
            cls.request(row,"POST","/api/login",creds)
            cls.request(row,"POST","/api/login",creds,401)
            student = dict(student_name=code,parent_guardian="Synthetic",status="C",subjects="Math",
                           enrol_date="2026-05-01",rate_type="R")
            row["id"] = json.loads(cls.request(row,"POST","/api/students",student))["id"]
        cls.a, cls.b = cls.apps

    @classmethod
    def cleanup(cls):
        for row in cls.apps:
            row["proc"].terminate()
            row["proc"].wait(timeout=10)
        with psycopg.connect(DSN,autocommit=True) as root:
            root.execute("DROP DATABASE "+cls.database+" WITH (FORCE)")
            for code in cls.codes:
                root.execute("DROP ROLE IF EXISTS web_"+code)

    @staticmethod
    def request(row,method,path,data=None,status=200,**extra):
        headers = {"Origin":row["origin"], "Cookie":row.get("cookie",""),"Content-Type":"application/json",**extra}
        conn = (HTTPSConnection("127.0.0.1",row["port"],context=row["tls"],timeout=35)
                if row["tls"] else HTTPConnection("127.0.0.1",row["port"],timeout=35))
        with closing(conn) as client:
            client.request(method,path,json.dumps(data) if data is not None else None,headers)
            resp = client.getresponse()
            body = resp.read()
            if resp.status != status:
                raise AssertionError((path,status,resp.status,body[:100]))
            if row["tls"] and not resp.getheader("Strict-Transport-Security"):
                raise AssertionError("Missing HSTS header on TLS service")
            if resp.getheader("Set-Cookie"):
                flags = resp.getheader("Set-Cookie").split("; ")
                if row["tls"] and not {"Secure","HttpOnly","SameSite=Strict","Path=/"} <= set(flags):
                    raise AssertionError("Missing session cookie protection")
                row["cookie"] = resp.getheader("Set-Cookie").split(";")[0]
            return body

    def test_parallel_reads(self):
        def check(row):
            other = self.a if row is self.b else self.b
            for path in ["/api/bootstrap","/api/export","/api/export/roster.csv","/api/export/fee-tracker.csv"]:
                payload = self.request(row,"GET",path)
                self.assertIn(row["code"].encode(),payload)
                self.assertNotIn(other["code"].encode(),payload)
        with ThreadPoolExecutor(2) as pool:
            list(pool.map(check,self.apps))

    def test_separate_accounts(self):
        for row,other in [(self.a,self.b),(self.b,self.a)]:
            self.request(row,"POST","/api/login",dict(email="same@example.test",password=other["password"],
                otp=pyotp.TOTP(other["secret"]).now()),401)
            self.request(row,"GET","/api/bootstrap",status=401,Cookie="")
            foreign = row["cookie"].split("=")[0]+"="+other["cookie"].split("=",1)[1]
            self.request(row,"GET","/api/export",status=401,Cookie=foreign)
            self.request(row,"GET","/api/export?schema="+other["code"],status=403)
            self.request(row,"GET","/api/bootstrap",status=403,**{"X-Organization-Id":other["code"]})
            self.request(row,"POST","/api/students",{"organisation":"demo","tenant_id":other["code"]},400)
            self.request(row,"GET","/api/staffbase/staff",status=403)
            self.assertNotIn(other["code"].encode(),self.request(row,"GET","/api/bootstrap?search="+other["code"]))

    def test_foreign_ids(self):
        for row,other in [(self.a,self.b),(self.b,self.a)]:
            target = "/api/students/"+other["id"]
            self.request(row,"PUT",target,{"student_name":"Different"},404)
            self.request(row,"DELETE",target,{},404)
            self.request(row,"PUT","/api/payments/"+other["id"]+"/Dec-26",{"amount":80},404)
            self.assertIn(other["code"].encode(),self.request(other,"GET","/api/export/roster.csv"))

    def test_role_permissions(self):
        row = self.a.copy()
        self.request(row,"POST","/api/login",dict(email="manager@example.test",password=row["password"]))
        self.request(row,"DELETE","/api/students/"+row["id"],{},403)
        self.request(row,"POST","/api/settings",{},403)
        old = row["cookie"]
        self.request(row,"POST","/api/logout",{})
        self.request(row,"GET","/api/bootstrap",status=401,Cookie=old)

    def test_database_roles(self):
        for row,other in [(self.a,self.b),(self.b,self.a)]:
            with psycopg.connect(row["dsn"]) as c:
                self.assertFalse(c.execute("SELECT has_schema_privilege(%s,'USAGE')",
                                            ("centre_"+other["code"],)).fetchone()[0])
                self.assertEqual(c.execute("SELECT count(*) FROM students").fetchone()[0],1)
                self.assertGreater(c.execute("SELECT count(*) FROM security_events").fetchone()[0],0)

    def test_scheduler_and_messages(self):
        for row,other in [(self.a,self.b),(self.b,self.a)]:
            self.request(row,"GET","/api/scheduling",status=400)
            self.request(row,"GET","/api/scheduling?week_start=2026-12-07")
            self.request(row,"GET","/api/staff-attendance/ledger?start=2026-12-01&end=2026-12-07")
            self.request(row,"GET","/staff-scheduler.html")
            inbox = self.request(row,"GET","/api/scheduling/messages")
            self.assertNotIn(other["code"].encode(),inbox)
            self.request(row,"POST","/api/scheduling/messages",{
                "title":row["code"], "body":"Synthetic staff notice", "recipients":"all", "request_id":str(uuid.uuid4())})
        for row,other in [(self.a,self.b),(self.b,self.a)]:
            teacher = row.copy()
            self.request(teacher,"POST","/api/login",dict(email="teacher@example.test",password=row["password"]))
            self.request(teacher,"GET","/api/bootstrap",status=403)
            self.request(teacher,"GET","/api/export",status=403)
            notices = self.request(teacher,"GET","/api/scheduling?week_start=2026-12-07")
            self.assertNotIn(other["code"].encode(),notices)
            self.assertIn(row["code"].encode(),notices)

    def test_expiry_and_limit(self):
        row = self.b.copy()
        self.request(row,"POST","/api/login",dict(email="manager@example.test",password=row["password"]))
        with psycopg.connect(row["dsn"]) as c:
            c.execute("UPDATE web_sessions SET expires=now() WHERE account IN (SELECT id FROM app_users WHERE role='Office Manager')")
        self.request(row,"GET","/api/bootstrap",status=401)
        for i in range(6):
            self.request(row,"POST","/api/login",{"email":"unknown@example.test","password":"wrong"},429 if i==5 else 401)

    def test_signed_in_pages(self):
        for row in self.apps:
            login = self.request(row,"GET","/",Cookie="")
            for marker in (b"centre-login.js", b"/styles.css", b'auth-card', b'showLogin', b'showSignup', b'Welcome to KUMON SMP Program'):
                self.assertIn(marker,login)
            for marker in (b"googleLogin", b"staffbase.html", b"{{centre}}"):
                self.assertNotIn(marker,login)
            scheduler = self.request(row,"GET","/staff-scheduler.html")
            self.assertIn(b"changeModule",scheduler)
            self.assertIn(b"centreLogout",scheduler)
            page = self.request(row,"GET","/")
            self.assertIn(b"centre-session",page)
            self.assertIn(b"choiceStudentAdmin",page)
            self.assertIn(b"choiceStaffAdmin",page)
            self.assertNotIn(b"cdn.jsdelivr",page)
            self.assertNotIn(b"org-uat",page)
            self.assertIn(b"centre_session",self.request(row,"GET","/api/config"))
            self.request(row,"GET","/api/attendance")
            self.request(row,"GET","/api/expenses")
            self.request(row,"GET","/api/dashboard?month=Dec-26")
            self.request(row,"GET","/api/users",status=403)

    def test_legacy_rehearsal(self):
        from trial_migration import rehearse
        from decimal import Decimal
        self.assertEqual(rehearse(self.admin,self.codes),[Decimal("35.20"), Decimal("55.20")])

    def test_z_restore(self):
        from centre_backup import snapshot, restore
        key = Fernet.generate_key()
        a,b = self.apps
        with psycopg.connect(self.admin) as c:
            archive = snapshot(c,a["code"],key)
        with self.assertRaises(ValueError), psycopg.connect(self.admin) as c:
            restore(c,b["code"],key,archive)
        with psycopg.connect(a["dsn"]) as c:
            c.execute("UPDATE students SET student_name='Changed'")
        with psycopg.connect(self.admin) as c:
            restore(c,a["code"],key,archive)
        self.request(a,"GET","/api/bootstrap",status=401)
        with psycopg.connect(a["dsn"]) as c:
            self.assertEqual(c.execute("SELECT student_name FROM students").fetchone()[0],a["code"])
        self.assertIn(b["code"].encode(),self.request(b,"GET","/api/export/roster.csv"))

    def test_onboarding(self):
        payload = dict(role="Office Assistant",email="newperson@example.test",display_name="Fictional Assistant")
        temp = self.a.copy()
        invite = json.loads(self.request(self.a,"POST","/api/users",payload))
        creds = dict(email=payload["email"],password=secrets.token_urlsafe(20),code=invite["activation"])
        self.request(self.b,"POST","/api/activate",creds,403)
        self.request(temp,"POST","/api/activate",creds)
        self.request(temp,"POST","/api/activate",creds,403)
        creds.pop("code")
        self.request(temp,"POST","/api/login",creds)
        self.request(temp,"POST","/api/users",payload,403)
        self.request(temp,"GET","/api/export",status=403)
        users = json.loads(self.request(self.a,"GET","/api/bootstrap"))["users"]
        path = "/api/users/"+next(u["id"] for u in users if u["email"]==payload["email"])
        self.request(self.a,"PUT",path,dict(payload,role="Owner"),403)
        reset = json.loads(self.request(self.a,"PUT",path,dict(payload,invite=True)))
        self.request(temp,"GET","/api/bootstrap",status=401)
        creds["password"]=secrets.token_urlsafe(24)
        self.request(temp,"POST","/api/activate",dict(creds,code=reset["activation"]))
        self.request(temp,"POST","/api/login",creds)
        self.request(self.a,"PUT",path,dict(payload,active="0"))
        self.request(temp,"GET","/api/bootstrap",status=401)
        self.request(temp,"POST","/api/login",creds,401)

    def test_schedule_csv(self):
        import base64
        csv = b"Staff Name,Date,Start,End,Type,Location\nteacher,2026-12-08,3:30pm,7:30pm,Teaching,Room 1\n"
        payload = dict(file_b64=base64.b64encode(csv).decode(),filename="sample.csv",target_month="2026-12")
        self.request(self.a,"POST","/api/scheduling/import-preview",payload)
        self.request(self.a,"POST","/api/scheduling/import",payload)
        self.request(self.a,"POST","/api/scheduling/import",dict(payload,filename="sample.xlsx"),415)
