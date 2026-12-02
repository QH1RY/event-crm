"""Hermes Gmail watcher for info@photoboothslondon.co.uk. Deterministic; no AI calls; never sends email.

Each run asks Gmail only for changes since the last checkpoint (history API), so there is no rescanning and
no repeated work. For each new inbox message it decides, without AI:
  - website form or new enquiry (including one arriving inside an existing thread) -> CRM enquiry (idempotent)
  - external reply in a thread the CRM already knows                              -> customer_replied event
  - our own SENT message to a known enquiry's contact, with the proposal attached -> proposal_sent event
  - anything else                                                                  -> ignored
Every message id is recorded once processed; the checkpoint only advances when the whole batch succeeded,
and every CRM write is idempotent, so a retry after a crash cannot create duplicates.

  python scripts/gmail_poll.py --state-dir ~/.hermes/gmail-state            # preview (no CRM writes)
  python scripts/gmail_poll.py --state-dir ~/.hermes/gmail-state --ingest   # write to the CRM
Secrets (host only): GMAIL_CLIENT_ID, GMAIL_CLIENT_SECRET, GMAIL_REFRESH_TOKEN (scope gmail.readonly),
CRM_BASE_URL, CRM_AI_TOKEN and optional CF_ACCESS_CLIENT_ID / CF_ACCESS_CLIENT_SECRET.
"""
import argparse, base64, datetime, json, logging, os, re, sys, urllib.parse, urllib.request, urllib.error
from email.utils import parsedate_to_datetime
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import gmail_lifecycle as gl  # noqa: E402

log = logging.getLogger('gmail_poll')
AUTOMATED = re.compile(r'(noreply|no-reply|donotreply|do-not-reply|mailer-daemon|newsletter|notifications?@|@.*\bmail\.|callfile|smart-numbers)', re.I)
FORM_SENDERS = {'info@notify.photoboothslondon.co.uk'}
INTENT = re.compile(r'(looking for|would love|interested in|we need|we require|require a|could you|can you|availability|available on|how much|quote|pricing|what is possible|let me know (?:what|if)|book(?:ing)? (?:a|you))', re.I)
SERVICE = re.compile(r'(photo ?booth|booth|draping|drape|backdrop|balloon|activation|shimmer|magazine|ai photo|glam|event|party|wedding|launch|hire)', re.I)
QUOTE_START = re.compile(r'^\s*(>|On .{5,200} wrote:\s*$|From:\s|-{2,}\s*Original Message|Sent from my )', re.I)

def latest_text(text):
    """The newest part of an email: everything before the first quoted block."""
    out = []
    for line in (text or '').splitlines():
        if QUOTE_START.match(line): break
        out.append(line)
    return '\n'.join(out).strip()

def classify(message, thread_known, mailbox=gl.MAILBOX):
    labels = set(message.get('labelIds') or [])
    sender = gl._addr(message.get('sender'))
    if 'SENT' in labels and sender == mailbox: return 'sent'
    if 'INBOX' not in labels or labels & gl.SKIP_LABELS: return 'ignore'
    if sender == mailbox: return 'ignore'
    if sender in FORM_SENDERS: return 'form'
    if AUTOMATED.search(sender): return 'ignore'
    if thread_known: return 'reply'
    text = latest_text(message.get('plaintextBody'))
    if re.search(r'unsubscribe', text, re.I): return 'ignore'
    if INTENT.search(text) and SERVICE.search(text + ' ' + (message.get('subject') or '')): return 'thread_enquiry'
    return 'ignore'

def thread_candidate(message, mailbox=gl.MAILBOX):
    """A new enquiry found inside an existing (often old) thread. Conservative: review is always required."""
    sender = gl._addr(message.get('sender'))
    name = next((x.get('displayName') for x in message.get('addressDisplayNames', []) if gl._addr(x.get('emailAddress')) == sender), None)
    subject = re.sub(r'^\s*((re|fw|fwd)\s*:\s*)+', '', message.get('subject') or '', flags=re.I).strip()
    return {'client_name': (name or sender)[:200], 'brand': 'Photobooths London', 'contact_email': sender,
            'event_name': (subject or 'Enquiry in an existing email thread')[:200], 'brief': latest_text(message.get('plaintextBody'))[:5000],
            'status': 'New enquiry', 'priority': 'normal', 'owner': 'Ryan',
            'next_action': 'Review: new enquiry found inside an existing email thread. No reply has been sent.',
            'last_contact_at': gl._iso(message.get('date')), 'source_url': message.get('viewUrl'),
            'source_mailbox': mailbox, 'source_conversation_id': message.get('threadId'), 'source_message_id': message.get('id')}

