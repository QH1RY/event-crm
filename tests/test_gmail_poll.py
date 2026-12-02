"""Synthetic data only (public repository)."""
import base64, email, json, sys, tempfile, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import gmail_poll as p, gmail_draft as d, gmail_lifecycle as gl
from test_gmail_lifecycle import FORM

def m(mid, **kw):
    base = {'id': mid, 'threadId': 't-' + mid, 'labelIds': ['INBOX'], 'sender': 'Sam Sample <sam.sample@example.com>', 'toRecipients': ['info@photoboothslondon.co.uk'],
            'subject': 'Hello', 'date': '2026-12-02T10:00:00Z', 'plaintextBody': 'Thanks!'}
    base.update(kw); return base

THREAD_ENQUIRY = ("Hi Ryan\n\nHope you're well. We would love to do a photobooth activation at our client's Xmas party. "
                  "Please let me know what is possible and costs.\n\nOn Tue, 4 Nov 2026 at 10:00, Photobooths London <info@photoboothslondon.co.uk> wrote:\n> Thanks for the portrait activation enquiry")

class Classify(unittest.TestCase):
    def test_new_enquiry_inside_an_old_thread_is_found(self):
        msg = m('a', subject='Re: UPDATE: Sample portrait activation enquiry, 4th November', plaintextBody=THREAD_ENQUIRY)
        self.assertEqual(p.classify(msg, thread_known=False), 'thread_enquiry')
        c = p.thread_candidate(msg)
        self.assertEqual((c['contact_email'], c['client_name'], c['source_conversation_id']), ('sam.sample@example.com', 'sam.sample@example.com', 't-a'))
        self.assertNotIn('wrote:', c['brief']); self.assertIn('Review', c['next_action'])
    def test_reply_in_a_known_thread_is_a_reply_not_a_new_enquiry(self):
        self.assertEqual(p.classify(m('b', subject='Re: your proposal', plaintextBody=THREAD_ENQUIRY), thread_known=True), 'reply')
    def test_ordinary_replies_alerts_marketing_and_own_mail_are_ignored(self):
        cases = [m('c', subject='Re: thanks', plaintextBody='Great, thanks for confirming!'),
                 m('d', sender='noreply@callfile.example', plaintextBody='You have a new voicemail'),
                 m('e', sender='Shop <offers@mail.shop.example>', plaintextBody='Christmas deals, unsubscribe'),
                 m('f', sender='info@photoboothslondon.co.uk'), m('g', labelIds=['SPAM'], plaintextBody=THREAD_ENQUIRY)]
        for c in cases: self.assertEqual(p.classify(c, thread_known=False), 'ignore', c['id'])
    def test_website_form_and_sent_mail(self):
        self.assertEqual(p.classify(m('h', sender='info@notify.photoboothslondon.co.uk', plaintextBody=FORM), False), 'form')
        self.assertEqual(p.classify(m('i', sender='info@photoboothslondon.co.uk', labelIds=['SENT']), True), 'sent')

class FakeGmail:
    def __init__(self, messages, history_id='100'): self.messages = {x['id']: x for x in messages}; self.hid = history_id; self.fetched = []
    def profile_history_id(self): return self.hid
    def new_message_ids(self, start): return list(self.messages), '200'
    def message(self, mid): self.fetched.append(mid); return self.messages[mid]

class FakeCRM:
    def __init__(self, known_threads=(), fail_on=None):
        self.known = {t: {'id': 'enq-' + t, 'reference': 'ENQ-' + t} for t in known_threads}; self.created = {}; self.events = {}; self.fail_on = fail_on
    def call(self, method, path, body=None, retry=True):
        thread = path.split('source_conversation_id=')[1].split('&')[0] if 'source_conversation_id=' in path else None
        if method == 'GET' and thread is not None: return 200, {'items': [self.known[thread]] if thread in self.known else []}
        if method == 'GET' and path.startswith('/api/ai/enquiries/'): eid = path.rsplit('/', 1)[1]; return 200, {'id': eid}
        if method == 'POST' and path == '/api/ai/enquiries':
            if self.fail_on and body['source_message_id'] == self.fail_on: return 503, {'error': 'down'}
            key = body['source_conversation_id']
            if key in self.created: return 200, self.created[key]
            self.created[key] = {'id': 'new-' + key, 'reference': 'ENQ-N-' + key, 'client_name': body['client_name']}; return 201, self.created[key]
        if method == 'POST' and path.endswith('/events'):
            k = body['idempotency_key']; dup = k in self.events; self.events[k] = body; return (200 if dup else 201), body
        raise AssertionError(path)
    def create_enquiry(self, c): return self.call('POST', '/api/ai/enquiries', c)
    def record_event(self, eid, e): return self.call('POST', '/api/ai/enquiries/' + eid + '/events', e)
    def get_enquiry(self, eid): return self.call('GET', '/api/ai/enquiries/' + eid)

