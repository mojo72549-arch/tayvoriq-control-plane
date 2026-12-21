"""Receive a completed private platform pair. No upload or review authority here."""
import base64
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import re
from urllib.request import Request, urlopen
from urllib.error import HTTPError

from tayvoriq_platform_plan import BACKLOG, START, ROOT, ZONE, require, load, register
from tayvoriq_platform_produce import GREEN

STUDIO = 'mojo72549-arch/shorts-agent-studio'
WORKFLOW = '.github/workflows/tayvoriq-platform-pair.yml'


def private(path):
    req = Request('https://api.github.com/repos/'+STUDIO+'/'+path,
                  headers={'Authorization':'Bearer '+os.environ['STUDIO_TOKEN'],
                           'Accept':'application/vnd.github+json'})
    try:
        with urlopen(req, timeout=20) as r:
            return json.load(r)
    except HTTPError as exc:
        if exc.code == 404 and path.startswith('git/ref/heads/portfolio/'):
            return None
        raise


def candidate(local):
    if local.hour >= 23:
        return (local.date()+timedelta(days=1)).isoformat(),'morning'
    if local.hour < 9:
        return local.date().isoformat(),'morning'
    if 9 <= local.hour < 14:
        return local.date().isoformat(),'midday'
    if 14 <= local.hour < 19:
        return local.date().isoformat(),'evening'
    return None


def receive(day, slot, fetch=private):
    """Use only the original successful workflow on main and the exact private revision."""
    release = f'trends-{day}-{slot}'
    if day < START or any(b['slot']==slot and row.get('target_date')==day
                         for b in load(BACKLOG,{})['batches'] for row in b['items']):
        return False
    ref = fetch('git/ref/heads/portfolio/'+release)
    if not ref:
        return False
    sha=ref['object']['sha']
    require(ref['ref']=='refs/heads/portfolio/'+release and re.fullmatch('[a-f0-9]{40}',sha),'INVALID_REF')
    commit=fetch('git/commits/'+sha)
    match=re.fullmatch('Archive checked platform pair '+release+r'-([1-9]\d{0,15})',commit['message'].strip())
    require(match and len(commit['parents'])==1,'UNBOUND_PRIVATE_RESULT')
    rid=match.group(1)
    run=fetch('actions/runs/'+rid)
    if run.get('status')!='completed':
        return False
    require(str(run['id'])==rid and run['conclusion']=='success' and run['event']=='push'
            and run['path']==WORKFLOW and run['head_branch']=='main'
            and run['head_sha']==commit['parents'][0]['sha']
            and run['repository']['full_name']==STUDIO,'UNVERIFIED_WORKER')
    def data(name):
        item=fetch(f'contents/portfolio/telegram-cuts/{release}-{rid}/{name}.json?ref={sha}')
        require(item['encoding']=='base64' and item['type']=='file','INVALID_FILE')
        return json.loads(base64.b64decode(item['content']))
    plan, proof=data('plan'),data('binding')
    green=load(GREEN,{})
    require(plan['target_date']==day and plan['slot']==slot and proof['portfolio_release_id']==release+'-'+rid
            and all(str(i['review_id'])==rid for i in [proof, proof['tiktok_cut']])
            and green['full_preflight_passed'] is True and proof['studio_sha']==green['implementation_sha']
            and not (ROOT/(rid+'.json')).exists(), 'RESULT_IDENTITY_CHANGED')
    register(plan,{**proof,'studio_asset_sha':sha})
    return True


if __name__ == '__main__':
    window=candidate(datetime.now(ZONE))
    if window and os.getenv('TAYVORIQ_AUTO_PAUSED','').strip().lower() in ('','0','false'):
        receive(*window)
