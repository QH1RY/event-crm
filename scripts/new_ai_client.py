"""Create a CRM assistant credential safely. Run on the assistant's own host.

  python scripts/new_ai_client.py --name Hermes --token-file ~/.secrets/crm-hermes.token
Writes a random token to --token-file (mode 600, refused inside this repository) and prints the SQL to run once,
as the owner, in the D1 console. Only the SHA-256 hash reaches the database. Archive and delete stay disabled.
"""
import argparse, hashlib, os, secrets, uuid
from pathlib import Path

def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__); p.add_argument('--name', required=True, choices=['Hermes', 'Claude'])
    p.add_argument('--token-file', required=True); a = p.parse_args(argv)
    out = Path(a.token_file).expanduser().resolve(); repo = Path(__file__).resolve().parents[1]
    if out.is_relative_to(repo): raise SystemExit('Refusing to write a token inside the repository.')
    if out.exists(): raise SystemExit('Token file already exists; rotate deliberately by removing it first.')
    token = secrets.token_urlsafe(32); out.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'w') as f: f.write(token)
    h = hashlib.sha256(token.encode()).hexdigest()
    # Least privilege: Hermes creates enquiries and records replies/sent events; Claude only reads and records
    # proposal_drafted / invoice_created events. Neither can archive, delete, confirm payment or confirm a booking.
    create = 1 if a.name == 'Hermes' else 0
    print("INSERT INTO ai_clients (id,name,key_hash,can_read,can_create,can_update,can_archive,can_delete,is_active) "
          "VALUES ('%s','%s','%s',1,%d,1,0,0,1);" % (uuid.uuid4(), a.name, h, create))
    print('-- Token saved to %s (mode 600). Do not paste it into chat or commit it.' % out)

if __name__ == '__main__': main()