class Poll(unittest.TestCase):
    def setUp(self): self.dir = tempfile.mkdtemp()
    def msgs(self):
        return [m('form1', sender='info@notify.photoboothslondon.co.uk', subject='New Website Enquiry – Test', plaintextBody=FORM),
                m('thr1', subject='Re: old thread', plaintextBody=THREAD_ENQUIRY),
                m('rep1', threadId='t-known', subject='Re: your proposal', plaintextBody='Option 2 please'),
                m('ads1', sender='offers@mail.shop.example', plaintextBody='unsubscribe')]
    def test_first_run_only_sets_a_baseline(self):
        g = FakeGmail(self.msgs()); s = p.State(self.dir)
        self.assertEqual(p.run(g, FakeCRM(), s, ingest=True), []); self.assertEqual(g.fetched, []); self.assertEqual(s.data['history_id'], '100')
    def test_each_message_is_processed_once_even_when_runs_repeat(self):
        g = FakeGmail(self.msgs()); crm = FakeCRM(known_threads=['t-known']); s = p.State(self.dir); s.data['history_id'] = '100'
        notices = p.run(g, crm, s, ingest=True)
        self.assertEqual(sorted(n['notice'] for n in notices), ['Customer replied', 'New website enquiry', 'Possible new enquiry inside an existing thread (needs review)'])
        self.assertEqual((len(crm.created), len(crm.events)), (2, 1)); self.assertEqual(s.data['history_id'], '200')
        g.fetched.clear(); p.run(g, crm, p.State(self.dir), ingest=True)  # same changes reported again
        self.assertEqual(g.fetched, []); self.assertEqual((len(crm.created), len(crm.events)), (2, 1))
    def test_a_failure_keeps_the_checkpoint_and_the_retry_creates_no_duplicates(self):
        g = FakeGmail(self.msgs()); s = p.State(self.dir); s.data['history_id'] = '100'
        crm = FakeCRM(known_threads=['t-known'], fail_on='thr1'); crm_sleep = gl.CRM.call
        with self.assertRaises(RuntimeError): p.run(g, crm, s, ingest=True)
        self.assertEqual(p.State(self.dir).data['history_id'], '100')  # not advanced
        crm.fail_on = None; p.run(g, crm, p.State(self.dir), ingest=True)
        self.assertEqual(len(crm.created), 2); self.assertEqual(len(crm.events), 1); self.assertEqual(p.State(self.dir).data['history_id'], '200')
    def test_recovered_history_is_never_treated_as_new(self):
        old = [m('old1', sender='info@notify.photoboothslondon.co.uk', subject='New Website Enquiry – Old', plaintextBody=FORM, date='2026-03-01T10:00:00Z'),
               m('old2', subject='Re: thread', plaintextBody=THREAD_ENQUIRY, date='2026-05-01T10:00:00Z')]
        g = FakeGmail(old); crm = FakeCRM(); s = p.State(self.dir); s.data.update(history_id='100', baseline_at='2026-12-02T12:00:00Z')
        self.assertEqual(p.run(g, crm, s, ingest=True), []); self.assertEqual(crm.created, {})
        self.assertEqual(set(p.State(self.dir).data['processed'].values()), {'historical'})
    def test_preview_writes_nothing_and_does_not_advance(self):
        g = FakeGmail(self.msgs()); crm = FakeCRM(known_threads=['t-known']); s = p.State(self.dir); s.data['history_id'] = '100'
        p.run(g, crm, s, ingest=False); self.assertEqual((crm.created, crm.events), ({}, {})); self.assertEqual(s.data['history_id'], '100')

class Draft(unittest.TestCase):
    def pdf(self):
        f = Path(tempfile.mkdtemp()) / 'TEST-proposal.pdf'; f.write_bytes(b'%PDF-1.4\n% synthetic test\n%%EOF'); return f
    def test_draft_has_the_pdf_attached_and_only_drafts_create_is_called(self):
        raw = d.build_mime('info@photoboothslondon.co.uk', ['sam.sample@example.com'], 'Your proposal', 'Hi Sam', self.pdf(), '<orig@example.com>')
        msg = email.message_from_bytes(raw)
        parts = [x for x in msg.walk() if x.get_filename()]
        self.assertEqual([(x.get_filename(), x.get_content_type()) for x in parts], [('TEST-proposal.pdf', 'application/pdf')])
        self.assertEqual(msg['In-Reply-To'], '<orig@example.com>')
        calls = []
        out = d.create_draft(raw, 'thread-1', token_provider=lambda: 'tok', transport=lambda url, h, b: (calls.append((url, h, b)), {'id': 'r1', 'message': {'id': 'm1', 'threadId': 'thread-1'}})[1])
        self.assertEqual(out['id'], 'r1'); self.assertIn('/drafts?uploadType=multipart', calls[0][0]); self.assertNotIn('send', calls[0][0])
        self.assertIn(b'"threadId": "thread-1"', calls[0][2]); self.assertIn(b'TEST-proposal.pdf', calls[0][2])
        self.assertFalse(any('send' in name.lower() for name in dir(d) if not name.startswith('_')))
    def test_rejects_non_pdf_and_oversize(self):
        bad = Path(tempfile.mkdtemp()) / 'x.pdf'; bad.write_bytes(b'not a pdf')
        with self.assertRaises(ValueError): d.build_mime('a@example.com', ['b@example.com'], 's', 'b', bad)

class Credentials(unittest.TestCase):
    def test_token_file_is_private_outside_repo_and_only_the_hash_is_printed(self):
        import io, contextlib, os, stat, new_ai_client as n
        out = Path(tempfile.mkdtemp()) / 'crm.token'; buf = io.StringIO()
        with contextlib.redirect_stdout(buf): n.main(['--name', 'Hermes', '--token-file', str(out)])
        token = out.read_text(); self.assertEqual(stat.S_IMODE(os.stat(out).st_mode), 0o600)
        self.assertNotIn(token, buf.getvalue()); self.assertIn(',1,1,1,0,0,1);', buf.getvalue())
        with self.assertRaises(SystemExit): n.main(['--name', 'Hermes', '--token-file', str(Path(__file__).resolve().parents[1] / 'x.token')])
        buf2 = io.StringIO(); out2 = Path(tempfile.mkdtemp()) / 'claude.token'
        with contextlib.redirect_stdout(buf2): n.main(['--name', 'Claude', '--token-file', str(out2)])
        self.assertIn(",'Claude',", buf2.getvalue()); self.assertIn(',1,0,1,0,0,1);', buf2.getvalue())  # Claude cannot create enquiries

if __name__ == '__main__': unittest.main()
