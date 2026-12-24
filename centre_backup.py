"""Encrypted per-centre logical snapshots for the same schema version.

Use a dedicated offline admin connection. Never restore to a running service.
"""
import argparse
import base64
from graphlib import TopologicalSorter
import json
import os
from pathlib import Path

from cryptography.fernet import Fernet
import psycopg
from psycopg import sql

from centre_admin import names


def manifest(c, code):
    schema, _ = names(code)
    c.execute(sql.SQL("SET LOCAL search_path TO {}").format(sql.Identifier(schema)))
    if c.execute("SELECT current_schema()").fetchone()[0] != schema:
        raise ValueError("Missing schema")
    versions = c.execute("SELECT name,checksum FROM schema_versions ORDER BY name").fetchall()
    tables = {table: set() for table, in c.execute(
        "SELECT tablename FROM pg_tables WHERE schemaname=current_schema() ORDER BY tablename")
        if table not in {"schema_versions","web_sessions","login_limits","invitations"}}
    for child, parent in c.execute("""SELECT c.relname,p.relname FROM pg_constraint f
            JOIN pg_class c ON f.conrelid=c.oid JOIN pg_class p ON f.confrelid=p.oid
            WHERE f.contype='f' AND c.relnamespace=current_schema()::regnamespace"""):
        if child in tables and parent != child:
            tables[child].add(parent)
    if c.execute("""SELECT 1 FROM pg_sequences WHERE schemaname=current_schema()""").fetchone():
        raise ValueError("Sequence backup requires a new archive version")
    order = list(TopologicalSorter(tables).static_order())
    if set(order) != set(tables):
        raise ValueError("Unexpected external dependency")
    return {"format":1, "schema":schema, "versions":[list(v) for v in versions]}, order


def snapshot(c, code, key):
    c.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
    header, tables = manifest(c,code)
    rows = {}
    with c.cursor() as cur:
        for name in tables:
            with cur.copy(sql.SQL("COPY {} TO STDOUT").format(sql.Identifier(name))) as stream:
                rows[name] = base64.b64encode(b"".join(stream)).decode()
    return Fernet(key).encrypt(json.dumps([header,rows],separators=(",",":")).encode())


def restore(c, code, key, archive):
    header, rows = json.loads(Fernet(key).decrypt(archive))
    expected, tables = manifest(c,code)
    if header != expected or set(tables) != set(rows):
        raise ValueError("Wrong centre or version")
    c.execute("SET LOCAL lock_timeout = '3s'")
    targets = sql.SQL(",").join(map(sql.Identifier,tables+["web_sessions","login_limits","invitations"]))
    # No CASCADE. Referencing data outside the list aborts the entire transaction.
    c.execute(sql.SQL("TRUNCATE {}").format(targets))
    with c.cursor() as cur:
        for name in tables:
            with cur.copy(sql.SQL("COPY {} FROM STDIN").format(sql.Identifier(name))) as stream:
                stream.write(base64.b64decode(rows[name], validate=True))
    c.execute("INSERT INTO security_events(event,status) VALUES ('restore',200)")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("action",choices=["backup","restore"])
    parser.add_argument("code")
    parser.add_argument("file",type=Path)
    parser.add_argument("--confirm-offline-centre")
    args = parser.parse_args()
    key = os.environ["CENTRE_BACKUP_KEY"]
    with psycopg.connect(os.environ["CENTRE_ADMIN_DSN"]) as conn:
        if args.action == "backup":
            encrypted = snapshot(conn,args.code,key)
            with args.file.open("xb") as output:
                output.write(encrypted)
        else:
            if args.confirm_offline_centre != args.code:
                parser.error("Stop this centre and confirm its code before restoring")
            restore(conn,args.code,key,args.file.read_bytes())
