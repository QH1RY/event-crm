-- Lifecycle events for enquiries: proposal drafted/sent, customer replied, invoice created, payment confirmed, booking confirmed.
-- Append-only ledger. Additive and idempotent: new table and indexes only; existing data is not touched.
-- An event is evidence, not a booking. Nothing here creates or changes a booking.
CREATE TABLE IF NOT EXISTS enquiry_events (
  id TEXT PRIMARY KEY,
  enquiry_id TEXT NOT NULL,
  kind TEXT NOT NULL CHECK (kind IN ('proposal_drafted','proposal_sent','customer_replied','invoice_created','payment_confirmed','booking_confirmed')),
  idempotency_key TEXT NOT NULL UNIQUE,
  actor_type TEXT NOT NULL,
  actor_name TEXT NOT NULL,
  gmail_message_id TEXT,
  gmail_thread_id TEXT,
  gmail_draft_id TEXT,
  invoice_ref TEXT,
  amount_pence INTEGER CHECK (amount_pence IS NULL OR amount_pence >= 0),
  evidence TEXT,
  note TEXT,
  owner_override INTEGER NOT NULL DEFAULT 0,
  occurred_at TEXT,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY (enquiry_id) REFERENCES enquiries(id)
);
CREATE INDEX IF NOT EXISTS idx_enquiry_events_enquiry ON enquiry_events(enquiry_id, created_at);
-- The same Gmail message can only be recorded once per enquiry and kind.
CREATE UNIQUE INDEX IF NOT EXISTS uq_enquiry_events_message ON enquiry_events(enquiry_id, kind, gmail_message_id) WHERE gmail_message_id IS NOT NULL;
