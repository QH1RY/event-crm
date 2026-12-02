# Staging evidence (2 December 2026)

Environment: Cloudflare Workers runtime via `wrangler pages dev` (wrangler 4.131.2) with a local D1 database built from
migrations 0001–0004 plus synthetic "existing" records and three assistant clients (Claude, Hermes, read-only). Synthetic data only.
Production was not contacted.

## Backup, migration and rollback
| Check | Result |
| --- | --- |
| Export the pre-release database (`wrangler d1 export --local`) | 6,338-byte SQL backup |
| Restore the backup into a fresh database | bookings 1, enquiries 1, ai_clients 3: identical |
| Detect applied migrations from the backup | 0001–0004 tables present, `enquiry_events` absent |
| Apply 0005 to the restored copy | table created; existing rows hash-identical before/after |
| Apply 0005 twice to staging | second run is a no-op |
| Code rollback: previous release (`main`) on the migrated database | health 200, enquiries and bookings listed normally |
| Data rollback: restore pre-migration backup into a new database | rows identical, no `enquiry_events` table |

## HTTP checks against the running CRM (21/21 passed)
Permission failures: no token 401 · wrong token 401 · read-only client creating an enquiry 403 · browser enquiry route without
Access 401 · browser events route without Access 401 · read-only client recording an event 403 · assistant confirming payment 403 ·
assistant confirming booking 403.

Journey: Gmail website-form email + voicemail alert → Hermes watcher creates **one** lead (alert ignored) → intake re-run from an
empty state creates **no duplicate** → Claude records `proposal_drafted` (retry = 200 duplicate) → status stays *New enquiry* →
an unsent draft is refused as "sent" by the verifier and by the CRM (400) → a SENT message passes verification → `proposal_sent`
recorded once (retry = 200) → status *Proposal sent* → lifecycle `proposal_sent` with exactly two events → the existing record is untouched (version 1).

## Live Gmail (info@photoboothslondon.co.uk), synthetic content
- Draft `r-8593771918298196298` to `test.client@example.com` with `TEST-Synthetic-Proposal.pdf` attached: raw MIME shows
  `multipart/mixed` with `Content-Type: application/pdf` and `Content-Disposition: attachment`. Its id was recorded on the
  staging lead `ENQ-2026-E8A448` as `proposal_drafted`.
- Sent folder count unchanged (4) throughout: nothing was sent.
- Real inbox, read-only: of 5 messages, the parser produced exactly 1 candidate (the website form); alerts and notices were ignored.

## Automated suites
`npm test`: 66 pass, 0 fail, 1 skipped (pre-existing skip) · `tests/test_gmail_poll.py` 12 · `tests/test_gmail_lifecycle.py` 9 ·
`tests/test_enquiry_intake.py` 4 · `npm run build` and `wrangler pages functions build` succeed.
