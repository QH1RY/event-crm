# Release: Gmail intake and enquiry lifecycle (feature/gmail-lifecycle-events)

Nothing in this release changes existing tables, routes or data. It adds one table (`enquiry_events`), event routes, a source-thread
filter on the enquiry list, and host scripts. **Every step below is run by the owner.** Assistants never hold Cloudflare or D1 credentials.

## 0. Pre-flight (read-only)
```bash
npx wrangler whoami                                                   # correct Cloudflare account
npx wrangler d1 execute event-crm-db --remote --command \
  "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"   # which migrations are applied
```
Expected before release: `ai_clients, audit_log, bookings, checklist_items` (+ `enquiries, enquiry_audit, enquiry_messages` if 0004 is live).
**If the enquiry tables are missing, 0004 was never deployed: apply 0004 first (it is part of the same release train).**

## 1. Back up production and prove the backup restores
```bash
npx wrangler d1 export event-crm-db --remote --output=backups/event-crm-$(date +%Y%m%d-%H%M).sql   # keep OUTSIDE git
npx wrangler d1 time-travel info event-crm-db                                                     # note the current bookmark too
# restore test into a throwaway local database (does not touch production):
npx wrangler d1 execute event-crm-db --local --persist-to /tmp/restore-test --file=backups/<file>.sql
npx wrangler d1 execute event-crm-db --local --persist-to /tmp/restore-test --command \
  "SELECT (SELECT count(*) FROM bookings) b,(SELECT count(*) FROM enquiries) e,(SELECT count(*) FROM ai_clients) a"
```
Compare the counts with production (`--remote`). Do not continue if they differ.

## 2. Migrate (additive, idempotent)
```bash
npx wrangler d1 execute event-crm-db --remote --file=migrations/0004_enquiries.sql      # only if missing in step 0
npx wrangler d1 execute event-crm-db --remote --file=migrations/0005_enquiry_events.sql
```
Re-running either file is safe (`IF NOT EXISTS`). Alternative: open `/api/setup` once through Access (creates the same objects).

## 3. Deploy the code
The Pages project is connected to GitHub: **merging this pull request into `main` deploys production automatically.**
Merge only after steps 0–2 are done, so the new table exists before the new code goes live. Keep the PR in draft until then.
Branch pushes create Access-protected preview deployments (for example `https://<hash>.event-crm-c8u.pages.dev`); check in
Pages → Settings → Functions which D1 database the **Preview** environment binds. If it is the production database, the preview's
new event routes return errors until 0005 is applied (no data is written); bind a separate preview database if you prefer.

## 4. Cloudflare configuration
| Item | Where | Value |
| --- | --- | --- |
| `DB` binding | Pages → Settings → Functions (Production and Preview) | `event-crm-db` |
| `ACCESS_TEAM_DOMAIN`, `ACCESS_AUD` | Pages → Settings → Variables (already in `wrangler.toml`) | unchanged |
| Access application | Zero Trust → Access → Applications | keep protecting the whole host |
| Service tokens | Zero Trust → Access → Service Auth | **two**: `crm-hermes`, `crm-claude`; add an Access policy "Service Auth" for them, path `/api/ai/*` only |

## 5. Assistant credentials (separate per assistant, never in git)
| Secret | Hermes host | Claude host |
| --- | --- | --- |
| `CRM_BASE_URL` | `https://event-crm-c8u.pages.dev` | same |
| `CRM_AI_TOKEN` | from `scripts/new_ai_client.py --name Hermes` | `--name Claude` |
| `CF_ACCESS_CLIENT_ID/SECRET` | `crm-hermes` service token | `crm-claude` service token |
| Gmail OAuth | `GMAIL_CLIENT_ID/SECRET/REFRESH_TOKEN`, scope `gmail.readonly` | `GMAIL_DRAFT_CLIENT_ID/SECRET/REFRESH_TOKEN`, scope `gmail.compose` |

`new_ai_client.py` writes the raw token to a mode-600 file outside the repository and prints one `INSERT` containing only the hash.
Run each `INSERT` in the D1 console. Permissions: Hermes read/create/update; Claude read/update; both archive=0, delete=0.
Google has no drafts-only scope: `gmail.compose` can send, so Claude's draft tool exposes only `drafts.create`, and sending stays manual.

## 6. Verify (production, no client contact)
1. `GET /api/ai/health` → 200. `GET /api/ai/enquiries` without a token → 401 (or Access 302/403).
2. With each assistant's token + service token: `GET /api/ai/enquiries?limit=1` → 200.
3. Create one enquiry named `[TEST] Release check` (source `test@example.com`), record `proposal_drafted`, repeat it (expect 200 duplicate), then mark it **Lost** in the UI. Enquiries cannot be deleted by design.
4. Run `python scripts/gmail_poll.py --state-dir ~/.hermes/gmail-state` (preview) twice: first run sets the baseline, second shows only new mail.

## 7. Rollback
- **Code only** (preferred): Pages → Deployments → roll back to the previous production deployment (or revert the merge commit). Tested: the previous release runs normally on a database that has `enquiry_events` (unused).
- **Data** (only if data is damaged): `npx wrangler d1 time-travel restore event-crm-db --bookmark=<step 1 bookmark>`, or restore the step-1 export into a new database and rebind. Tested: the pre-migration export restores with identical rows and no `enquiry_events` table.
- Stop Hermes' scheduled job first so nothing writes during a rollback.

## Deployment checklist
- [ ] Step 0 shows the expected tables; 0004 status known
- [ ] Production export taken, restored locally, counts match; time-travel bookmark noted
- [ ] 0005 applied (and 0004 if missing)
- [ ] PR merged to `main` (this deploys production); health 200; unauthenticated 401
- [ ] Two service tokens and two `ai_clients` rows created; tokens only in host secret stores
- [ ] Hermes Gmail credential is `gmail.readonly`; Claude's is `gmail.compose`; both for `info@photoboothslondon.co.uk`
- [ ] Release check enquiry created, duplicate refused, marked Lost
- [ ] Gmail watcher baseline set; preview shows no historical imports
- [ ] Watcher scheduled (every 5 minutes) only after the above
