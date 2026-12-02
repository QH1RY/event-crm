// Lifecycle events: evidence rules, idempotency, ownership and booking safeguards.
import test from 'node:test'
import assert from 'node:assert/strict'
import { fixture, loadModule, actor, user, base } from './_enquiry-helpers.mjs'

const enq = await loadModule('functions/api/_enquiries.ts')
const ev = await loadModule('functions/api/_enquiry_events.ts')
const hermes = { name: 'Hermes', type: 'ai' }, claude = { name: 'Claude', type: 'ai' }

async function newEnquiry(db, extra = {}) {
  const r = await enq.createEnquiry(db, { ...base, source_mailbox: 'info@photoboothslondon.co.uk', source_conversation_id: 'thread-' + Math.random(), source_message_id: 'msg-' + Math.random(), ...extra }, hermes)
  assert.equal(r.status, 201); return r.json()
}
const send = (db, id, p, who = claude) => ev.recordEvent(db, id, p, who)
const sentEvent = (n = 1) => ({ kind: 'proposal_sent', idempotency_key: 'sent-key-' + n, gmail_message_id: 'gm-' + n, gmail_thread_id: 'gt-1', verified_sent: true, occurred_at: '2026-12-02T11:26:48Z', proposal_url: 'https://claude.ai/artifact/test' })

test('proposal_drafted needs a Gmail draft id or proposal link and changes nothing else', async () => {
  const { db } = fixture(); const e = await newEnquiry(db)
  assert.equal((await send(db, e.id, { kind: 'proposal_drafted', idempotency_key: 'draft-key-1' })).status, 400)
  const r = await send(db, e.id, { kind: 'proposal_drafted', idempotency_key: 'draft-key-1', gmail_draft_id: 'r123' })
  assert.equal(r.status, 201); assert.equal((await r.json()).lifecycle, 'proposal_drafted')
  assert.equal((await enq.readEnquiry(db, e.id)).status, 'New enquiry')
})

test('proposal_sent needs Gmail evidence and only then moves the enquiry to Proposal sent', async () => {
  const { db } = fixture(); const e = await newEnquiry(db)
  for (const bad of [{ gmail_message_id: undefined }, { gmail_thread_id: undefined }, { verified_sent: false }, { verified_sent: undefined }, { occurred_at: undefined }]) {
    const r = await send(db, e.id, { ...sentEvent(), ...bad }); assert.equal(r.status, 400, JSON.stringify(bad))
  }
  assert.equal((await enq.readEnquiry(db, e.id)).status, 'New enquiry')
  const r = await send(db, e.id, sentEvent()); assert.equal(r.status, 201)
  const after = await enq.readEnquiry(db, e.id)
  assert.equal(after.status, 'Proposal sent'); assert.equal(after.proposal_url, 'https://claude.ai/artifact/test'); assert.equal(after.version, e.version + 1)
})

test('duplicate events never create duplicate records (idempotency key and Gmail message id)', async () => {
  const { db, sql } = fixture(); const e = await newEnquiry(db)
  const a = await send(db, e.id, sentEvent()); const b = await send(db, e.id, sentEvent())
  assert.equal(a.status, 201); assert.equal(b.status, 200); assert.equal((await b.json()).duplicate, true)
  // same Gmail message under a different key is still the same event
  const c = await send(db, e.id, { ...sentEvent(), idempotency_key: 'another-key-9' }); assert.equal(c.status, 200)
  assert.equal(sql.prepare('SELECT COUNT(*) AS n FROM enquiry_events').get().n, 1)
  assert.equal((await enq.readEnquiry(db, e.id)).version, e.version + 1) // side effect applied once
  // a key reused for something different is a conflict
  assert.equal((await send(db, e.id, { kind: 'invoice_created', idempotency_key: 'sent-key-1', invoice_ref: 'QH021226CB' })).status, 409)
})

test('an invoice is never proof of payment, and AI clients cannot confirm payment or booking', async () => {
  const { db } = fixture(); const e = await newEnquiry(db)
  await send(db, e.id, sentEvent())
  const inv = await send(db, e.id, { kind: 'invoice_created', idempotency_key: 'inv-key-1', invoice_ref: 'QH021226CB', amount_pence: 151080 })
  assert.equal(inv.status, 201); assert.equal((await inv.json()).lifecycle, 'invoice_created')
  assert.equal((await enq.readEnquiry(db, e.id)).status, 'Proposal sent') // unchanged by an invoice
  for (const kind of ['payment_confirmed', 'booking_confirmed']) {
    for (const who of [claude, hermes]) assert.equal((await send(db, e.id, { kind, idempotency_key: 'k-' + kind, evidence: 'x', note: 'x', owner_override: true }, who)).status, 403)
  }
  assert.equal((await ev.listEvents(db, e.id).then(r => r.json())).lifecycle, 'invoice_created')
})

