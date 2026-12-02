"""Gmail adapter and lifecycle reporter for the Event CRM. Deterministic: no AI, no email sending.

Reuses the conservative parser in enquiry_intake.py. Gmail messages are supplied as JSON in the shape the
Gmail API/connector returns (id, threadId, subject, sender, toRecipients, date, labelIds, plaintextBody, viewUrl).
Fetching mail needs a Gmail credential held by the host (never in this repository); this module only transforms and reports.

  python scripts/gmail_lifecycle.py intake --input messages.json            # preview only
  python scripts/gmail_lifecycle.py intake --input messages.json --ingest   # POST to /api/ai/enquiries (idempotent)
  python scripts/gmail_lifecycle.py sent --enquiry ID --message sent.json   # report a verified sent proposal
Environment: CRM_BASE_URL, CRM_AI_TOKEN, optional CF_ACCESS_CLIENT_ID / CF_ACCESS_CLIENT_SECRET (host secrets).
"""
import argparse, datetime as dt, hashlib, json, logging, os, re, sys, time, urllib.error, urllib.request
from email.utils import parseaddr
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from enquiry_intake import extract_candidate  # noqa: E402

log = logging.getLogger('gmail_lifecycle')
MAILBOX = 'info@photoboothslondon.co.uk'
SKIP_LABELS = {'SENT', 'DRAFT', 'SPAM', 'TRASH'}

def _addr(value):
    return parseaddr(value or '')[1].lower()

def _iso(value):
    try:
        d = dt.datetime.fromisoformat(str(value).replace('Z', '+00:00'))
        return d.astimezone(dt.timezone.utc).isoformat().replace('+00:00', 'Z')
    except (ValueError, TypeError):
        return None

def clean_form_text(text):
    """Website enquiry emails carry a title line and a footer (source page, unsubscribe). Keep only the form."""
    text = re.sub(r'^\s*NEW WEBSITE ENQUIRY\s*', '', text or '', flags=re.I)
    parts = re.split(r'\n-{10,}\s*\n', text)
    return (parts[0] + '\n' + parts[1]).strip() if len(parts) > 1 else text.strip()

def gmail_to_graph(message):
    """Map a Gmail message to the shape enquiry_intake.extract_candidate expects."""
    sender = message.get('sender') or ''
    name = next((x.get('displayName') for x in message.get('addressDisplayNames', []) if _addr(x.get('emailAddress')) == _addr(sender)), None)
    return {
        'id': message.get('id'), 'conversationId': message.get('threadId'), 'subject': message.get('subject') or '',
        'body': {'contentType': 'text', 'content': clean_form_text(message.get('plaintextBody'))},
        'from': {'emailAddress': {'address': _addr(sender), 'name': name or ''}},
        'toRecipients': [{'emailAddress': {'address': _addr(x)}} for x in message.get('toRecipients', [])],
        'receivedDateTime': _iso(message.get('date')), 'webLink': message.get('viewUrl'),
    }

def candidates_from_gmail(messages, mailbox=MAILBOX):
    """Inbox messages only: sent mail, drafts, spam and trash are never treated as enquiries."""
    out = []
    for m in messages:
        labels = set(m.get('labelIds') or [])
        if 'INBOX' not in labels or labels & SKIP_LABELS: continue
        c = extract_candidate(gmail_to_graph(m), mailbox)
        if c: out.append(c)
    return out

def idempotency_key(kind, enquiry_id, *parts):
    return hashlib.sha256('|'.join([kind, enquiry_id, *[str(p) for p in parts if p]]).encode()).hexdigest()[:40]

def verified_sent_event(enquiry, message, mailbox=MAILBOX):
    """Build a proposal_sent event only if Gmail shows a matching outgoing message. Raises ValueError otherwise.
    Matching rules: SENT label, sent from the business mailbox, addressed to the enquiry's contact, and (when the
    enquiry came from a mailbox thread) sent after the enquiry was received."""
    labels = set(message.get('labelIds') or [])
    if 'SENT' not in labels or 'DRAFT' in labels: raise ValueError('Gmail does not show this as a sent message (no SENT label).')
    if _addr(message.get('sender')) != mailbox.lower(): raise ValueError('The message was not sent from ' + mailbox + '.')
    contact = (enquiry.get('contact_email') or '').lower()
    recipients = [_addr(x) for x in (message.get('toRecipients') or [])]
    if not contact or contact not in recipients: raise ValueError('The sent message is not addressed to this enquiry\'s contact.')
    sent_at = _iso(message.get('date'))
    if not sent_at: raise ValueError('The sent message has no valid date.')
    created = _iso(str(enquiry.get('created_at') or '').replace(' ', 'T') + ('' if str(enquiry.get('created_at') or '').endswith('Z') else 'Z'))
    if created and sent_at < created:
        raise ValueError('The sent message pre-dates the enquiry.')
    if not (message.get('attachments') or message.get('attachmentIds')): raise ValueError('The sent message has no proposal attachment.')
    return {'kind': 'proposal_sent', 'gmail_message_id': message['id'], 'gmail_thread_id': message['threadId'], 'verified_sent': True,
            'occurred_at': sent_at, 'idempotency_key': idempotency_key('proposal_sent', enquiry['id'], message['id'])}

