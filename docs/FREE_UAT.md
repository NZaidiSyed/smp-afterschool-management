# Zero-cost acceptance testing

This is a fictional-data test environment. No new hosting subscription, domain, paid trial, mail provider, or public endpoint is required. The test application runs on the local computer. Keep production on its existing branch and infrastructure. Existing account charges are unchanged.

## Start and test

On the prepared Surface, use the Start Centres.cmd shortcut in the .localpg directory if both services are offline. Use the exact loopback links below. Do not expose these HTTP ports through a router or a tunnel. If PostgreSQL is already running and you are configuring a different test machine, follow the setup in [the centre runbook](ISOLATED_CENTRES.md).

| Site | Manager or administrator test password |
|---|---|
| [Maple Learning](http://127.0.0.1:8787/) | Fictional-maple-2026 |
| [Cedar Academy](http://127.0.0.1:8788/) | Fictional-cedar-2026 |

Use admin@example.test to try account administration, manager@example.test for the office, or teacher@example.test for the staff schedule. These local accounts use the corresponding password in the table. Leave the authenticator field empty. The automated tests create independent MFA-protected owners. Never reuse these fictional passwords on an online service.

1. Open both sites in separate tabs. Check the institution name, demo student and account role. Add a fictional student to Maple and export its roster. Cedar should have no record of that student.
2. Record a fictional payment and compare fee totals. Confirm exports, reports, deleted records and audit history stay with the centre. Sign out of one site and refresh the other.
3. As an administrator, use the user access section in Settings. Create an active non-owner account and hand the one-time code to the tester privately. At sign-in, expand the activation section, enter the email and code, and choose a new password. Codes expire in 30 minutes. To recover a non-owner account, verify identity separately, then issue a new code. Disable access immediately when someone leaves. Owners are enrolled separately by an operator.
4. Open Schedule & messages. Import a CSV with existing staff. Example columns and a fictional shift follow. Staff who do not match must be enrolled before importing. This isolated route does not create default PINs.

       Staff Name,Date,Start,End,Type,Location
       teacher,2026-12-08,3:30pm,7:30pm,Teaching,Room 1

5. Sign in as the teacher. Check the schedule and the centre-specific inbox. External push and email are outside the local delivery test.

## Operational checks

The launcher checks each service every two minutes while running. Inspect .localpg/operations/maple/status.json and .localpg/operations/cedar/status.json. A current timestamp, healthy=true and backup_verified=true indicate a successful check. Treat a stale timestamp as offline. Each directory holds that centre's server.log, alerts.log when needed, and encrypted .enc files. Backups run on startup and daily by UTC date, with a new filename after a schema update. Files are retained locally. Review disk use before lengthy testing. Sleep or shutdown interrupts monitoring and backups.

The backup keys are intentionally local for fictional data. They do not protect against compromise or loss of the whole PC. Production requires separate key storage and off-device backups. Recovery instructions and the rollback procedure are in [the runbook](ISOLATED_CENTRES.md). The automated restore test checks data, rejects a wrong-centre archive and verifies session invalidation.

## What the release tests establish

Run the Python suite against a disposable local PostgreSQL cluster. The suite exercises HTTP and certificate-verified HTTPS using a temporary certificate trusted by the test process alone. It checks cookie flags, role restrictions, account activation and revocation, owner MFA, separate account sessions, foreign record IDs, exports, CSV scheduling, messages, and individual restore. The shared-data rehearsal creates fictional source tables, maps each source organisation to its own schema, compares row details and payment totals, and rolls back. It does not read or transfer live records.

## Items that still block production

- Public cloud staging, managed certificates, mobile devices, external alerts and off-device backups require independent validation. No resources were purchased.
- The new staff workspace provides scheduling and messaging. Legacy mobile PIN and full StaffBase workflows, real push/email delivery, Excel imports and unattended owner recovery have not been cleared for this architecture.
- Rehearse a complete migration with an approved anonymized source including attendance, staff, schedules, expenses, reconciliation, attachments, audit history and account enrollment. Validate totals by month and centre, permissions, recovery time and rollback before a cutover.
- Follow the [privacy review](PRIVACY_REVIEW.md). No identifiable student data belongs in the free trial.
