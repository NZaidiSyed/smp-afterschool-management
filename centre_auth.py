"""Centre-local accounts. The database connection is fixed at process startup."""
import hashlib
import secrets
import time

from argon2 import PasswordHasher
from argon2.exceptions import VerificationError
import pyotp

HASHER = PasswordHasher()
DUMMY = HASHER.hash(secrets.token_urlsafe(32))


def digest(text):
    return hashlib.sha256(text.encode()).digest()


def event(c, actor, action, status):
    c.execute("INSERT INTO security_events(actor,event,status) VALUES (%s,%s,%s)",
              (actor, action, status))


def login(c, data, key):
    email = str(data.get("email") or "").strip().lower()
    password = str(data.get("password") or "")
    otp = str(data.get("otp") or "")
    policy = c.execute("SELECT * FROM security_settings").fetchone()
    # Atomic, database-backed limits survive restarts and concurrent requests.
    for bucket, limit in (("centre", 100), ("email:" + email, policy["max_attempts"])):
        attempts = c.execute("""INSERT INTO login_limits VALUES (%s,1,now()+interval '10 minutes')
            ON CONFLICT(bucket) DO UPDATE SET
            attempts=CASE WHEN login_limits.reset_at <= now() THEN 1 ELSE login_limits.attempts+1 END,
            reset_at=CASE WHEN login_limits.reset_at <= now() THEN excluded.reset_at ELSE login_limits.reset_at END
            RETURNING attempts""", (digest(bucket),)).fetchone()["attempts"]
        if attempts > limit:
            event(c, None, "rate_limit", 429)
            return 429, None
    row = c.execute("""SELECT u.id,u.role,u.organization_id,k.password_hash,k.factor,k.last_step
        FROM app_users u JOIN credentials k ON k.account=u.id
        WHERE lower(u.email)=%s AND u.active FOR UPDATE OF k""", (email,)).fetchone()
    try:
        ok = HASHER.verify(row["password_hash"] if row else DUMMY, password) and bool(row)
    except VerificationError:
        ok = False
    if ok and (row["role"] == "Owner" or row["factor"]):
        now = int(time.time())
        step = now // 30
        ok = bool(row["factor"] and otp.isascii() and otp.isdecimal() and len(otp) == 6
                  and step > (row["last_step"] or 0)
                  and pyotp.TOTP(key.decrypt(row["factor"]).decode()).verify(otp, for_time=now))
        if ok:
            c.execute("UPDATE credentials SET last_step=%s WHERE account=%s", (step,row["id"]))
    if not ok:
        event(c, row["id"] if row else None, "login", 401)
        return 401, None
    c.execute("DELETE FROM login_limits WHERE bucket=%s OR reset_at<=now()", (digest("email:"+email),))
    c.execute("UPDATE login_limits SET attempts=attempts-1 WHERE bucket=%s",(digest("centre"),))
    c.execute("DELETE FROM web_sessions WHERE expires<=now()")
    token = secrets.token_urlsafe(32)
    c.execute("""INSERT INTO web_sessions VALUES (%s,%s,%s,now()+%s*interval '1 minute')""",
              (digest(token),row["id"],row["organization_id"],policy["session_minutes"]))
    event(c, row["id"], "login", 200)
    return 200, token


def session(c, token):
    return c.execute("""SELECT u.id::text AS id,u.organization_id::text AS organization_id,
        u.email,u.display_name,u.role FROM web_sessions s JOIN app_users u
        ON u.id=s.account AND u.organization_id=s.centre
        WHERE s.digest=%s AND s.expires>now() AND u.active""", (digest(token),)).fetchone()
