"""Claude's Gmail drafting: builds a reply-ready draft with the proposal PDF attached. It has no send function.

  python scripts/gmail_draft.py --to client@example.com --subject "Your proposal" --body body.txt --pdf proposal.pdf [--thread THREAD_ID --in-reply-to MSGID]
Prints the draft id, which is then reported to the CRM as a proposal_drafted event.
Secrets (host only, Claude's own OAuth client): GMAIL_DRAFT_CLIENT_ID, GMAIL_DRAFT_CLIENT_SECRET, GMAIL_DRAFT_REFRESH_TOKEN.
Google has no drafts-only scope: gmail.compose also allows sending, so this module deliberately exposes only drafts.create,
and sending stays a manual action by Ryan in Gmail. Sent mail is checked afterwards against the CRM.
"""
import argparse, base64, json, mimetypes, sys, urllib.request
from email.message import EmailMessage
from email.utils import formataddr
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from gmail_poll import google_token  # noqa: E402

MAX_BYTES = 24 * 1024 * 1024  # Gmail's attachment limit is 25 MB including encoding overhead
UPLOAD = 'https://gmail.googleapis.com/upload/gmail/v1/users/me/drafts?uploadType=multipart'

def build_mime(sender, to, subject, body, pdf_path, in_reply_to=None):
    pdf = Path(pdf_path).read_bytes()
    if not pdf.startswith(b'%PDF'): raise ValueError('Attachment is not a PDF')
    if len(pdf) > MAX_BYTES: raise ValueError('PDF is larger than Gmail allows; use the light PDF build')
    m = EmailMessage(); m['From'] = formataddr(('Photobooths London', sender)); m['To'] = ', '.join(to); m['Subject'] = subject
    if in_reply_to: m['In-Reply-To'] = in_reply_to; m['References'] = in_reply_to
    m.set_content(body)
    m.add_attachment(pdf, maintype='application', subtype='pdf', filename=Path(pdf_path).name)
    return m.as_bytes()

def create_draft(raw_mime, thread_id=None, token_provider=None, transport=None):
    meta = {'message': {'threadId': thread_id} if thread_id else {}}
    boundary = 'draft-boundary-7f3a'
    body = (('--%s\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n%s\r\n--%s\r\nContent-Type: message/rfc822\r\n\r\n' % (boundary, json.dumps(meta), boundary)).encode()
            + raw_mime + ('\r\n--%s--' % boundary).encode())
    headers = {'authorization': 'Bearer ' + (token_provider or google_token())(), 'content-type': 'multipart/related; boundary=' + boundary}
    send = transport or (lambda url, h, b: json.loads(urllib.request.urlopen(urllib.request.Request(url, data=b, headers=h, method='POST'), timeout=60).read()))
    return send(UPLOAD, headers, body)

def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    for a in ('--to', '--subject', '--body', '--pdf'): p.add_argument(a, required=True)
    p.add_argument('--thread'); p.add_argument('--in-reply-to'); p.add_argument('--sender', default='info@photoboothslondon.co.uk')
    a = p.parse_args(argv)
    import os
    tok = google_token(os.environ.get('GMAIL_DRAFT_CLIENT_ID'), os.environ.get('GMAIL_DRAFT_CLIENT_SECRET'), os.environ.get('GMAIL_DRAFT_REFRESH_TOKEN'))
    raw = build_mime(a.sender, [x.strip() for x in a.to.split(',')], a.subject, Path(a.body).read_text(encoding='utf-8'), a.pdf, a.in_reply_to)
    d = create_draft(raw, a.thread, tok)
    print(json.dumps({'draft_id': d['id'], 'message_id': d['message']['id'], 'thread_id': d['message'].get('threadId'), 'sent': False}))

if __name__ == '__main__': main()
