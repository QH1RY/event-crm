// End-to-end, non-production: a clearly labelled TEST Gmail enquiry goes through the real Gmail adapter (Python)
// and the real CRM functions (in-memory SQLite). Synthetic data only.
import test from 'node:test'
import assert from 'node:assert/strict'
import { execFileSync } from 'node:child_process'
import { writeFileSync, mkdtempSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { createHash } from 'node:crypto'
import { fixture, loadModule, user } from './_enquiry-helpers.mjs'

const enq = await loadModule('functions/api/_enquiries.ts')
const ev = await loadModule('functions/api/_enquiry_events.ts')
const hermes = { name: 'Hermes', type: 'ai' }, claude = { name: 'Claude', type: 'ai' }
const FORM = 'NEW WEBSITE ENQUIRY\n\nphotoboothslondon.co.uk\n\n----------------------------------------\n\nName\n\n[TEST] Sample Client\n\nCompany\n\n—\n\nEmail\n\nsample.client@example.com\n\nTelephone\n\nNot provided\n\nEvent date\n\n2026-12-10\n\nVenue\n\nSample Test Venue\n\nExperience\n\nNot sure yet\n\nEvent type\n\nCorporate Christmas party\n\nGuests\n\n60\n\nMessage\n\nTEST ENQUIRY - integration check\n\n----------------------------------------\n\nSource page\n\nhttps://example.com/contact\n'
const gmail = [
  { id: 'test-msg-1', threadId: 'test-thread-1', subject: 'New Website Enquiry – Not sure yet – [TEST] Sample Client', sender: 'info@notify.photoboothslondon.co.uk', toRecipients: ['info@photoboothslondon.co.uk'], date: '2026-12-02T09:00:00Z', labelIds: ['INBOX'], plaintextBody: FORM },
  { id: 'test-msg-2', threadId: 'test-thread-2', subject: 'You have a new voicemail', sender: 'noreply@callfile.example', toRecipients: ['info@photoboothslondon.co.uk'], date: '2026-12-02T09:05:00Z', labelIds: ['INBOX'], plaintextBody: 'You have a new voicemail' },
]
function candidates() {
  const dir = mkdtempSync(join(tmpdir(), 'gmail-e2e-')); const file = join(dir, 'in.json'); writeFileSync(file, JSON.stringify(gmail))
  return JSON.parse(execFileSync('python3', ['scripts/gmail_lifecycle.py', 'intake', '--input', file], { encoding: 'utf8' })).candidates
}
const snapshot = sql => createHash('sha256').update(JSON.stringify(['bookings', 'enquiries'].map(t => sql.prepare('SELECT * FROM ' + t + " WHERE id LIKE 'existing-%' ORDER BY id").all()))).digest('hex')

test('TEST enquiry: Gmail -> CRM once -> drafted -> sent (verified) -> replied -> invoice; existing data untouched', async () => {
  const { db, sql } = fixture()
  // Existing records that must not change.
  sql.exec("INSERT INTO bookings (id,reference,client_name,event_name,brand,service,event_date) VALUES ('existing-b1','B-1','Existing Client','Gala','Photobooths London','Booth','2026-12-20')")
  sql.exec("INSERT INTO enquiries (id,reference,client_name,status) VALUES ('existing-e1','ENQ-0','Existing Lead','Proposal sent')")
  const before = snapshot(sql)

  const found = candidates()
  assert.equal(found.length, 1) // the voicemail alert is ignored
  const c = found[0]
  assert.equal(c.client_name, '[TEST] Sample Client'); assert.equal(c.brand, 'Photobooths London'); assert.equal(c.guest_count, 60)

  // Enters the CRM exactly once, however many times intake runs.
  const first = await enq.createEnquiry(db, c, hermes); assert.equal(first.status, 201)
  const again = await enq.createEnquiry(db, c, hermes); assert.equal(again.status, 200)
  const e = await first.json()
  assert.equal(sql.prepare("SELECT COUNT(*) AS n FROM enquiries WHERE source_message_id='test-msg-1'").get().n, 1)

  // Claude reports the PDF and the Gmail draft; repeats are harmless.
  const drafted = { kind: 'proposal_drafted', idempotency_key: 'test-drafted-1', gmail_draft_id: 'r-test-draft', proposal_url: 'https://claude.ai/artifact/test' }
  assert.equal((await ev.recordEvent(db, e.id, drafted, claude)).status, 201)
  assert.equal((await ev.recordEvent(db, e.id, drafted, claude)).status, 200)
  assert.equal((await enq.readEnquiry(db, e.id)).status, 'New enquiry') // a draft is not a sent proposal

  // A draft cannot be reported as sent; only a message Gmail shows as SENT can.
  const notSent = { kind: 'proposal_sent', idempotency_key: 'test-sent-x', gmail_message_id: 'draft-msg', gmail_thread_id: 't', occurred_at: '2026-12-02T10:00:00Z', verified_sent: false }
  assert.equal((await ev.recordEvent(db, e.id, notSent, hermes)).status, 400)
  const sent = { kind: 'proposal_sent', idempotency_key: 'test-sent-1', gmail_message_id: 'test-sent-msg', gmail_thread_id: 'test-sent-thread', occurred_at: '2026-12-02T10:00:00Z', verified_sent: true }
  assert.equal((await ev.recordEvent(db, e.id, sent, hermes)).status, 201)
  assert.equal((await ev.recordEvent(db, e.id, sent, hermes)).status, 200)
  assert.equal((await enq.readEnquiry(db, e.id)).status, 'Proposal sent')

  assert.equal((await ev.recordEvent(db, e.id, { kind: 'customer_replied', idempotency_key: 'test-reply-1', gmail_message_id: 'test-reply-msg', occurred_at: '2026-12-02T12:00:00Z' }, hermes)).status, 201)
  assert.equal((await ev.recordEvent(db, e.id, { kind: 'invoice_created', idempotency_key: 'test-inv-1', invoice_ref: 'QHTEST021226' }, claude)).status, 201)
  // Agents cannot take it further; only a person with evidence can.
  assert.equal((await ev.recordEvent(db, e.id, { kind: 'payment_confirmed', idempotency_key: 'test-pay-1', evidence: 'x' }, hermes)).status, 403)
  assert.equal((await ev.recordEvent(db, e.id, { kind: 'booking_confirmed', idempotency_key: 'test-book-1' }, user)).status, 409)

  const state = await (await ev.listEvents(db, e.id)).json()
  assert.equal(state.lifecycle, 'invoice_created')
  assert.deepEqual(state.events.map(x => x.kind), ['proposal_drafted', 'proposal_sent', 'customer_replied', 'invoice_created'])
  assert.equal(sql.prepare("SELECT COUNT(*) AS n FROM enquiry_events WHERE enquiry_id=?").get(e.id).n, 4)
  assert.equal(snapshot(sql), before) // existing customer data unchanged
  assert.equal(sql.prepare('SELECT COUNT(*) AS n FROM bookings').get().n, 1) // no booking created
})
