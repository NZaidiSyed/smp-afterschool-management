# Organization switching UAT

Open http://127.0.0.1:8786/ on the computer running the trial. If stopped, run Start Organization UAT.bat or run `python run_org_uat.py` with requirements.txt installed. Close the terminal with Ctrl+C to stop a foreground launch. Test records persist in .org-uat between launches.

Use fictional details only. This local launcher simulates user selection and keeps a separate SQLite file per centre. Anyone using the local trial can switch profiles. Never expose this server publicly.

## Acceptance checklist

1. Choose Alex and Maple Learning. Expect Owner and two initial students. Open Student Roster and add a fictional student.
2. Switch to Cedar Academy. Expect Office Manager and one initial student, Cedar Jordan. The new Maple student must be absent.
3. Record a test payment in Cedar's Fee Tracker. Switch back and confirm Maple's amounts are unchanged and the new student remains.
4. Select Taylor. Only Maple is available. Choose Alex again to resume switching.
5. Open two tabs with different centres. Refresh each and confirm the rosters remain separate.

Save edits before switching. The page reloads on each change. This trial covers the dashboard, roster, fee tracking, reports and exports. Staff, attendance, bulk imports, reconciliation, account provisioning and branch switching are outside this trial. Some existing settings controls are unavailable.

Run `python -m unittest test_org_uat test_dashboard test_asset_responses` for automated checks in temporary databases.

## Release boundary

Keep the trial launcher and persona picker local. Before any rollout, implement verified Supabase identity and active membership checks on every applicable route, including exports and background tasks. Replace fixed organization selection and special admin access, verify shared PostgreSQL isolation and RLS in separate staging, validate a backup and restore, and obtain explicit approval. Do not merge this trial as a production implementation.
