# Gmail history: findings and safe recovery

## Findings (2 December 2026, read-only checks)
- The Google Workspace mailbox `info@photoboothslondon.co.uk` holds **no message older than 28 November 2026**, in any folder,
  including Trash and Spam. 12 Inbox messages, 4 Sent.
- Evidence of a gap: a thread from a client agency refers to their 4 November enquiry; only the 30 November reply exists in Gmail.
- The Microsoft 365 connector available to the assistant is signed in to a **different tenant** (`info@quirky-hire.co.uk`,
  a live mailbox with 18,583 messages since 2018). In that tenant `info@photoboothslondon.co.uk` does not exist, and the agency
  enquiry is not there either. The Photobooths London mailbox therefore lives in its own Microsoft tenant, which is still active
  (Microsoft Entra security notices for `photoboothslondon.co.uk` still arrive). Its content could not be inspected from here.

## Why the import is missing (to confirm in the Admin console)
The Gmail mailbox looks like a fresh mailbox that started receiving mail after the MX cut-over, with no import attached.
Most likely causes, in order: the data migration was never started (only DNS moved); it was started for a different user or
date range; or it failed on Microsoft consent. Confirm at **Google Admin → Data → Data import & export → Data migration (New)**:
the migration list, its status and the per-user report. This is read-only and only an administrator can see it.

## Safe recovery method
1. **Preserve the source first.** In the Photobooths London Microsoft 365 tenant, take a read-only export of the mailbox
   (Purview eDiscovery export or an Outlook PST export). Do not delete or modify the mailbox; keep the licence until step 5 passes.
2. **Measure the source.** Note the Inbox item count and date range for the last 12 months, so the result can be checked.
3. **Migrate with Google's Data Migration service (New) from Microsoft 365**, connected with Microsoft admin consent
   (read-only access to the source). Scope (approved): user `info@photoboothslondon.co.uk`, date range = last 12 months, **Inbox only**, including attachments. Any wider scope (Sent Items, other folders, longer range) needs the owner's approval.
   Attachments are migrated with each message. To catch up or retry, use the service's **delta migration** on the same
   migration, which copies only items not already migrated, rather than starting a new migration. Do not run two different migration tools against the same mailbox.
4. **Protect the CRM.** The Gmail watcher (`scripts/gmail_poll.py`) ignores any message dated before its baseline, so migrated
   history never becomes a new lead, reply or "sent" event. Historical leads, if wanted, are a separate, reviewed backfill.
5. **Verify.** Compare the Gmail count for the migrated Inbox and date range with step 2, spot-check messages with attachments, and search for
   duplicate Message-IDs. Only then consider retiring the Microsoft mailbox.

## Decisions needed from the owner
- Admin access to check the migration report (Google) and the source mailbox counts (Microsoft, Photobooths London tenant).
- Approval to run step 3. DNS and Microsoft 365 settings are not changed by this method.
