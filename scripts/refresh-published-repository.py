#!/usr/bin/env python3
"""Renovar os metadados assinados do repositorio publicado."""
import datetime
import email.utils
import fcntl
import json
from pathlib import Path
import subprocess
import time

private=Path(__file__).resolve().parent
config=json.loads((private/'publisher.json').read_text())
repository=Path(config['repository']).resolve()
distribution=repository/'dists/trixie'
with (private/'refresh.lock').open('a') as lock:
    fcntl.flock(lock,fcntl.LOCK_EX)
    signed=distribution/'InRelease'
    if signed.is_file() and time.time()-signed.stat().st_mtime < 43200:
        raise SystemExit(0)
    now=datetime.datetime.now(datetime.timezone.utc)
    release=distribution/'Release'
    lines=release.read_text().splitlines()
    lines=[('Date: '+email.utils.format_datetime(now,usegmt=True)) if line.startswith('Date: ') else ('Valid-Until: '+email.utils.format_datetime(now+datetime.timedelta(days=14),usegmt=True)) if line.startswith('Valid-Until: ') else line for line in lines]
    temporary=distribution/'.Release.new'
    temporary.write_text('\n'.join(lines)+'\n')
    base=['/usr/bin/gpg','--homedir',config.get('gnupghome', str(private/'gnupg')),'--batch','--yes','--local-user',config['fingerprint']]
    subprocess.run(base+['--clearsign','--output',str(distribution/'.InRelease.new'),str(temporary)],check=True,capture_output=True)
    subprocess.run(base+['--armor','--detach-sign','--output',str(distribution/'.Release.gpg.new'),str(temporary)],check=True,capture_output=True)
    temporary.replace(release)
    (distribution/'.Release.gpg.new').replace(distribution/'Release.gpg')
    (distribution/'.InRelease.new').replace(signed)
    (private/'last-refresh.json').write_text(json.dumps({'refreshed_at':now.isoformat(),'status':'signed'})+'\n')
