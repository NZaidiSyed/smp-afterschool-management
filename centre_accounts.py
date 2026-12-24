"""In-person handoff of one-use credentials for this centre's non-owner accounts."""
import secrets


from centre_auth import digest, HASHER, event


def create_or_update(conn, actor, data, target=None):
    role = data.get("role")
    allowed = {"Staff","Office Manager","Office Assistant"}
    if actor["role"] == "Owner":
        allowed.add("Admin")
    if actor["role"] not in ("Owner","Admin") or role not in allowed:
        raise PermissionError
    email = str(data.get("email","")).strip().lower()
    name = str(data.get("display_name","")).strip()
    active = str(data.get("active","1")) == "1"
    if not 3 <= len(email) <= 254 or email.count("@") != 1 or len(name) > 80:
        raise ValueError
    if target:
        old = conn.execute("SELECT email,role FROM app_users WHERE id=%s FOR UPDATE",(target,)).fetchone()
        if (not old or actor["id"] == target or old["role"] not in allowed or old["email"] != email
                or (old["role"] == "Staff") != (role == "Staff")):
            raise PermissionError
        conn.execute("UPDATE app_users SET role=%s,display_name=%s,active=%s WHERE id=%s",
                     (role,name,active,target))
        conn.execute("DELETE FROM web_sessions WHERE account=%s",(target,))
        if not active:
            conn.execute("DELETE FROM invitations WHERE account=%s",(target,))
        if role == "Staff":
            conn.execute("UPDATE staff_members SET active=%s WHERE lower(email)=%s",(active,email))
    else:
        if not active:
            raise ValueError
        target = conn.execute("""INSERT INTO app_users(organization_id,branch_id,email,display_name,role)
            SELECT organization_id,id,%s,%s,%s FROM branches RETURNING id""",(email,name,role)).fetchone()["id"]
        if role == "Staff":
            if conn.execute("SELECT 1 FROM staff_members WHERE lower(email)=%s",(email,)).fetchone():
                raise ValueError
            conn.execute("""INSERT INTO staff_members(organization_id,branch_id,email,staff_name,active)
                SELECT organization_id,id,%s,%s,true FROM branches""",(email,name or email.split("@")[0]))
    event(conn,actor["id"],"account updated "+str(target),200)
    if active and (data.get("invite") is True or not conn.execute(
            "SELECT 1 FROM credentials WHERE account=%s",(target,)).fetchone()):
        code = secrets.token_urlsafe(24)
        conn.execute("""INSERT INTO invitations VALUES (%s,%s,now()+interval '30 minutes')
             ON CONFLICT(account) DO UPDATE SET digest=excluded.digest,expires=excluded.expires""",
             (target,digest(code)))
        return {"ok":True,"activation":code}
    return {"ok":True}


def activate(conn, data):
    email = str(data.get("email","")).strip().lower()
    code = str(data.get("code",""))
    password = str(data.get("password",""))
    if not 15 <= len(password) <= 256 or len(code) != 32:
        raise ValueError
    row = conn.execute("""DELETE FROM invitations i USING app_users u WHERE i.account=u.id
        AND lower(u.email)=%s AND u.active AND u.role<>'Owner'
        AND i.digest=%s AND i.expires>now() RETURNING i.account""",(email,digest(code))).fetchone()
    if not row:
        raise PermissionError
    user = row["account"]
    conn.execute("""INSERT INTO credentials(account,password_hash) VALUES (%s,%s)
        ON CONFLICT(account) DO UPDATE SET password_hash=excluded.password_hash""",(user,HASHER.hash(password)))
    conn.execute("DELETE FROM web_sessions WHERE account=%s",(user,))
    event(conn,user,"account activated",200)
