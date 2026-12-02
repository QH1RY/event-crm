// Enquiry lifecycle events. An append-only ledger beside the existing enquiry pipeline.
// Events are evidence only: nothing here creates or confirms a booking, and an invoice is never proof of payment.
import { json, readEnquiry } from './_enquiries'
import type { Actor } from './_enquiries'

export const KINDS = ['proposal_drafted', 'proposal_sent', 'customer_replied', 'invoice_created', 'payment_confirmed', 'booking_confirmed']
// Lifecycle stage order. customer_replied only counts once a proposal has been sent.
const RANK: Record<string, number> = { proposal_drafted: 1, proposal_sent: 2, customer_replied: 3, invoice_created: 4, payment_confirmed: 5, booking_confirmed: 6 }
const STAGE_NAME = ['new_enquiry', 'proposal_drafted', 'proposal_sent', 'customer_replied', 'invoice_created', 'payment_confirmed', 'booking_confirmed']
const PERSON_ONLY = ['payment_confirmed', 'booking_confirmed']
const MOVABLE = ["'New enquiry'", "'Awaiting details'", "'Follow-up due'"]

const fields = ['kind', 'idempotency_key', 'gmail_message_id', 'gmail_thread_id', 'gmail_draft_id', 'invoice_ref', 'amount_pence', 'evidence', 'note', 'owner_override', 'occurred_at', 'proposal_url', 'verified_sent']
const limits: Record<string, number> = { idempotency_key: 200, gmail_message_id: 512, gmail_thread_id: 512, gmail_draft_id: 512, invoice_ref: 100, evidence: 500, note: 1000 }

const validTime = (v: string) => !isNaN(Date.parse(v)) && /^\d{4}-\d{2}-\d{2}T/.test(v)
const validUrl = (v: string) => { try { const u = new URL(v); return (u.protocol === 'http:' || u.protocol === 'https:') && !u.username && !u.password } catch { return false } }

export function lifecycle(events: { kind: string }[]) {
  const kinds = new Set(events.map(e => e.kind))
  let rank = 0
  for (const k of kinds) {
    if (k === 'customer_replied' && !kinds.has('proposal_sent')) continue
    rank = Math.max(rank, RANK[k])
  }
  return STAGE_NAME[rank]
}

export async function listEvents(db: D1Database, enquiryId: string) {
  if (!await readEnquiry(db, enquiryId)) return json({ error: 'Enquiry not found' }, 404)
  const { results } = await db.prepare('SELECT * FROM enquiry_events WHERE enquiry_id=? ORDER BY created_at, rowid').bind(enquiryId).all<any>()
  return json({ enquiry_id: enquiryId, lifecycle: lifecycle(results), events: results })
}