test('payment needs evidence; booking needs verified payment or a recorded owner authorisation', async () => {
  const { db } = fixture(); const e = await newEnquiry(db)
  await send(db, e.id, sentEvent())
  assert.equal((await send(db, e.id, { kind: 'payment_confirmed', idempotency_key: 'pay-key-1' }, user)).status, 400)
  // booking without payment or authorisation is refused
  assert.equal((await send(db, e.id, { kind: 'booking_confirmed', idempotency_key: 'book-key-1' }, user)).status, 409)
  assert.equal((await send(db, e.id, { kind: 'booking_confirmed', idempotency_key: 'book-key-1', owner_override: true }, user)).status, 409) // override needs a note
  assert.equal((await enq.readEnquiry(db, e.id)).status, 'Proposal sent')
  const pay = await send(db, e.id, { kind: 'payment_confirmed', idempotency_key: 'pay-key-1', evidence: 'Bank ref QH021226CB' }, user); assert.equal(pay.status, 201)
  const book = await send(db, e.id, { kind: 'booking_confirmed', idempotency_key: 'book-key-1' }, user)
  assert.equal(book.status, 201); assert.equal((await book.json()).lifecycle, 'booking_confirmed')
  assert.equal((await enq.readEnquiry(db, e.id)).status, 'Won') // a label only
})

test('owner override is recorded with a note and is person-only', async () => {
  const { db, sql } = fixture(); const e = await newEnquiry(db)
  const r = await send(db, e.id, { kind: 'booking_confirmed', idempotency_key: 'book-key-2', owner_override: true, note: 'Ryan authorised by phone, payment link pending' }, user)
  assert.equal(r.status, 201)
  const row = sql.prepare('SELECT owner_override, note, actor_type FROM enquiry_events').get()
  assert.deepEqual({ ...row }, { owner_override: 1, note: 'Ryan authorised by phone, payment link pending', actor_type: 'user' })
})

test('a reply before any proposal is recorded but does not advance the lifecycle', async () => {
  const { db } = fixture(); const e = await newEnquiry(db)
  const r = await send(db, e.id, { kind: 'customer_replied', idempotency_key: 'reply-key-1', gmail_message_id: 'gm-reply-1', occurred_at: '2026-11-30T21:58:25Z' }, hermes)
  assert.equal(r.status, 201); assert.equal((await r.json()).lifecycle, 'new_enquiry')
  await send(db, e.id, sentEvent())
  assert.equal((await ev.listEvents(db, e.id).then(r => r.json())).lifecycle, 'customer_replied')
})

test('Won and Lost enquiries are never moved back by events, and the booking tables are untouched', async () => {
  const { db, sql } = fixture(); const e = await newEnquiry(db)
  await enq.mutateEnquiry(db, e.id, { version: e.version, status: 'Lost' }, user)
  await send(db, e.id, sentEvent())
  assert.equal((await enq.readEnquiry(db, e.id)).status, 'Lost')
  assert.equal(sql.prepare('SELECT COUNT(*) AS n FROM bookings').get().n, 0)
})

test('events are validated: unknown fields, kinds, amounts and a missing key are rejected', async () => {
  const { db } = fixture(); const e = await newEnquiry(db)
  const bad = [{ kind: 'invoice_paid', idempotency_key: 'k-12345678' }, { kind: 'invoice_created', invoice_ref: 'x' }, { kind: 'invoice_created', idempotency_key: 'k-12345678', invoice_ref: 'x', amount_pence: -1 },
    { kind: 'invoice_created', idempotency_key: 'k-12345678', invoice_ref: 'x', status: 'Won' }, { kind: 'proposal_drafted', idempotency_key: 'k-12345678', proposal_url: 'javascript:alert(1)' }]
  for (const p of bad) assert.equal((await send(db, e.id, p)).status, 400, JSON.stringify(p))
  assert.equal((await send(db, 'missing', { kind: 'invoice_created', idempotency_key: 'k-12345678', invoice_ref: 'x' })).status, 404)
})

