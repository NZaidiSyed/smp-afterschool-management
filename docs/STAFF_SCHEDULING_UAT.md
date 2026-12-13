# Schedule Builder — four-workflow UAT

This guide describes isolated local testing of the Schedule Builder. The production release uses the real roster and approved leave, with drafts, publications, availability, swaps, notifications and audit history in additive `scheduler_*` tables. Local launcher data stays separate from production.

## Start on Windows

1. Download the **uat/staff-scheduling** branch ZIP from GitHub and choose **Extract All**.
2. Open the extracted folder containing `run_staff_scheduling_uat.py`.
3. Double-click `Start Staff Scheduling UAT.bat`, or open a terminal in that folder and run:

   ```bat
   py run_staff_scheduling_uat.py
   ```

4. Keep the terminal open. Once it reports the server is running, open:

   ```text
   http://127.0.0.1:8778/staff-scheduler.html
   ```

On macOS/Linux use `python3 run_staff_scheduling_uat.py`. Python 3.12 is recommended; 3.10+ is supported. Internet is needed for the first dependency installation. No Node.js setup is needed to use UAT.

The launcher creates a dedicated virtual environment and SQLite database under `.smp-staff-scheduling-uat` in your user home. It refuses production database/Supabase configuration. It binds to 127.0.0.1, so the URL is available only on that computer. Re-running preserves changes. Use `--port 8779` if 8778 is occupied, or `SMP_SCHEDULING_UAT_HOME` pointing to a different dedicated UAT folder for a fresh set of test data. Stop with Ctrl+C.

For staff portal integration, open `staffbase.html` on the same local server, sign in, and select **Schedule Builder**.

## Synthetic accounts

The initial local view is a local administrator. Use **Switch account** to exercise real staff JWT authentication:

| Test user | Email | Test-only password |
| --- | --- | --- |
| Administrator | admin@schedule.uat | UatSchedule2026! |
| Manager | manager@schedule.uat | UatSchedule2026! |
| Alex | alex@schedule.uat | UatSchedule2026! |
| Jamie | jamie@schedule.uat | UatSchedule2026! |
| Taylor | taylor@schedule.uat | UatSchedule2026! |

These credentials exist only in the isolated UAT fixture database; they are not production accounts. The test-only password is compatible with the existing local staff portal verifier. Authentication hardening and replacing legacy authentication exceptions require a separate production review.

## 1. Copy a weekly schedule

A source schedule for the current week is seeded with Alex and Jamie teaching Tuesday 15:00–18:00. All synthetic staff have recurring 13:00–21:00 availability.

- As manager, go to the following week and choose **Copy a week**.
- Select the source Monday, Published or Draft, and Merge or Replace.
- Preview: verify dates move to the selected target week, conflicts are visible, and the target has not changed yet.
- Confirm: only the target draft changes. The last published target stays visible to staff.
- Merge skips exact duplicate shifts. Replace requires explicit selection. Neither copies acknowledgement flags. Source/target revisions are checked again on confirmation.
- Add/edit/remove shifts and save the draft. Staff IDs are handled as strings, supporting PostgreSQL UUIDs. Multiple shifts per day and unpaid breaks are supported. Overnight shifts are intentionally unsupported in this pilot.

## 2. Staff availability

- Sign in as Alex. Open Weekly and Monthly and verify both show published team shifts. Verify an unpublished manager edit stays private.
- Open Availability and select a coworker. Check that their hours can be read and their controls are disabled.
- Use **Next availability month**. Select two dates and choose **Set availability**. Enter hours, save, and refresh. Both dates should show the new hours. Select **Use recurring hours** to remove an override. Verify that a date-specific rule is used to check publication.
- Sign in as the administrator and **Freeze month**. Verify the grid is read-only even for the administrator, other months remain editable, and attempts to save a recurring range that overlaps the frozen month are rejected. Reopen the month and verify edits work again.
- Open **Recurring weekly availability**. Select Alex and enter Effective from, optional Effective to, and hours. Effective to is inclusive. Leave it blank for an open-ended pattern, or set a later end date to repeat the same hours across weeks.
- Choose **Add another week**, adjust the second week's hours, and save both ranges together. Refresh and confirm both sets of hours. Visit a date after the last range and verify the earlier recurring hours resume.
- Managers can edit team profiles. Staff can edit their own profiles. An operations account without a linked staff profile can read schedules and availability.
- Unknown availability gives a warning that must be accepted before publication. Unavailable hours, approved leave and overlapping shifts block publication.
- A staff availability change creates an in-app notification for linked manager accounts. It does not silently change published shifts.

## Notifications and read confirmations

1. Sign in as Alex, open **Notifications → New message**, and select Jamie. Send a short test message. Select **All** in a second message and verify the displayed recipient count covers the other active operations accounts in this branch.
2. Sign in as Taylor. Verify the branch message appears and the Jamie-only message is absent.
3. Sign in as Jamie and click **Confirm read** on the direct message. Verify its status changes.
4. Sign in as the manager. Open **Read confirmations** and verify Jamie is confirmed with a timestamp. Unconfirmed recipients should show **Pending**. Schedule publication acknowledgements continue to appear in the same inbox.