class CRM:
    """Minimal client for the controlled assistant API. POSTs are idempotent, so 5xx and network errors are retried;
    4xx responses never are. The token and Access service token come from the environment, never from code."""
    def __init__(self, base=None, token=None, cf_id=None, cf_secret=None, transport=None, sleep=time.sleep):
        self.base = (base or os.environ.get('CRM_BASE_URL', '')).rstrip('/')
        self.token = token or os.environ.get('CRM_AI_TOKEN', '')
        self.cf = {k: v for k, v in (('CF-Access-Client-Id', cf_id or os.environ.get('CF_ACCESS_CLIENT_ID')), ('CF-Access-Client-Secret', cf_secret or os.environ.get('CF_ACCESS_CLIENT_SECRET'))) if v}
        self.transport = transport or self._http; self.sleep = sleep
        local = self.base.startswith(('http://127.0.0.1:', 'http://localhost:'))  # staging only
        if not transport and (not (self.base.startswith('https://') or local) or not self.token): raise RuntimeError('CRM_BASE_URL (https) and CRM_AI_TOKEN must be set as host secrets.')
    def _http(self, method, url, headers, body):
        req = urllib.request.Request(url, data=body, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=30) as r: return r.status, json.loads(r.read() or b'null')
        except urllib.error.HTTPError as e:
            try: return e.code, json.loads(e.read() or b'null')
            except ValueError: return e.code, None
    def call(self, method, path, body=None, retry=True):
        headers = {'authorization': 'Bearer ' + self.token, 'content-type': 'application/json', **self.cf}
        data = json.dumps(body).encode() if body is not None else None
        for attempt in range(3 if retry else 1):
            try: status, payload = self.transport(method, self.base + path, headers, data)
            except OSError as e: status, payload = 599, {'error': str(e)}
            if status < 500: return status, payload
            log.warning('CRM %s %s -> %s, attempt %d', method, path, status, attempt + 1); self.sleep(2 ** attempt)
        return status, payload
    def create_enquiry(self, candidate): return self.call('POST', '/api/ai/enquiries', candidate)
    def record_event(self, enquiry_id, event): return self.call('POST', '/api/ai/enquiries/' + enquiry_id + '/events', event)
    def get_enquiry(self, enquiry_id): return self.call('GET', '/api/ai/enquiries/' + enquiry_id, retry=True)

def ingest(crm, candidates):
    """POST each candidate once (the CRM de-duplicates by mailbox + thread) and read each saved record back."""
    receipts = []
    for c in candidates:
        status, saved = crm.create_enquiry(c)
        if status not in (200, 201): raise RuntimeError('CRM refused enquiry from message %s: %s %s' % (c['source_message_id'], status, (saved or {}).get('error')))
        status2, back = crm.get_enquiry(saved['id'])
        if status2 != 200 or (back or {}).get('id') != saved['id']: raise RuntimeError('Read-back failed for ' + saved['id'])
        receipts.append({'id': saved['id'], 'reference': saved['reference'], 'created': status == 201, 'client_name': saved['client_name']})
        log.info('enquiry %s %s', saved['reference'], 'created' if status == 201 else 'already existed')
    return receipts

def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__); sub = p.add_subparsers(dest='cmd', required=True)
    a = sub.add_parser('intake'); a.add_argument('--input', required=True); a.add_argument('--ingest', action='store_true')
    b = sub.add_parser('sent'); b.add_argument('--enquiry', required=True); b.add_argument('--message', required=True)
    args = p.parse_args(argv); logging.basicConfig(level=logging.INFO, stream=sys.stderr, format='%(levelname)s %(message)s')
    if args.cmd == 'intake':
        cands = candidates_from_gmail(json.loads(Path(args.input).read_text(encoding='utf-8')))
        if not args.ingest: print(json.dumps({'mode': 'read_only_preview', 'potential_new_enquiries': len(cands), 'candidates': cands}, indent=2, ensure_ascii=False)); return
        print(json.dumps(ingest(CRM(), cands), indent=2))
    else:
        crm = CRM(); status, enquiry = crm.get_enquiry(args.enquiry)
        if status != 200: raise SystemExit('Enquiry not found')
        event = verified_sent_event(enquiry, json.loads(Path(args.message).read_text(encoding='utf-8')))
        print(json.dumps(crm.record_event(args.enquiry, event)[1], indent=2))

if __name__ == '__main__':
    try: main()
    except (ValueError, RuntimeError) as exc: raise SystemExit('Stopped: ' + str(exc))
