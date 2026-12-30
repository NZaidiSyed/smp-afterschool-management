"""Single-centre server. Credentials and schema are fixed before listening."""
import json
import logging
import mimetypes
import os
import re
import threading
import ssl
from http.cookies import SimpleCookie
from urllib.parse import parse_qs, urlparse

from cryptography.fernet import Fernet
from psycopg_pool import ConnectionPool
from psycopg.conninfo import conninfo_to_dict
from psycopg.rows import dict_row

import app
from centre_accounts import create_or_update, activate
import psycopg
from centre_admin import names, MIGRATIONS
from centre_auth import digest, event, login, session

ASSETS = {"centre-logout.js","staff-scheduler.css","staff-scheduler.js","app.js","styles.css","attendance-ui.js","student-navigation.js","schedule-time.js",
          "camera-scanner.js","vendor/zxing-library-0.21.3.min.js","centre-login.js","centre-login.css"}
UUID = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
RULES = [
    ("GET",r"staff-attendance/(?:ledger|export\.csv)", "manage_staff"),
    ("POST",r"staff-attendance/(?:correct|approve)", "manage_staff"),
    ("GET", r"scheduling(?:/messages|/availability/month|/month|/calendar\.ics)?", "manage_staff"),
    ("POST", r"scheduling/(?:[a-z-]+/?[a-z-]*)", "manage_staff"),
    ("GET", r"bootstrap|dashboard", "view"),
    ("GET", r"export(?:/roster\.csv|/fee-tracker\.csv)?", "manage_students"),
    ("GET", r"expenses", "manage_payments"),
    ("GET", r"attendance(?:/[a-z-]+)?", "manage_students"),
    ("POST", r"attendance/[a-z-]+|students|batch", "manage_students"),
    ("POST", r"settings|rates|discounts", "manage_settings"),
    ("POST", r"expenses|payments/verify-pad|(?:reconciliation|fee-import)/(?:preview|apply)", "manage_payments"),
    ("PUT", "students/"+UUID+r"(?:/restore)?", "manage_students"),
    ("PUT", "payments/"+UUID+r"/[A-Za-z]{3}-[0-9]{2}", "manage_payments"),
    ("DELETE", "students/"+UUID, "delete_records"),
    ("PUT", "(?:rates|discounts)/"+UUID, "manage_settings"),
    ("DELETE", "(?:rates|discounts)/"+UUID, "manage_settings"),
]
RESERVED = {"centre","center","tenant","org","organization","schema","schemaname",
            "centreid","centerid","tenantid","orgid","organizationid","branchid"}


def selector(value):
    if isinstance(value, dict):
        return any(re.sub("[^a-z]", "", k.lower()) in RESERVED or selector(v) for k,v in value.items())
    return isinstance(value, list) and any(map(selector,value))


def configure():
    schema, role = names(os.environ["CENTRE_CODE"])
    dsn = os.environ["CENTRE_DATABASE_DSN"]
    origin = os.environ["CENTRE_ORIGIN"]
    url = urlparse(origin)
    local = os.getenv("CENTRE_LOCAL_TEST") == "1"
    if (url.scheme != ("http" if local else "https") or not url.hostname or
            (local and url.hostname != "127.0.0.1") or origin != f"{url.scheme}://{url.netloc}" or url.username):
        raise RuntimeError("Set one HTTPS origin, or loopback in test mode")
    opts = conninfo_to_dict(dsn)
    if opts.get("host") != "127.0.0.1" and opts.get("sslmode") != "verify-full":
        raise RuntimeError("Remote PostgreSQL requires verified TLS")
    if os.getenv("CENTRE_ADMIN_DSN") or app.DATABASE_URL:
        raise RuntimeError("Remove legacy and migration credentials")

    pool = ConnectionPool(dsn, min_size=1, max_size=5, timeout=25, check=ConnectionPool.check_connection,
        kwargs=dict(row_factory=dict_row, connect_timeout=20,
                    options=f"-c search_path={schema} -c statement_timeout=15000"))
    connect = pool.connection
    with connect() as c:
        check = c.execute("""SELECT current_user AS who, current_schema() AS namespace,
            rolsuper OR rolcreaterole OR rolcreatedb OR rolbypassrls OR rolreplication
            OR has_schema_privilege(current_schema(),'CREATE')
            OR has_database_privilege(current_database(),'CREATE,TEMP')
            OR EXISTS(SELECT FROM pg_namespace WHERE nspname<>current_schema()
               AND nspname NOT LIKE 'pg_%' AND nspname<>'information_schema'
               AND has_schema_privilege(oid,'USAGE,CREATE'))
            OR EXISTS(SELECT FROM pg_auth_members WHERE member=(SELECT oid FROM pg_roles WHERE rolname=current_user))
            AS unsafe FROM pg_roles WHERE rolname=current_user""").fetchone()
        if check["who"] != role or check["namespace"] != schema or check["unsafe"]:
            raise RuntimeError("Check database role, schema and PUBLIC privileges")
        versions = [r["name"] for r in c.execute("SELECT name FROM schema_versions ORDER BY name")]
        if versions != [m.name for m in MIGRATIONS]:
            raise RuntimeError("Apply centre migrations first")
        org, = c.execute("SELECT id::text AS id FROM organizations").fetchall()
    import staff_attendance
    staff_attendance.managed_schema = True
    app.PG_MODE = True
    app.SMP_ORGANIZATION_ID = org["id"]
    app.centre_connection = connect
    return origin, local, Fernet(os.environ["CENTRE_MFA_KEY"])