class GmailAPI:
    """Read-only Gmail client. Uses its own OAuth refresh token (gmail.readonly) held on the host."""
    BASE = 'https://gmail.googleapis.com/gmail/v1/users/me'
    def __init__(self, token_provider, transport=None):
        self.token = token_provider; self.transport = transport or self._http
    def _http(self, url, headers):
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=30) as r: return json.loads(r.read())
    def get(self, path, **params):
        url = self.BASE + path + ('?' + urllib.parse.urlencode(params, doseq=True) if params else '')
        return self.transport(url, {'authorization': 'Bearer ' + self.token()})
    def profile_history_id(self): return self.get('/profile')['historyId']
    def new_message_ids(self, start):
        ids, token, latest = [], None, start
        while True:
            page = self.get('/history', startHistoryId=start, historyTypes='messageAdded', **({'pageToken': token} if token else {}))
            latest = page.get('historyId', latest)
            for h in page.get('history', []):
                for m in h.get('messagesAdded', []): ids.append(m['message']['id'])
            token = page.get('nextPageToken')
            if not token: return list(dict.fromkeys(ids)), latest
    def message(self, mid):
        m = self.get('/messages/' + mid, format='full')
        headers = {h['name'].lower(): h['value'] for h in m.get('payload', {}).get('headers', [])}
        def walk(part, out):
            if part.get('mimeType') == 'text/plain' and part.get('body', {}).get('data') and 'text' not in out:
                out['text'] = base64.urlsafe_b64decode(part['body']['data'] + '==').decode('utf-8', 'replace')
            if part.get('filename'): out.setdefault('attachments', []).append({'filename': part['filename'], 'mimeType': part.get('mimeType')})
            for p in part.get('parts', []) or []: walk(p, out)
            return out
        body = walk(m.get('payload', {}), {})
        return {'id': m['id'], 'threadId': m['threadId'], 'labelIds': m.get('labelIds', []), 'subject': headers.get('subject', ''),
                'sender': headers.get('from', ''), 'toRecipients': [a.strip() for a in headers.get('to', '').split(',') if a.strip()],
                'date': gl._iso(parsedate_to_datetime(headers['date']).isoformat()) if headers.get('date') else None,
                'plaintextBody': body.get('text', ''), 'attachments': body.get('attachments', [])}

def google_token(client_id=None, client_secret=None, refresh_token=None, transport=None):
    cid, sec, ref = client_id or os.environ.get('GMAIL_CLIENT_ID'), client_secret or os.environ.get('GMAIL_CLIENT_SECRET'), refresh_token or os.environ.get('GMAIL_REFRESH_TOKEN')
    if not (cid and sec and ref): raise RuntimeError('GMAIL_CLIENT_ID, GMAIL_CLIENT_SECRET and GMAIL_REFRESH_TOKEN must be set as host secrets.')
    cache = {}
    def get():
        if 'token' not in cache:
            body = urllib.parse.urlencode({'client_id': cid, 'client_secret': sec, 'refresh_token': ref, 'grant_type': 'refresh_token'}).encode()
            send = transport or (lambda b: json.loads(urllib.request.urlopen(urllib.request.Request('https://oauth2.googleapis.com/token', data=b), timeout=30).read()))
            cache['token'] = send(body)['access_token']
        return cache['token']
    return get

class State:
    """Checkpoint and processed-message ledger. Written atomically after every message."""
    def __init__(self, directory):
        self.path = Path(directory) / 'gmail-poll.json'; self.path.parent.mkdir(parents=True, exist_ok=True)
        self.data = json.loads(self.path.read_text()) if self.path.exists() else {'history_id': None, 'processed': {}}
    def save(self):
        tmp = self.path.with_suffix('.tmp'); tmp.write_text(json.dumps(self.data, indent=1)); tmp.replace(self.path)

