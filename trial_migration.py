"""Dry run for the legacy shared student and fee tables, using fictional rows only."""
from decimal import Decimal
from uuid import uuid4
import psycopg
from psycopg import sql


def rehearse(dsn, codes):
    if len(codes) != 2:
        raise ValueError("Two test centres required")
    from psycopg.conninfo import conninfo_to_dict
    params = conninfo_to_dict(dsn)
    if params["host"] != "127.0.0.1" or not params["dbname"].startswith("uat_"):
        raise ValueError("Disposable local test database required")
    from centre_admin import names
    with psycopg.connect(dsn) as c:
        c.execute("CREATE TEMP TABLE old_students (id uuid PRIMARY KEY,organization_id uuid,student_name text,status text)")
        c.execute("CREATE TEMP TABLE old_payments (id uuid PRIMARY KEY,organization_id uuid,student_id uuid,month_label text,amount numeric)")
        sources = {}
        for i,code in enumerate(codes):
            old_org = sources[code] = uuid4()
            for j in range(2):
                student = uuid4()
                c.execute("INSERT INTO old_students VALUES (%s,%s,%s,%s)",
                          (student,old_org,f"Fixture {i}-{j}","C" if j == 0 else "D"))
                c.execute("INSERT INTO old_payments VALUES (%s,%s,%s,%s,%s)",
                          (uuid4(),old_org,student,"Dec-26",Decimal("17.10")+10*i+j))
        result = []
        for code in codes:
            schema = names(code)[0]
            c.execute(sql.SQL("SET LOCAL search_path TO {}").format(sql.Identifier(schema)))
            org,branch = c.execute("SELECT organization_id,id FROM branches").fetchone()
            src = sources[code]
            c.execute("""INSERT INTO students(id,organization_id,branch_id,student_name,status)
                SELECT id,%s,%s,student_name,status FROM old_students WHERE organization_id=%s""",
                (org,branch,src))
            c.execute("""INSERT INTO payments(id,organization_id,branch_id,student_id,month_label,amount)
                SELECT p.id,%s,%s,p.student_id,p.month_label,p.amount FROM old_payments p
                JOIN old_students s ON p.student_id=s.id AND s.organization_id=p.organization_id
                WHERE p.organization_id=%s""",(org,branch,src))
            before = c.execute("""SELECT s.id,s.student_name,s.status,p.id,p.month_label,p.amount FROM old_students s
                LEFT JOIN old_payments p ON p.student_id=s.id WHERE s.organization_id=%s ORDER BY s.id,p.id""",
                (src,)).fetchall()
            after = c.execute("""SELECT s.id,s.student_name,s.status,p.id,p.month_label,p.amount FROM students s
                LEFT JOIN payments p ON p.student_id=s.id AND p.branch_id=s.branch_id AND p.organization_id=s.organization_id
                WHERE s.id IN (SELECT id FROM old_students) AND s.branch_id=%s AND s.organization_id=%s
                ORDER BY s.id,p.id""",(branch,org)).fetchall()
            if before != after or len(after) != 2:
                raise ValueError("Reconciliation mismatch")
            result.append(sum(row[-1] for row in after))
        c.rollback()
        for code in codes:
            table = sql.Identifier(names(code)[0],"students")
            if c.execute(sql.SQL("SELECT count(*) FROM {} WHERE student_name LIKE 'Fixture %'").format(table)).fetchone()[0]:
                raise ValueError("Rehearsal rollback failed")
        return result
