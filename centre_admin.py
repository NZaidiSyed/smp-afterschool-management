"""Run with a dedicated migration identity. Never give this DSN to the web service."""
import argparse
from getpass import getpass
import hashlib
import os
from pathlib import Path
import re

from argon2 import PasswordHasher
from cryptography.fernet import Fernet
import psycopg
from psycopg import sql
from psycopg.rows import dict_row
import pyotp

import attendance
import staff_attendance
import staff_scheduling

ROOT = Path(__file__).parent / "migrations"
MIGRATIONS = sorted(ROOT.glob("[0-9][0-9][0-9]_*.sql"))


def names(code):
    if not re.fullmatch("[a-z][a-z0-9_]{1,30}", code):
        raise ValueError("Use a short lowercase centre code")
    return "centre_" + code, "web_" + code


def migrate(c, code):
    schema, role = names(code)
    ident = sql.Identifier(role)
    c.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (schema,))
    c.execute(sql.SQL("SET LOCAL search_path TO {}").format(sql.Identifier(schema)))
    if c.execute("SELECT current_schema() AS s").fetchone()["s"] != schema:
        raise ValueError("Unknown centre")
    c.execute("CREATE TABLE IF NOT EXISTS schema_versions (name text PRIMARY KEY, checksum text NOT NULL)")
    applied = {r["name"]: r["checksum"] for r in c.execute("SELECT * FROM schema_versions")}
    if sorted(applied) != [m.name for m in MIGRATIONS[:len(applied)]]:
        raise RuntimeError("Unexpected migration history")
    for path in MIGRATIONS:
        body = path.read_text(encoding="utf8")
        checksum = hashlib.sha256(body.encode()).hexdigest()
        if path.name in applied:
            if checksum != applied[path.name]:
                raise RuntimeError("Applied migration has changed")
            continue
        c.execute(body)
        if path.name == "001_core.sql":
            attendance.ensure_schema(c, pg=True)
            staff_attendance.ensure_schema(c, pg=True)
            staff_scheduling.ensure_schema(c, pg=True)
        c.execute("INSERT INTO schema_versions VALUES (%s,%s)", (path.name, checksum))
    c.execute(sql.SQL("REVOKE ALL ON SCHEMA {} FROM PUBLIC").format(sql.Identifier(schema)))
    c.execute(sql.SQL("GRANT USAGE ON SCHEMA {} TO {}").format(sql.Identifier(schema), ident))
    for item in c.execute("SELECT tablename FROM pg_tables WHERE schemaname=current_schema()"):
        table = item["tablename"]
        t = sql.Identifier(table)
        c.execute(sql.SQL("REVOKE ALL ON {} FROM PUBLIC, {}").format(t, ident))
        rights = "SELECT, INSERT, UPDATE, DELETE"
        if table in {"schema_versions", "security_settings", "app_users", "credentials"}:
            rights = "SELECT"
        elif table in {"security_events", "audit_logs", "attendance_audit", "scheduler_audit"}:
            rights = "SELECT, INSERT"
        elif table in {"organizations", "branches"}:
            rights = "SELECT, UPDATE"
        c.execute(sql.SQL("GRANT " + rights + " ON {} TO {}").format(t, ident))
        c.execute(sql.SQL("ALTER TABLE {} ENABLE ROW LEVEL SECURITY").format(t))
        c.execute(sql.SQL("DROP POLICY IF EXISTS centre_service ON {}").format(t))
        c.execute(sql.SQL("CREATE POLICY centre_service ON {} TO {} USING (true) WITH CHECK (true)").format(t, ident))
    c.execute(sql.SQL("GRANT INSERT, UPDATE(last_step,password_hash) ON credentials TO {}").format(ident))
    c.execute(sql.SQL("GRANT INSERT, UPDATE(display_name,role,active) ON app_users TO {}").format(ident))
    c.execute(sql.SQL("GRANT USAGE ON ALL SEQUENCES IN SCHEMA {} TO {}").format(sql.Identifier(schema), ident))


def provision(c, code, name, db_password):
    schema, role = map(sql.Identifier, names(code))
    if len(db_password) < 24:
        raise ValueError("Use a generated database password of at least 24 characters")
    c.execute("SET LOCAL password_encryption = 'scram-sha-256'")
    c.execute(sql.SQL("CREATE ROLE {} LOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS PASSWORD {}")
              .format(role, sql.Literal(db_password)))
    c.execute(sql.SQL("CREATE SCHEMA {}").format(schema))
    c.execute(sql.SQL("ALTER ROLE {} SET search_path TO {}").format(role, schema))
    migrate(c, code)
    org = c.execute("INSERT INTO organizations(name,slug) VALUES (%s,%s) RETURNING id", (name,code)).fetchone()["id"]
    c.execute("INSERT INTO branches(organization_id,name,slug,settings) VALUES (%s,%s,%s,'{}')", (org,name,code))
    c.execute("INSERT INTO app_meta VALUES ('center_setup_completed','1')")
    for subject in ("Math","English"):
        c.execute("INSERT INTO rates(organization_id,subject,rate_type,monthly_fee) VALUES (%s,%s,'R',165)", (org,subject))


def account(c, email, password, role, key, seed=None):
    if len(password) < 15 or len(password) > 256 or "@" not in email:
        raise ValueError("Supply a valid email and a 15–256 character password")
    if role == "Owner" and not seed:
        raise ValueError("Owner MFA is required")
    if seed:
        pyotp.TOTP(seed).now()
    user = c.execute("""INSERT INTO app_users(organization_id,branch_id,email,role)
        SELECT organization_id,id,%s,%s FROM branches RETURNING id""",
        (email.strip().lower(),role)).fetchone()["id"]
    if role == "Staff":
        c.execute("""INSERT INTO staff_members(organization_id,branch_id,staff_name,email,active)
            SELECT organization_id,id,%s,%s,true FROM branches""", (email.split("@")[0],email.strip().lower()))
    c.execute("INSERT INTO credentials(account,password_hash,factor) VALUES (%s,%s,%s)",
              (user, PasswordHasher().hash(password), Fernet(key).encrypt(seed.encode()) if seed else None))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["create","account","migrate"])
    parser.add_argument("code", nargs="+")
    parser.add_argument("--name")
    parser.add_argument("--email")
    parser.add_argument("--role", choices=["Owner","Admin","Office Manager","Office Assistant","Staff"], default="Owner")
    args = parser.parse_args()
    if args.action != "migrate" and (len(args.code) != 1 or not args.email):
        parser.error("Supply one code and --email")
    if args.action == "create" and not args.name:
        parser.error("Supply --name")
    with psycopg.connect(os.environ["CENTRE_ADMIN_DSN"],row_factory=dict_row) as c:
        for code in sorted(set(args.code)):
            if args.action == "create":
                provision(c, code, args.name, getpass("Centre database password: "))
            else:
                migrate(c, code)
            if args.action != "migrate":
                account(c, args.email, getpass("Account password: "), args.role, os.environ["CENTRE_MFA_KEY"],
                        getpass("Enrolled TOTP secret: ") if args.role == "Owner" else None)


if __name__ == "__main__":
    main()