def run(gmail, crm, state, ingest=False, mailbox=gl.MAILBOX):
    """Returns a list of notices for Hermes (new enquiries and replies). Raises on any failure without advancing the checkpoint."""
    if not state.data['history_id']:
        state.data['history_id'] = gmail.profile_history_id(); state.data['baseline_at'] = gl._iso(datetime.datetime.now(datetime.timezone.utc).isoformat()); state.save()
        log.info('Baseline set; existing mail is not imported.'); return []
    ids, latest = gmail.new_message_ids(state.data['history_id'])
    notices = []
    for mid in ids:
        if mid in state.data['processed']: continue  # already handled in an earlier (possibly interrupted) run
        m = gmail.message(mid)
        # Recovered or migrated history appears as "new" to Gmail's change feed. Mail dated before the
        # watcher's baseline is never treated as a new enquiry, reply or sent proposal.
        if state.data.get('baseline_at') and (m.get('date') or '') < state.data['baseline_at']:
            state.data['processed'][mid] = 'historical'; state.save(); continue
        known = None
        if crm and m.get('threadId'):
            st, found = crm.call('GET', '/api/ai/enquiries?' + urllib.parse.urlencode({'source_mailbox': mailbox, 'source_conversation_id': m['threadId'], 'limit': 1}))
            if st != 200: raise RuntimeError('CRM lookup failed: %s' % st)
            known = (found.get('items') or [None])[0]
        kind = classify(m, bool(known), mailbox)
        result = {'kind': kind}
        if kind == 'form':
            c = (gl.candidates_from_gmail([m], mailbox) or [None])[0]
            if c: result.update(notice='New website enquiry', candidate=c)
            else: result['kind'] = 'ignore'
        elif kind == 'thread_enquiry':
            result.update(notice='Possible new enquiry inside an existing thread (needs review)', candidate=thread_candidate(m, mailbox))
        elif kind == 'reply':
            result.update(notice='Customer replied', enquiry=known['reference'],
                          event={'kind': 'customer_replied', 'gmail_message_id': m['id'], 'occurred_at': m.get('date'), 'idempotency_key': gl.idempotency_key('customer_replied', known['id'], m['id'])})
        elif kind == 'sent':
            result['kind'] = 'ignore'  # sent mail is matched to enquiries by gmail_lifecycle.verified_sent_event on request
        if ingest and crm:
            if 'candidate' in result:
                result['receipt'] = gl.ingest(crm, [result['candidate']])[0]
            if 'event' in result:
                st, saved = crm.record_event(known['id'], result['event'])
                if st not in (200, 201): raise RuntimeError('CRM refused event for %s: %s' % (mid, st))
        if result.get('notice'): notices.append({'message_id': mid, **{k: v for k, v in result.items() if k in ('notice', 'enquiry', 'receipt')}})
        state.data['processed'][mid] = result['kind'] if ingest else 'previewed:' + result['kind']
        state.save()
    if ingest:
        state.data['history_id'] = latest
        # keep the ledger small: Gmail ids are unique, a rolling window is enough once the checkpoint has moved on
        if len(state.data['processed']) > 5000: state.data['processed'] = dict(list(state.data['processed'].items())[-2000:])
        state.save()
    return notices

def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__); p.add_argument('--state-dir', required=True); p.add_argument('--ingest', action='store_true')
    a = p.parse_args(argv); logging.basicConfig(level=logging.INFO, stream=sys.stderr, format='%(levelname)s %(message)s')
    if Path(a.state_dir).resolve().is_relative_to(Path(__file__).resolve().parents[1]): raise SystemExit('Keep the state directory outside the repository.')
    gmail = GmailAPI(google_token()); crm = gl.CRM() if a.ingest else None
    print(json.dumps(run(gmail, crm, State(a.state_dir), ingest=a.ingest), indent=2, ensure_ascii=False))

if __name__ == '__main__':
    try: main()
    except (RuntimeError, urllib.error.URLError) as exc: raise SystemExit('Gmail watcher stopped; checkpoint not advanced: ' + str(exc))
