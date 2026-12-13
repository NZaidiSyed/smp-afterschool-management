# Staff Administration UAT and signoff

Use the synthetic UAT environment. The test fixture includes an owner, an office manager, three staff members, and a published schedule for the last completed week. The launch command prints the exact dates.

## Start locally

From the PR branch, run `python run_staff_attendance_uat.py --port 8779` and open `http://127.0.0.1:8779/staffbase.html`. In StaffBase, use the email/password tab for managers and the PIN tab for staff. The sign-in password for both manager accounts is `UatAttendance2026!`.

| Role | Sign-in |
| --- | --- |
| Owner | `owner@attendance.uat` |
| Office manager | `manager@attendance.uat` |
| Staff | Attendance UAT Jamie, PIN `2222` |
| First-time PIN onboarding | Attendance UAT Alex, temporary PIN `1111` |
| Additional staff account | Attendance UAT Taylor, PIN `3333` |

To rerun from the original fixtures, set `SMP_STAFF_ATTENDANCE_UAT_HOME` to a new empty directory with `uat` in its path and launch again. Existing UAT records are preserved.

## Acceptance checks

Record Pass, Fail, or Blocked for each case and attach the actual result for failures.

| Case | Steps | Expected |
| --- | --- | --- |
| Directory and onboarding | As the manager, open Staff Management, find Alex, and open the profile. In a separate browser session sign in as Alex with the temporary PIN and complete the profile with a different PIN. | The directory displays PIN configuration without printing the PIN. The temporary PIN prompts for a change. The new PIN works and the old PIN fails. |
| Schedule publication | As the manager, start from Schedule Builder. On the current week add a Jamie shift inside availability, try adding an overlapping shift, remove the overlap, then publish. Sign in as Jamie, open My Schedule and acknowledge the revision in Notifications. | The overlap prevents publication. The published shift appears for Jamie and acknowledgement is recorded against that revision. |
| Staff clock | In an isolated staff session, try a clock-in outside the allowed geofence and submit it with a reason. Use the current period for this check. | The app asks for a reason and the manager sees a pending exception. Staff can see their own attendance and have no payroll access. |
| Review queue | As manager, open Attendance & Timesheets and select **Last week**. In **Needs attention**, open Jamie's details and approve the pending GPS punch. | Jamie's punch records the reviewer. Manager can see the worked hours and cannot see pay rates or export payroll. |
| Missing punches and absence | In Taylor's details, enter an 18:00 clock-out with an audit reason for the open punch. Use **Confirm absence** on Taylor's separate missing-punch day and enter a reason. | Both exceptions clear. The confirmed absence records zero worked hours and shows the reason and reviewer. |
| Approval | Before resolving exceptions, try **Approve Ready** and check that unresolved staff stay pending. After review, approve the remaining timesheets. | Only ready rows are approved. The selected employee, dates, actor and approval are retained after reloading. |
| Payroll export | As owner, select the same period. Before approval or while any exception remains, check payroll readiness. After all approvals, download Payroll CSV and open export history. | Export is unavailable until the period ends and all timesheets are current and approved. The CSV includes all three staff members. Expected gross estimates are Alex **96.00**, Jamie **79.20**, and Taylor **84.00** at 24.00/hour. Export history records the owner and time. |
| Reapproval | Edit Alex's worked hours with a reason after downloading. Check export history, approve again and download a fresh CSV. | Alex shows **Reapproval needed**. The earlier export is flagged as changed and another export requires fresh approval. |
| Offboarding | Deactivate the synthetic employee after the employee completes testing, then attempt to sign in with that employee's PIN. | The employee can no longer sign in. Existing historical hours remain visible to authorized managers. |

## Signoff

- Tester, build commit, and date
- Desktop and mobile/tablet device or browser used
- Result by case and any defect links or screenshots
- Decision — Approved, changes required, or blocked
- Approver and approval date

This UAT uses a single configured branch and SQLite. Run the same critical workflow in PostgreSQL staging before production rollout. Cross-branch staff assignment, branch switching, and cross-branch conflict checks depend on a separate multi-branch implementation. Payroll amounts are estimates under the current SMP overtime configuration.

## Pre-production smoke results

- All 150 Python tests passed with the disposable PostgreSQL database enabled.
- The Chromium scheduler regression passed, including publication, staff acknowledgement, shift swaps, and stale-editor rejection. The service-worker and camera-controller suites also passed.
- The manager-to-owner timesheet workflow passed in Chromium on SQLite and PostgreSQL. It covered GPS review, missed clock-out correction, confirmed absence, approval, payroll download, export history, and reapproval after a correction.
- Chromium phone and tablet emulation on PostgreSQL passed temporary PIN replacement, stale PIN rejection, out-of-geofence clock-in, manager review, and deactivation with historical hours retained.
- Existing approvals created before this release need fresh review for payroll because they do not contain a snapshot of the approved inputs.

The PostgreSQL tests ran against a disposable PostgreSQL 16 instance initialized with the repository's Supabase schema. Hosted Supabase sign-in and physical devices remain part of deployment-specific acceptance.