export async function recordEvent(db: D1Database, enquiryId: string, p: any, actor: Actor) {
  if (!p || typeof p !== 'object' || Array.isArray(p)) return json({ error: 'Expected a JSON object' }, 400)
  for (const k of Object.keys(p)) if (!fields.includes(k)) return json({ error: k + ' is not a supported field' }, 400)
  if (typeof p.kind !== 'string' || !KINDS.includes(p.kind)) return json({ error: 'kind must be one of: ' + KINDS.join(', ') }, 400)
  const key = p.idempotency_key
  if (typeof key !== 'string' || key.trim().length < 8) return json({ error: 'idempotency_key is required (at least 8 characters)' }, 400)

  const v: Record<string, any> = { kind: p.kind, idempotency_key: key.trim() }
  for (const k of Object.keys(limits)) {
    if (k === 'idempotency_key' || p[k] === undefined || p[k] === null) continue
    if (typeof p[k] !== 'string') return json({ error: k + ' must be text' }, 400)
    const t = p[k].trim()
    if (t.length > limits[k]) return json({ error: k + ' must be at most ' + limits[k] + ' characters' }, 400)
    if (t) v[k] = t
  }
  if (p.amount_pence !== undefined && p.amount_pence !== null) {
    if (!Number.isSafeInteger(p.amount_pence) || p.amount_pence < 0) return json({ error: 'amount_pence must be a whole number of pence, zero or more' }, 400)
    v.amount_pence = p.amount_pence
  }
  if (p.owner_override !== undefined && typeof p.owner_override !== 'boolean') return json({ error: 'owner_override must be true or false' }, 400)
  v.owner_override = p.owner_override ? 1 : 0
  if (p.occurred_at !== undefined && p.occurred_at !== null) {
    if (typeof p.occurred_at !== 'string' || !validTime(p.occurred_at)) return json({ error: 'occurred_at must be an ISO date-time' }, 400)
    v.occurred_at = new Date(p.occurred_at).toISOString()
  }
  if (p.proposal_url !== undefined && p.proposal_url !== null && (typeof p.proposal_url !== 'string' || !validUrl(p.proposal_url))) return json({ error: 'proposal_url must be an http(s) URL without embedded credentials' }, 400)
  if (p.verified_sent !== undefined && typeof p.verified_sent !== 'boolean') return json({ error: 'verified_sent must be true or false' }, 400)

  // Who may record what.
  if (PERSON_ONLY.includes(v.kind) && actor.type === 'ai') return json({ error: 'Only a person can record ' + v.kind }, 403)

  // Evidence rules per kind.
  if (v.kind === 'proposal_drafted' && !v.gmail_draft_id && !p.proposal_url) return json({ error: 'proposal_drafted needs gmail_draft_id or proposal_url' }, 400)
  if (v.kind === 'proposal_sent') {
    if (!v.gmail_message_id || !v.gmail_thread_id) return json({ error: 'proposal_sent needs the Gmail message id and thread id of the sent message' }, 400)
    if (p.verified_sent !== true) return json({ error: 'proposal_sent needs verified_sent: true, meaning the message was read back from Gmail with the SENT label' }, 400)
    if (!v.occurred_at) return json({ error: 'proposal_sent needs occurred_at, the time Gmail sent the message' }, 400)
  }
  if (v.kind === 'customer_replied' && !v.gmail_message_id) return json({ error: 'customer_replied needs the Gmail message id of the reply' }, 400)
  if (v.kind === 'invoice_created' && !v.invoice_ref) return json({ error: 'invoice_created needs invoice_ref' }, 400)
  if (v.kind === 'payment_confirmed' && !v.evidence) return json({ error: 'payment_confirmed needs evidence, such as a bank or payment reference' }, 400)

  const enquiry = await readEnquiry(db, enquiryId)
  if (!enquiry) return json({ error: 'Enquiry not found' }, 404)

  const existing = async () => {
    const row = await db.prepare('SELECT * FROM enquiry_events WHERE idempotency_key=?').bind(v.idempotency_key).first<any>()
    if (!row) return null
    if (row.enquiry_id !== enquiryId || row.kind !== v.kind) return json({ error: 'idempotency_key was already used for a different event' }, 409)
    return json({ ...row, duplicate: true }, 200)
  }
  const dup = await existing()
  if (dup) return dup
  if (v.gmail_message_id) {
    const row = await db.prepare('SELECT * FROM enquiry_events WHERE enquiry_id=? AND kind=? AND gmail_message_id=?').bind(enquiryId, v.kind, v.gmail_message_id).first<any>()
    if (row) return json({ ...row, duplicate: true }, 200)
  }

  const { results: prior } = await db.prepare('SELECT kind FROM enquiry_events WHERE enquiry_id=?').bind(enquiryId).all<any>()
  const have = new Set(prior.map(r => r.kind))
  if (v.kind === 'booking_confirmed' && !have.has('payment_confirmed')) {
    if (!v.owner_override || !v.note) return json({ error: 'booking_confirmed needs a payment_confirmed event first, or owner_override: true with a note explaining the authorisation' }, 409)
  }
  if (v.owner_override && actor.type === 'ai') return json({ error: 'Only a person can use owner_override' }, 403)

  const id = crypto.randomUUID()
  const cols = Object.keys(v)
  const statements = [
    db.prepare('INSERT INTO enquiry_events (id,enquiry_id,actor_type,actor_name,' + cols.join(',') + ') VALUES (?,?,?,?,' + cols.map(() => '?').join(',') + ')')
      .bind(id, enquiryId, actor.type, actor.name, ...cols.map(k => v[k])),
  ]
  // Side effects on the enquiry itself stay small and monotonic. They never create or confirm a booking.
  const sets: string[] = [], binds: any[] = []
  if (v.kind === 'proposal_sent') {
    sets.push("status=CASE WHEN status IN (" + MOVABLE.join(',') + ") THEN 'Proposal sent' ELSE status END", 'last_contact_at=?')
    binds.push(v.occurred_at)
    if (p.proposal_url) { sets.push('proposal_url=?'); binds.push(p.proposal_url) }
  } else if (v.kind === 'customer_replied') {
    sets.push('last_contact_at=?'); binds.push(v.occurred_at || new Date().toISOString())
  } else if (v.kind === 'proposal_drafted' && p.proposal_url) {
    sets.push('proposal_url=COALESCE(proposal_url,?)'); binds.push(p.proposal_url)
  } else if (v.kind === 'booking_confirmed') {
    sets.push("status='Won'") // a label only, set by a person; no booking is created
  }
  if (sets.length) statements.push(db.prepare('UPDATE enquiries SET ' + [...sets, 'version=version+1', 'updated_at=CURRENT_TIMESTAMP'].join(',') + " WHERE id=? AND status NOT IN ('Lost')").bind(...binds, enquiryId))
  statements.push(db.prepare('INSERT INTO enquiry_audit (id,enquiry_id,actor_type,actor_name,action,summary,after_json) VALUES (?,?,?,?,?,?,?)')
    .bind(crypto.randomUUID(), enquiryId, actor.type, actor.name, 'enquiry.event.' + v.kind, 'Recorded ' + v.kind, JSON.stringify({ id, ...v })))
  try {
    await db.batch(statements) // event, enquiry side effect and audit commit together
  } catch (e) {
    const raced = await existing() // a concurrent writer may have saved the same event first
    if (raced) return raced
    if (v.gmail_message_id) {
      const row = await db.prepare('SELECT * FROM enquiry_events WHERE enquiry_id=? AND kind=? AND gmail_message_id=?').bind(enquiryId, v.kind, v.gmail_message_id).first<any>()
      if (row) return json({ ...row, duplicate: true }, 200)
    }
    throw e
  }
  const row = await db.prepare('SELECT * FROM enquiry_events WHERE id=?').bind(id).first<any>()
  const { results } = await db.prepare('SELECT kind FROM enquiry_events WHERE enquiry_id=?').bind(enquiryId).all<any>()
  return json({ ...row, duplicate: false, lifecycle: lifecycle(results) }, 201)
}
