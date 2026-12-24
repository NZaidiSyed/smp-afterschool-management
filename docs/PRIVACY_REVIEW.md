# Privacy review for the fictional-centre trial

**Decision.** Keep real children's, family and employee data out of UAT. The development team has tested technical controls. The operator still needs to confirm the legal setting and actual business practices. This review assumes private-sector Alberta centres for planning only.

## Data review

| Data | Intended use | Controls and outstanding action |
|---|---|---|
| Student name, guardian contact, enrolment and schedules | Teach and administer a programme | Verify guardian authority, define minimum required fields and restrict roster access. Avoid sensitive details in free-text notes. |
| Attendance and barcodes | Record arrival and departure | Test lost-card replacement and review who can correct attendance. Do not collect additional biometric data for identification. |
| Fee amounts, payer aliases, imports and exports | Reconcile payments | Use synthetic statements in testing. Mask account numbers at source. Establish download retention and review finance role access. |
| Staff accounts, location, timesheets and payroll | Scheduling and attendance | Document location necessity and notice. Limit payroll and export access. Confirm termination and access revocation procedures. |
| Credentials, audit events, notifications and archives | Access control, accountability and recovery | Protect backups separately, exclude active sessions and invites, keep messages free of unnecessary child information, and define retention by record class. |

## Review required before onboarding

1. Identify the responsible operator and privacy contact for each centre. Confirm the province, actual data flows and contracting parties. Check [Alberta PIPA](https://www.alberta.ca/personal-information-protection-act-overview) and the [federal commercial and interprovincial scope](https://www.priv.gc.ca/en/privacy-topics/privacy-laws-in-canada/the-personal-information-protection-and-electronic-documents-act-pipeda/pipeda_brief/).
2. Document reasonable purposes, authority to collect, consent or relevant exceptions, age-appropriate notices, guardian identity verification and withdrawal options. Review [Alberta collection guidance](https://www.alberta.ca/collecting-personal-information) and [meaningful consent guidance](https://www.priv.gc.ca/en/privacy-topics/collecting-personal-information/consent/gl_omc_201805/).
3. Inventory service providers, support access, hosting and backup locations. Assess contractual safeguards and required notices for processing outside Canada. Do not assume a Canadian hostname determines where records are stored.
4. Assign individual role access, quarterly access review, secure export handling, correction and access request procedures, retention periods approved for each data type, and a process for permanent deletion after retention and legal holds. Soft deletion alone is insufficient for permanent removal.
5. Rehearse containment, evidence preservation, risk assessment, contact escalation and notifications. Under Alberta PIPA, incidents presenting a real risk of significant harm require reporting to the OIPC. Review [Alberta organizational responsibilities and breach reporting](https://www.alberta.ca/organization-responsibilities-for-protecting-personal-information).
6. Record the reviewer, scope, date, unresolved issues and authorization before using real data. This checklist does not establish legal compliance.
