# Isolated centre deployment and rollback

This branch is for synthetic UAT. The existing Render service starts app.py from main. Do not merge into that auto-deploy path as a way to enable this architecture. The isolated entry point is centre_server.py. It does not use the previous centre picker, legacy password/PIN routes, Supabase Auth or the public schema.

## Local trial

See [the zero-cost UAT checklist](FREE_UAT.md) for the administrator, local backups, activation and CSV workflows.

Use a disposable PostgreSQL 17 cluster dedicated to tests on 127.0.0.1. Install requirements.txt in a virtual environment. Supply SMP_TEST_POSTGRES_DSN as a private environment value for a local database administrator with database and role creation rights. Never point tests at a hosted or operational database.

    python -m unittest discover -s . -p "test_*.py" -v
    node scripts/test_service_worker.cjs
    node scripts/test_camera_scanner.cjs
    python run_centres_uat.py

The launcher creates smp_centres_demo and two restricted database roles. Its local test configuration lives under .localpg, which Git and Docker exclude. Only use fictional data. Stop the foreground launcher with Ctrl+C. The demo database persists. The separate automated suite creates and removes its own random test database and roles.

| Local centre | Account | Fictional password |
|---|---|---|
| [Maple Learning](http://127.0.0.1:8787/) | manager@example.test | Fictional-maple-2026 |
| [Cedar Academy](http://127.0.0.1:8788/) | manager@example.test | Fictional-cedar-2026 |

Use teacher@example.test with the corresponding centre's fictional password to check staff scheduling and messages. The automated suite exercises owner MFA with ephemeral accounts. Only the local trial permits HTTP and preconfigured demo passwords. Local ports share a cookie host, so the demo uses distinct cookie names. Use separate HTTPS hostnames for deployed centres.

## Hosting and access

Use one code repository. Give each centre an isolated process, exact hostname, database login, connection pool, MFA key, backup key, logs and storage. Use different infrastructure for staging and production. Deploy on fresh hostnames with no legacy service worker. The server chooses the schema from deployment configuration. The account and its server-side session must belong to the only organization in that schema. An owner with two centres must enroll independently twice.

Provision only on a new dedicated PostgreSQL database. Choose the hosting region, processors, backup region and access policy before loading records. Do not run the following against the existing Supabase project or a shared application database. The cluster administrator must deny inherited rights to other application databases and schemas. On a new empty database named smp_isolated, the initial database owner can run

    REVOKE ALL ON SCHEMA public FROM PUBLIC;
    REVOKE CREATE, TEMPORARY ON DATABASE smp_isolated FROM PUBLIC;

Use a migration identity with CREATEROLE and schema creation rights and no public application access. Keep it separate from web processes. Set CENTRE_ADMIN_DSN in a protected administrative job, use verified TLS, and generate an independent Fernet key for CENTRE_MFA_KEY per centre in a secret manager. Set each centre's own MFA key before account operations. Run from the repository root.

    python centre_admin.py create maple --name "Maple Learning" --email owner@example.test
    python centre_admin.py account maple --role "Office Manager" --email manager@example.test
    python centre_admin.py account maple --role Staff --email teacher@example.test
    python centre_admin.py migrate maple cedar

Creation prompts privately for the database login password, initial account password and pre-enrolled owner TOTP secret. Use a distinct generated database password of at least 24 characters. Use a secure enrollment channel and a separate authenticator entry for every owner account. Admin-issued codes support non-owner enrollment and recovery. Owners still require an operator. The operator provisions accounts via CLI. Session duration and maximum attempts live in each schema's security_settings. Defaults are 60 minutes and five attempts per address in ten minutes. Sessions expire server-side.

The migration command takes a reviewed list of centre codes. It locks in sorted order and commits the supplied batch in one transaction. It verifies migration history and SQL checksums. Append new numbered migrations instead of editing existing migrations or changing baseline helper functions to upgrade old schemas. Rehearse on restored copies before production. No conversion of the existing shared production schema is included.

## Service configuration

Run python centre_server.py under a supervised service behind a TLS reverse proxy. Allow network ingress only from the proxy. It must overwrite X-Forwarded-Proto, preserve the approved host, enforce HTTPS, limit request bodies, rates and timeouts, and exclude private paths, query strings and cookies from access logs. The service uses Python's built-in HTTP server and still requires production serving and load validation.

| Setting | Example or policy |
|---|---|
| CENTRE_CODE | maple |
| CENTRE_ORIGIN | https://maple.example.org |
| CENTRE_DATABASE_DSN | Direct web_maple login with sslmode=verify-full and trusted CA |
| CENTRE_MFA_KEY | Secret matching that centre's enrollment key |
| CENTRE_BIND | Default 127.0.0.1 for a same-host proxy |
| PORT | Private service port |

Do not supply CENTRE_ADMIN_DSN, CENTRE_BACKUP_KEY, DATABASE_URL, SUPABASE_DB_URL or CENTRE_LOCAL_TEST to deployed web services. No uploaded files are served. Generate reports per request. Keep a single attendance maintenance process per centre and avoid parallel deployments with two active workers. Monitor /healthz, centre_request_failed log entries, background job errors, rate limits and backup age independently per service. Keep account and student details out of monitoring. External alert routing and scheduled backups must be configured and tested before rollout.

## Backup and rollback

Use a protected offline job with CENTRE_ADMIN_DSN and a separate CENTRE_BACKUP_KEY per centre. Protect the MFA key independently, including during key rotation. Store encrypted archives outside app storage with restricted access, immutable retention and a tested schedule.

    python centre_backup.py backup maple /private/maple-001.enc
    python centre_backup.py restore maple /private/maple-001.enc --confirm-offline-centre maple

Restore replaces that centre's rows. First stop only its app and workers, verify destination and key, and preserve a fresh recovery copy. Restore requires the same schema code and version. The tool checks archive authentication and the table set, then replaces rows within a transaction without cascading outside its table list. It excludes sessions and throttling counters. It currently buffers the snapshot in memory. Validate peak size and retention in staging. Reconcile records, totals, roles and MFA, confirm the other centre is unaffected and require fresh sign-in. Review access revocations and audit history since the backup before reopening.

For an app-only rollback, stop new writes and deploy the last tested immutable revision compatible with the current schema. For an incompatible schema change, restore into a clean environment provisioned at the prior version, verify it, reconcile intervening changes and route only that hostname back. Never roll back the whole shared database to reverse a single centre change.

## Release gates still open

- Existing live data needs an independently reviewed per-centre migration, reconciliation and rollback rehearsal. Keep the current production service unchanged until then.
- Hosted HTTPS, secure cookies, proxy isolation, database privilege checks, restore timing, alert delivery and capacity have only local coverage or remain untested.
- Legacy StaffBase PIN/mobile flows, Excel schedule import and external delivery are unavailable. CSV imports require pre-enrolled staff. Some legacy controls still need adaptation. Test all business workflows before cutover.
- Confirm each centre's jurisdiction and document the purposes and minimum data collected, guardian notice and authority, access and correction procedures, retention and deletion, breach response, vendor contracts, residency and support access. Obtain privacy review before using children's records. For Alberta, consult the [provincial PIPA overview](https://www.alberta.ca/personal-information-protection-act-overview). This checklist does not certify compliance.
