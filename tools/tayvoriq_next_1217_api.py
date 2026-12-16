"""One-shot private studio signals and atomic, non-forcing publication of review metadata."""
import base64
from http.client import IncompleteRead, RemoteDisconnected
import json
import os
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

CONTROL = 'mojo72549-arch/tayvoriq-control-plane'
STUDIO = 'mojo72549-arch/shorts-agent-studio'
PRODUCER = 'ac2dc90442b101db467966174f5264f8cdecb6e4'
DAY = '2026-12-17'


def api(repo, path, body=None, method=None, missing=False):
    key = 'GH_TOKEN' if repo == CONTROL else 'PRIVATE_REPO_TOKEN'
    if repo == STUDIO and body is not None and os.getenv('STUDIO_WAKE_TOKEN'):
        key = 'STUDIO_WAKE_TOKEN'
    payload = None if body is None else json.dumps(body).encode()
    req = Request(f'https://api.github.com/repos/{repo}/{path}', data=payload, method=method,
                  headers={'Authorization':'Bearer '+os.environ[key],'Accept':'application/vnd.github+json',
                           'Content-Type':'application/json'})
    can_retry = req.get_method() == 'GET' and payload is None
    for attempt in range(3):
        try:
            with urlopen(req, timeout=30) as reply:
                return json.loads(reply.read() or 'null')
        except HTTPError as exc:
            if missing and exc.code == 404:
                return None
            if not can_retry or exc.code not in (429, 500, 502, 503, 504) or attempt == 2:
                raise
        except (URLError, TimeoutError, RemoteDisconnected, IncompleteRead, ConnectionResetError):
            if not can_retry or attempt == 2:
                raise
        time.sleep(3 * (attempt+1))


def read(repo, path, ref='main'):
    result = api(repo, f'contents/{path}?ref={ref}', missing=True)
    return json.loads(base64.b64decode(result['content'])) if result else {}


def signal(slot, **evidence):
    assert slot in ('check','morning','evening')
    marker = {'check':'check-speech','morning':'morning-speech','evening':'evening'}[slot]
    name = f'.automation/next-20261217/{marker}.json'
    row = dict(date=DAY,slot=slot,producer=PRODUCER,**evidence)
    old = read(STUDIO, name)
    if old:
        assert old == row, 'SIGNAL_CONFLICT'
        return False
    data = base64.b64encode((json.dumps(row,indent=2)+'\n').encode()).decode()
    api(STUDIO, 'contents/'+name, dict(branch='main',message='Verify December 17 studio order '+slot,
                                      content=data), 'PUT')
    assert read(STUDIO, name) == row
    return True


def commit(base, files, slot):
    tree = api(CONTROL, 'git/commits/'+base)['tree']['sha']
    additions = [dict(path=str(path),type='blob',mode='100644',
                      content=json.dumps(row,indent=2,ensure_ascii=False)+'\n') for path,row in files.items()]
    built = api(CONTROL, 'git/trees', dict(base_tree=tree,tree=additions))
    result = api(CONTROL, 'git/commits', dict(message='Queue verified December 17 '+slot+' preview',
                                             parents=[base],tree=built['sha']))
    api(CONTROL, 'git/refs/heads/main', dict(sha=result['sha'],force=False), 'PATCH')


if __name__ == '__main__':
    assert os.environ['GITHUB_REPOSITORY']==CONTROL and os.environ['GITHUB_REF']=='refs/heads/main'
    assert api(STUDIO,'git/commits/'+PRODUCER)['sha']==PRODUCER
    print('New preflight marker:',signal('check'))
