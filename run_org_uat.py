"""Loopback-only SMP organization acceptance environment. No cloud connections."""
import argparse
from contextlib import contextmanager
import os
from pathlib import Path
import re
import secrets
from urllib.parse import urlparse

import app

CENTRES = {
    "maple": ("Maple Learning", ["Maple Avery", "Maple Sam"]),
    "cedar": ("Cedar Academy", ["Cedar Jordan"]),
}
PROFILES = {
    "alex": ("Alex", {"maple": "Owner", "cedar": "Office Manager"}),
    "taylor": ("Taylor", {"maple": "Office Manager"}),
}
ASSETS = {"/", "/index.html", "/styles.css", "/app.js", "/schedule-time.js",
          "/student-navigation.js", "/manifest.json", "/camera-scanner.js",
          "/attendance-ui.js", "/vendor/zxing-library-0.21.3.min.js", "/org-uat.js"}
ROUTES = {
    "GET": r"/api/(bootstrap|dashboard|expenses|export(/(roster|fee-tracker)\.csv)?)",
    "POST": r"/api/(students|expenses|settings|payments/verify-pad)",
    "PUT": r"/api/(students/\d+(/restore)?|payments/\d+/[^/]+)",
    "DELETE": r"/api/students/\d+",
}


@contextmanager
def database(path):
    token = app.request_database.set(path)
    try:
        yield
    finally:
        app.request_database.reset(token)


def seed(home):
    if (app.PG_MODE or app.SUPABASE_REQUIRE_AUTH or app.WORKBOOK.exists()
            or any(os.getenv(k) for k in ("SUPABASE_URL", "SUPABASE_ANON_KEY",
                                          "DATABASE_URL", "SUPABASE_DB_URL", "SMP_ORGANIZATION_ID"))):
        raise RuntimeError("Use a clean UAT checkout without a workbook or cloud configuration.")
    home.mkdir(parents=True, exist_ok=True)
    app.BACKUP_DIR = home / "unused-backups"
    paths = {}
    for key, (name, students) in CENTRES.items():
        path = home / (key + ".sqlite3")
        paths[key] = path
        # Startup only. Never switch process globals while handling requests.
        original = app.DB
        try:
            app.DB = path
            app.init_db()
        finally:
            app.DB = original
        with database(path):
            with app.db() as conn:
                app.ensure_staff_tables(conn)
            app.ensure_meta_defaults()
            with app.db() as conn:
                app.ensure_access_tables(conn)
                app.ensure_pending_status_columns(conn)
                app.ensure_attendance_schema(conn, False)
                if app.scheduling_enabled():
                    app.ensure_scheduler_schema(conn, False)
                if conn.execute("SELECT 1 FROM app_meta WHERE key='org_uat_seed'").fetchone():
                    continue
                conn.executemany("INSERT OR REPLACE INTO app_meta(key,value) VALUES (?,?)",
                                 [("institution_name", name), ("center_setup_completed", "1"),
                                  ("institution_details", "Synthetic UAT records only"),
                                  ("institution_phone", ""), ("org_uat_seed", key)])
                conn.execute("UPDATE organizations SET name=?", (name,))
                conn.execute("UPDATE branches SET name=?", (name + " Central",))
                conn.execute("UPDATE users SET active=0 WHERE email='admin@local.smp'")
                for profile, (label, roles) in PROFILES.items():
                    if key in roles:
                        conn.execute("INSERT INTO users(email,display_name,role,active) VALUES (?,?,?,1)",
                                     (profile + "@org.test", label, roles[key]))
                for student in students:
                    data = app.normalize_student(dict(student_name=student, status="C",
                        enrol_date="2026-05-01", subjects="Math", rate_type="R",
                        parent_guardian="Test Family"))
                    app.insert_student_record(conn, data, app.next_student_number(conn), "uat")
    return paths


class OrganizationHandler(app.Handler):
    def require_auth(self):
        # dispatch() verifies the fixture identity and membership before routing.
        return bool(getattr(self, "auth_access", None))

    def membership(self, profile, key):
        path = self.server.paths.get(key)
        if not path or not path.is_file():
            return None
        with database(path), app.db() as conn:
            return app.get_user_access(conn, {"email": profile + "@org.test"})

    def dispatch(self):
        if self.headers.get("Host") != "127.0.0.1:" + str(self.server.server_port):
            return self.send_error(403)
        path = urlparse(self.path).path
        if self.command == "GET" and path in ASSETS:
            if path in ("/", "/index.html"):
                html = (app.ROOT / "index.html").read_text(encoding="utf8")
                html = re.sub(r'<script src="https://cdn.jsdelivr.net/[^"]+"></script>',
                              '<script src="/org-uat.js"></script>', html)
                data = html.encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                return self.wfile.write(data)
            return super().do_GET()
        if self.command == "GET" and path == "/api/config":
            profile = self.headers.get("X-UAT-Profile", "alex")
            if profile not in PROFILES:
                return self.send_json({"error": "Unknown test profile"}, 403)
            choices = []
            for key, (name, _) in CENTRES.items():
                access = self.membership(profile, key)
                if access:
                    choices.append(dict(id=key, name=name, role=access["role"]))
            return self.send_json(dict(auth_required=False, database="sqlite", organizations=choices,
                profiles={k: v[0] for k, v in PROFILES.items()}, profile=profile,
                token=self.server.tokens[profile]))
        if not re.fullmatch(ROUTES.get(self.command, r"(?!)"), path):
            return self.send_json({"ok": False, "error": "Outside this organization trial"}, 404)
        profile = next((p for p, token in self.server.tokens.items()
                        if self.headers.get("Authorization") == "Bearer " + token), None)
        if not profile:
            return self.send_json({"ok": False, "error": "Select a test profile"}, 401)
        key = self.headers.get("X-Organization-Id")
        self.auth_access = self.membership(profile, key)
        if not self.auth_access:
            return self.send_json({"ok": False, "error": "No active membership"}, 403)
        self.auth_user = {"email": self.auth_access["email"]}
        with database(self.server.paths[key]):
            return getattr(super(), "do_" + self.command)()

    do_GET = do_POST = do_PUT = do_DELETE = do_HEAD = dispatch


def server(home, port):
    paths = seed(home)
    http = app.ThreadingHTTPServer(("127.0.0.1", port), OrganizationHandler)
    http.paths = paths
    http.tokens = {p: secrets.token_urlsafe(32) for p in PROFILES}
    return http


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8786)
    args = parser.parse_args()
    os.chdir(app.ROOT)
    with server(app.ROOT / ".org-uat", args.port) as http:
        print(f"Organization UAT http://127.0.0.1:{http.server_port}/", flush=True)
        http.serve_forever()