## 3. Shift covers and swaps

- Publish the copied week, then sign in as Alex. In Shift swaps request cover of Alex's Tuesday shift by **Taylor**, who has no conflicting shift. Provide a reason.
- Sign in as Taylor and accept. The schedule must remain unchanged until manager approval.
- Sign in as Manager and approve with a reason. The publication revision changes, the shift moves to Taylor, audit history is updated and staff receive in-app updates.
- For a two-way exchange, request Jamie's Tuesday shift in return instead of cover-only. Both assignments change in the same transaction after acceptance and approval.
- Verify that a colleague can decline, an owner can cancel, and unrelated staff cannot decide the request.
- Test a cover request to Jamie without an exchange: Jamie already works Tuesday 15:00–18:00, so approval must fail with an overlap conflict.
- Approval rechecks current availability, leave, ownership and shift contents. Unpublished server drafts block approval to prevent overwriting a manager's work. A changed source shift requires cancelling/recreating the request.

## 4. Notifications and acknowledgement

- Publishing creates database-backed, per-recipient in-app messages. A republish without changes creates no duplicate messages.
- Staff see only their inbox. Mark read and acknowledge a specific publication revision. Older revisions cannot be acknowledged as the current schedule.
- Managers can see publication acknowledgement receipts without impersonating staff or marking their messages read.
- Swap offers go to the colleague; accepted requests notify linked managers; decisions notify both participants. Staff availability updates also notify managers.
- Data refreshes every 30 seconds while visible; a Refresh button is available. Unsaved draft/availability edits are protected from polling. Stale revisions are rejected by the server.
- Email, SMS, push and WhatsApp are **not sent**. Add a delivery provider/outbox and actual delivery receipts before describing those channels as delivered.

## Persistence and production boundary

- UAT uses synthetic local data. No live database or Homebase account is connected.
- The released API is enabled by default; `SMP_SCHEDULING_ENABLED=0` disables it. `SMP_SCHEDULING_UAT=1` now labels isolated test workspaces only.
- When an existing database week is first opened, valid working shifts are copied into a reviewable draft once. Original `staff_schedules` records remain untouched. Managers review and publish the imported draft; browser-only schedules and Homebase data require manual entry/export.
- Published revisions feed the staff dashboard and mobile staff/manager schedule reads. Multiple shifts are returned individually by mobile APIs and shown exactly in the new builder; the older dashboard summarizes the day's first start and last end. Legacy schedule edit/acknowledgement endpoints direct users to the new builder to avoid competing sources.
- The local test launcher does not deploy or copy synthetic accounts into production. Use existing centre/staff accounts in production. See [release notes](STAFF_SCHEDULING_RELEASE.md) for rollout and rollback.

## Verification

```sh
python -m unittest -v test_staff_scheduling test_attendance test_asset_responses
node --check staff-scheduler.js
```

Use the launcher's virtual environment for Python tests. PostgreSQL scheduling tests run against isolated disposable schemas with `SMP_TEST_POSTGRES_DSN` configured:

```sh
python -m unittest -v test_staff_scheduling_postgres
```

Validation includes draft privacy, selected-week persistence, optimistic locking, copy preview/confirmation, availability/leave conflicts, two-stage swap decisions, notification privacy, acknowledgement revisions and server-only PostgreSQL tables. Browser UAT exercises real synthetic account switching, copying/publication, availability editing, cover acceptance/approval, stale saves, and desktop/mobile layout.

Current results: 32 scheduling checks passed on SQLite and 32 on PostgreSQL, including two simultaneous editors. The 33 existing attendance/asset checks and 15 camera/service-worker checks also passed. Multi-account Chromium UAT passed for copying, publication, availability editing, notification acknowledgement, colleague acceptance, manager approval, stale-save rejection and desktop/mobile rendering. The explicit Staff Administration iframe integration was also verified.

Optional browser regression (requires Playwright and Chromium, and a running fresh synthetic UAT server): `node scripts/test_staff_scheduler_browser.cjs`. It is restricted to localhost and creates test schedules/requests. Set `SMP_SCHEDULER_TEST_URL` to the local test port and `CHROMIUM_PATH` if needed. The regular UAT launcher does not require these developer tools.

## Updated planning interface

The weekly workspace includes a date range, highlighted current day, staff initials, paid hours, and shift cards. Search by staff name, filter staff with or without shifts, and sort by first name, last name, or total hours. Reset filters restores the full authorized roster. Filters change only the display: saving, copying and publishing still use the complete week. Print uses a landscape layout for the currently filtered team.

Download and extract a fresh copy of the UAT branch to get this update, close the old server window, and run `Start Staff Scheduling UAT.bat` again. Existing test data is kept in the separate UAT directory. Refresh the browser if the old layout remains visible.
