# Gmail intake and enquiry lifecycle events

Extends the existing Enquiry CRM. **No new database, gateway or credential type**: the CRM's controlled assistant API
(`/api/ai/*`, per-assistant bearer tokens hashed in `ai_clients`, audit, version checks, source de-duplication) is the single writer.

## Current state
Built and tested on branch `feature/gmail-lifecycle-events`, including a staging run in the Workers runtime ([evidence](STAGING-EVIDENCE.md)). **Not deployed.** Migration 0005 has not been applied to production. Release steps: [DEPLOYMENT.md](DEPLOYMENT.md). Mail history: [GMAIL-HISTORY-RECOVERY.md](GMAIL-HISTORY-RECOVERY.md).

## What it adds
- `migrations/0005_enquiry_events.sql`: an append-only `enquiry_events` ledger (new table only; idempotent; mirrored in `/api/setup`).
- `POST/GET /api/ai/enquiries/:id/events` (assistants) and `/api/enquiries/:id/events` (people, behind Cloudflare Access). No edit or delete routes.
- `scripts/gmail_lifecycle.py`: Gmail adapter that reuses `enquiry_intake.py`, a sent-message verifier and an idempotent CRM client.
- `scripts/gmail_poll.py` (Hermes): incremental Gmail watcher using the history API; detects website forms, **new enquiries inside existing threads**, and replies in known threads; ignores mail dated before its baseline.
- `scripts/gmail_draft.py` (Claude): creates a Gmail draft with the proposal PDF attached (up to Gmail's limit), in the client's thread when known. No send function.
- `scripts/new_ai_client.py`: creates a per-assistant CRM token on the host; only the hash goes to D1.

## Lifecycle
`new_enquiry → proposal_drafted → proposal_sent → customer_replied → invoice_created → payment_confirmed → booking_confirmed`

| Event | Who may record it | Evidence required | Effect on the enquiry |
| --- | --- | --- | --- |
| proposal_drafted | assistant or person | Gmail draft id or proposal link | none (status unchanged) |
| proposal_sent | assistant or person | Gmail message + thread id, `verified_sent: true`, send time | status → Proposal sent (only from New / Awaiting details / Follow-up due) |
| customer_replied | assistant or person | Gmail message id | last contact updated; counts only after a proposal was sent |
| invoice_created | assistant or person | invoice reference | none. **Never proof of payment** |
| payment_confirmed | **person only** | payment evidence (bank or payment reference) | none |
| booking_confirmed | **person only** | a payment_confirmed event, or `owner_override` with a written note | status → Won (a label; no booking is created) |

`verified_sent` is set only by `gmail_lifecycle.verified_sent_event`, which requires the Gmail SENT label, the business
mailbox as sender, the enquiry's contact as recipient, a PDF attachment, and a send time after the enquiry was created.

## Duplicate protection
- Enquiries: existing source key (mailbox + Gmail thread, or mailbox + message).
- Events: required `idempotency_key` (unique), plus one event per enquiry, kind and Gmail message. Repeats return `200` with `duplicate: true`.
- Event, enquiry change and audit row commit in one D1 batch.

## Processing each message once
1. Gmail history checkpoint: each run asks only for changes since the last `historyId`; it advances only after the whole batch succeeds.
2. Processed-message ledger on the host: a message id handled once is skipped on every later run, even after a crash.
3. CRM idempotency: enquiries by mailbox + thread; events by idempotency key and by Gmail message id. A retry returns `200 duplicate`.

## Cost and load
One small Gmail API call every 5 minutes when nothing changes. No AI is used to read or classify mail. AI is used only to write
proposals and, if wanted, to summarise a new enquiry for Ryan (once per notice).

## Agent ownership
| Task | Owner | CRM permission |
| --- | --- | --- |
| Watch Gmail, flag urgent, summarise, run intake | Hermes | `ai_clients`: read, create, update (events except payment/booking) |
| Proposal PDF, Gmail draft, `proposal_drafted` / `invoice_created` events | Claude | read, update |
| Review and send from Gmail | Ryan | Gmail only |
| `proposal_sent` | Hermes, after reading the SENT message back from Gmail | update |
| Payment and booking confirmation | Ryan, in the CRM UI (Access) | person only |

No assistant sends email. Assistants never get D1 or Cloudflare credentials.

## Activation (needs the owner's approval)
1. Back up production D1, apply `0005_enquiry_events.sql` (or call `/api/setup`), then deploy this branch.
2. Create separate `ai_clients` rows for Claude and Hermes (archive=0, delete=0). Store raw tokens only in each host's secret store.
3. Create a Cloudflare Access service token for the assistant hosts if Access covers `/api/ai/*`.
4. Give Hermes its own read-only Gmail credential for `info@photoboothslondon.co.uk` (Google OAuth, `gmail.readonly`, plus `gmail.labels` if it should label). Never in this repository.
5. Run intake in preview, then `--ingest`, then confirm records in the CRM before scheduling.

## Known limits
- A new enquiry sent as a reply in an old thread (subject starting `Re:`) is skipped by the conservative parser and needs Hermes to flag it.
- The Worker trusts the reporter's Gmail evidence; it does not call Gmail itself.
- Gmail does not allow labels on drafts.