// ---- Route level: bearer tokens, permissions and Cloudflare Access ----
const route = p => loadModule('functions/api/' + p)
const aiEvents = await route('ai/enquiries/[id]/events.ts'), webEvents = await route('enquiries/[id]/events.ts')
const aiList = await route('ai/enquiries/index.ts'), middleware = await route('_middleware.ts')
const { sha256 } = await route('ai/_auth.ts')
const req = (path, method = 'GET', body, token) => new Request('https://crm.example.test' + path, {
  method, headers: { ...(token ? { authorization: 'Bearer ' + token } : {}), 'content-type': 'application/json' }, body: body === undefined ? undefined : JSON.stringify(body) })
async function aiClient(sql, token, perms = {}) {
  const p = { can_read: 1, can_create: 1, can_update: 1, ...perms }
  sql.prepare('INSERT INTO ai_clients (id,name,key_hash,can_read,can_create,can_update) VALUES (?,?,?,?,?,?)').run(token, 'Client ' + token, await sha256(token), p.can_read, p.can_create, p.can_update)
}
const call = (mod, fn, db, request, id) => mod[fn]({ env: { DB: db }, request, params: id ? { id } : {} })

test('AI events route: needs a valid token, update permission, and cannot confirm payment or booking', async () => {
  const { db, sql } = fixture(); await aiClient(sql, 'writer'); await aiClient(sql, 'reader', { can_update: 0 })
  const created = await (await call(aiList, 'onRequestPost', db, req('/api/ai/enquiries', 'POST', { ...base, source_mailbox: 'info@photoboothslondon.co.uk', source_message_id: 'm-1' }, 'writer'))).json()
  const url = '/api/ai/enquiries/' + created.id + '/events'
  const ok = { kind: 'proposal_drafted', idempotency_key: 'route-key-1', gmail_draft_id: 'r1' }
  assert.equal((await call(aiEvents, 'onRequestPost', db, req(url, 'POST', ok), created.id)).status, 401)
  assert.equal((await call(aiEvents, 'onRequestPost', db, req(url, 'POST', ok, 'nobody'), created.id)).status, 401)
  assert.equal((await call(aiEvents, 'onRequestPost', db, req(url, 'POST', ok, 'reader'), created.id)).status, 403)
  assert.equal((await call(aiEvents, 'onRequestPost', db, req(url, 'POST', ok, 'writer'), created.id)).status, 201)
  assert.equal((await call(aiEvents, 'onRequestPost', db, req(url, 'POST', ok, 'writer'), created.id)).status, 200) // retry is harmless
  for (const kind of ['payment_confirmed', 'booking_confirmed'])
    assert.equal((await call(aiEvents, 'onRequestPost', db, req(url, 'POST', { kind, idempotency_key: 'route-' + kind, evidence: 'x', owner_override: true, note: 'x' }, 'writer'), created.id)).status, 403)
  const list = await (await call(aiEvents, 'onRequestGet', db, req(url, 'GET', undefined, 'reader'), created.id)).json()
  assert.equal(list.events.length, 1); assert.equal(list.lifecycle, 'proposal_drafted')
  assert.equal(Object.keys({ ...aiEvents, ...webEvents }).every(k => /^onRequest(Get|Post)$/.test(k)), true) // no PATCH or DELETE: events are append-only
})

test('browser events route sits behind Cloudflare Access', async () => {
  const { db } = fixture()
  const r = await middleware.onRequest({ request: req('/api/enquiries/x/events', 'POST', {}), env: { ACCESS_TEAM_DOMAIN: 'team.cloudflareaccess.com', ACCESS_AUD: 'aud' }, next: async () => new Response('reached') })
  assert.equal(r.status, 401) // no Access token: the handler is never reached
  assert.equal((await call(webEvents, 'onRequestGet', db, req('/api/enquiries/x/events'), 'x')).status, 404)
})

test('an intake job can look up whether a Gmail thread already belongs to an enquiry', async () => {
  const { db } = fixture()
  await enq.createEnquiry(db, { ...base, source_mailbox: 'Info@PhotoboothsLondon.co.uk', source_conversation_id: 'thread-known', source_message_id: 'm-1' }, hermes)
  const find = async q => (await (await enq.listEnquiries(db, q)).json())
  assert.equal((await find({ source_mailbox: 'info@photoboothslondon.co.uk', source_conversation_id: 'thread-known' })).total, 1)
  assert.equal((await find({ source_mailbox: 'info@photoboothslondon.co.uk', source_conversation_id: 'thread-other' })).total, 0)
  assert.equal((await enq.listEnquiries(db, { source_conversation_id: 'thread-known' })).status, 400)
})