class Handler(app.Handler):
    timeout = 30
    server_version = "SMP"
    sys_version = ""

    def log_message(self, *args):
        pass  # Do not log URLs, account details, tokens or payloads.

    def end_headers(self):
        self.send_header("X-Content-Type-Options","nosniff")
        self.send_header("Referrer-Policy","no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'")
        if not self.server.local:
            self.send_header("Strict-Transport-Security","max-age=31536000")
        if hasattr(self,"cookie"):
            self.send_header("Set-Cookie",self.cookie)
        super().end_headers()

    def send_response(self, code, message=None):
        self.status = code
        super().send_response(code, message)

    def send_json(self, payload, status=200):
        if status >= 500:
            payload = {"error":"Centre service error"}
        if isinstance(payload,dict) and "current_user" in payload:
            if not self.require_permission("manage_users", False):
                for name in ("users","audit_logs","subscriptions"):
                    payload[name] = []
        super().send_json(payload,status)

    def require_auth(self):
        return bool(self.auth_access)

    def require_permission(self, permission, send_error=True):
        return super().require_permission(permission, send_error)

    def read_json(self):
        return self.body

    def asset(self, name):
        data = (app.ROOT / name).read_bytes()
        if name == "staff-scheduler.html":
            data = re.sub(rb'<h2>Upload schedule workbook.*?<input id="importFile"[^>]*>',
                          b'<h2>Upload a CSV schedule</h2><p>Use Staff Name, Date, Start, End, Type and Location columns.</p><label>Schedule CSV<input id="importFile" type="file" accept=".csv" required>',data)
            data = re.sub(rb'<label class="checkbox"><input id="importCreateStaff".*?</label>',b'<input type="hidden" id="importCreateStaff"><p>CSV only. Enrol every staff member before importing.</p>',data)
            data = re.sub(rb'<label class="checkbox"><input id="importAutoAvail".*?</label>',b'<input type="hidden" id="importAutoAvail">',data)
            data = data.replace(b'id="loginOpen"',b'id="loginOpen" hidden')
        if name in ("centre-login.html", "staff-scheduler.html"):
            import html
            with app.db() as conn:
                centre = html.escape(conn.execute("SELECT name FROM organizations").fetchone()["name"])
            # Reuse the same branding and account controls as the main site.
            main = (app.ROOT / "index.html").read_text(encoding="utf-8")
            heading = main[main.index('<header class="topbar">'):main.index('<div class="header-actions">')]
            heading = heading.replace(">Learning Centre<", ">" + centre + "<")
            if name == "centre-login.html":
                intro = main[main.index('<p class="eyebrow">Secure Centre Access'):main.index('<div id="loginPanel"')]
                data = data.replace(b"<!--branding-->",(heading+"</header>").encode())
                data = data.replace(b"<!--access-->",intro.encode()).replace(b"{{centre}}",centre.encode())
            else:
                user = self.auth_access
                actions = main[main.index('<div id="accountStatus"'):main.index('<div class="auth-actions">')]
                actions = actions.replace("account-card collapsed","account-card").replace("Not signed in",html.escape(user["email"]))
                actions = actions.replace('<em id="accountRole"></em>', '<em id="accountRole">'+html.escape(user["role"])+'</em>')
                switch = '' if user["role"] == "Staff" else '<button class="ghost header-signout" id="changeModule">Change Module</button>'
                bar = ('<div id="centreHeader"><template shadowrootmode="open"><link rel="stylesheet" href="/styles.css">'
                       +heading+'<div class="header-actions">'+actions+'<div class="auth-actions">'+switch+
                       '<button class="ghost header-signout" id="centreLogout">Sign Out</button></div></div></header></template></div>'
                       '<script src="/centre-logout.js" defer></script>')
                data = data.replace(b"<body>",b"<body>"+bar.encode(),1)
        if name.endswith(".html") and (self.server.local or os.getenv("CENTRE_PILOT")=="1"):
            notice = b'Fictional records only.' + (b' Data resets on restart.' if not self.server.local else b'')
            if name == "centre-login.html":
                data = data.replace(b'<!--notice-->',b'<p class="auth-small-note">'+notice+b'</p>')
            else:
                data = data.replace(b'SMP - After School Management Program',b'SMP - After School Management Program &middot; '+notice,1)
        if name == "index.html":
            data = data.replace(b"<head>", b'<head><meta name="centre-session">')
            data = re.sub(rb'<script>.*?</script>|<script src="https:.*?</script>|<link rel="manifest".*?>',
                          b'',data,flags=re.S)
        self.send_response(200)
        self.send_header("Content-Type",mimetypes.guess_type(name)[0] or "application/octet-stream")
        self.send_header("Content-Length",str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def reject(self, status=403):
        self.send_json({"ok":False,"error":"Access denied" if status != 401 else "Sign in required"},status)

    def route(self):
        origin = self.server.origin
        if self.headers.get("Host") != urlparse(origin).netloc:
            return self.reject()
        if not self.server.local and not isinstance(self.connection, ssl.SSLSocket) and self.headers.get("X-Forwarded-Proto") != "https":
            return self.reject()
        parsed = urlparse(self.path)
        path = parsed.path
        if self.headers.get("Authorization") or parsed.params or parsed.netloc or parsed.scheme or selector(parse_qs(parsed.query, keep_blank_values=True)):
            return self.reject()
        if any(k.lower().startswith(("x-org","x-schema","x-cent","x-tenant","x-branch")) for k in self.headers):
            return self.reject()
        if self.command == "GET" and path[1:] in ASSETS:
            return self.asset(path[1:])
        if self.command == "GET" and path == "/healthz":
            with app.db() as c:
                c.execute("SELECT 1 FROM schema_versions")
            return self.send_json({"ok":True})
        if self.command != "GET":
            if self.headers.get("Origin") != origin or self.headers.get("Transfer-Encoding"):
                return self.reject()
            size = int(self.headers.get("Content-Length",0))
            if not 0 <= size <= (4096 if path == "/api/login" else 4_000_000):
                return self.reject(413)
            if size and self.headers.get_content_type() != "application/json":
                return self.reject(415)
            self.body = json.loads(self.rfile.read(size)) if size else {}
            if not isinstance(self.body,dict) or selector(self.body):
                return self.reject(400)
        cookie_name = "test_"+os.environ["CENTRE_CODE"] if self.server.local else "__Host-centre"
        flags = "; HttpOnly; SameSite=Strict; Path=/" + ("" if self.server.local else "; Secure")
        jar = SimpleCookie(self.headers.get("Cookie",""))
        token = jar[cookie_name].value if cookie_name in jar else ""
        if path == "/api/activate" and self.command == "POST":
            with app.db() as c:
                activate(c,self.body)
            return self.send_json({"ok":True})
        if path == "/api/login" and self.command == "POST":
            with app.db() as c:
                status, new = login(c,self.body,self.server.key)
            if not new:
                return self.reject(status)
            self.cookie = f"{cookie_name}={new}" + flags
            return self.send_json({"ok":True})
        with app.db() as c:
            self.auth_access = session(c,token) if token else None
        if path in ("/","/index.html") and self.command == "GET":
            if self.auth_access and self.auth_access["role"] == "Staff":
                return self.asset("staff-scheduler.html")
            return self.asset("index.html" if self.auth_access else "centre-login.html")
        if not self.auth_access or self.auth_access["organization_id"] != app.SMP_ORGANIZATION_ID:
            return self.reject(401)
        self.auth_user = self.auth_access
        self.actor = self.auth_access["id"]
        user_path = re.fullmatch("/api/users/("+UUID+")",path)
        if (path == "/api/users" and self.command == "POST") or (user_path and self.command == "PUT"):
            if not self.require_permission("manage_users"):
                return
            with app.db() as c:
                result = create_or_update(c,self.auth_access,self.body,user_path[1] if user_path else None)
            return self.send_json(result)
        if path == "/api/logout" and self.command == "POST":
            with app.db() as c:
                c.execute("DELETE FROM web_sessions WHERE digest=%s",(digest(token),))
            self.cookie = f"{cookie_name}=; Max-Age=0" + flags
            return self.send_json({"ok":True})
        if self.command == "GET" and path == "/staff-scheduler.html":
            if self.auth_access["role"] == "Staff" or self.require_permission("manage_staff"):
                return self.asset("staff-scheduler.html")
            return
        if path == "/api/config" and self.command == "GET":
            return self.send_json({"centre_session":True,"email":self.auth_user["email"],"auth_required":True})
        permission = next((perm for method,pattern,perm in RULES if self.command == method
                           and re.fullmatch("/api/(?:"+pattern+")",path)),None)
        if path.startswith("/api/scheduling/import"):
            if self.command != "POST" or not self.require_permission("manage_staff",False):
                return self.reject()
            # Only import for staff already enrolled in this centre.
            if not str(self.body.get("filename","")).lower().endswith(".csv"):
                return self.reject(415)
            self.body["create_missing_staff"] = False
            self.body["auto_availability"] = False
        if self.auth_access["role"] == "Staff" and path.startswith("/api/scheduling") and permission == "manage_staff":
            permission = "view"  # Scheduler enforces linked staff permissions and manager-only operations.
        elif self.auth_access["role"] not in {"Owner","Admin","Office Manager","Office Assistant"}:
            return self.reject()
        if not permission:
            return self.reject()
        if permission != "view" and not self.require_permission(permission,False):
            return self.reject()
        self.action = self.command + " " + path.split("/")[2]
        match = re.match(r"/api/(?:students|payments)/("+UUID+")",path)
        if match:
            with app.db() as c:
                if not c.execute("SELECT 1 FROM students WHERE id=%s",(match[1],)).fetchone():
                    return self.reject(404)
        return getattr(super(),"do_"+self.command)()

    def dispatch(self):
        self.status = None
        self.actor = None
        self.action = self.command
        try:
            self.route()
        except PermissionError:
            self.reject()
        except psycopg.errors.UniqueViolation:
            self.reject(409)
        except (ValueError,UnicodeError):
            if self.status is None:
                self.reject(400)
        except Exception:
            if self.status is None:
                self.reject(500)
        finally:
            if self.actor:
                with app.db() as c:
                    event(c,self.actor,self.action,self.status or 500)
            if not self.status or self.status >= 500:
                logging.error("centre_request_failed action=%s",self.action)

    do_GET = do_POST = do_PUT = do_DELETE = do_HEAD = dispatch


if __name__ == "__main__":
    origin, local, key = configure()
    address = "127.0.0.1" if local else os.environ.get("CENTRE_BIND","127.0.0.1")
    port = int(os.environ.get("PORT",8765))
    with app.ThreadingHTTPServer((address,port),Handler) as http:
        if os.environ.get("CENTRE_TLS_CERT") or os.environ.get("CENTRE_TLS_KEY"):
            if local:
                raise RuntimeError("Set an HTTPS origin when using a TLS certificate")
            tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            tls.minimum_version = ssl.TLSVersion.TLSv1_2
            tls.load_cert_chain(os.environ["CENTRE_TLS_CERT"],os.environ["CENTRE_TLS_KEY"])
            http.socket = tls.wrap_socket(http.socket,server_side=True,do_handshake_on_connect=False)
        http.origin, http.local, http.key = origin,local,key
        stop = threading.Event()
        threading.Thread(target=app.attendance_maintenance,args=(stop,),daemon=True).start()
        try:
            http.serve_forever()
        finally:
            stop.set()
