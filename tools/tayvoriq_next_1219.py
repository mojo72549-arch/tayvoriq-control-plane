"""Dated stock preparation for two December 19 reviews. No upload or approval endpoints."""
import os, base64, json, time
from pathlib import Path
import tayvoriq_daily_shorts as daily
from tayvoriq_next_1217_api import CONTROL, STUDIO, api, read

DAY = '2026-12-19'
BRANCH = 'production/vorrat-20261219'
PRODUCER = 'ed588c71546ad26266520edee17c4fa0020836ac'
CHECK = 'cc3fea94e1af0667043ad2b5262e7f1d14edf956'
PUBLISHER = '865a24acbd8a9e520c4d0310fa5f93348131692d'
ORDERS = {
    'morning': ('nudelbaum', 'Warum Fernsehzuschauer einen Spaghettibaum kaufen wollten',
        '576ad9f85ca7be340ca10657696afd48b7d870c85a3de29c20b5488b391b7e9d',
        '7690c573070c5458da1e7e31d4ff503a6e2b18643d17d695c1a8585e7ed8e307'),
    'evening': ('musikzwilling', 'Wie Spotify deinen Musikzwilling findet',
        '94bd4e636c88c3ad2a5bd7eebf2915587d5529feff3602e1947939a55f5ee09b',
        '958a9fe64598d661b6c9919fc40fc7df1d4fc3dc9b96960c2eba788b430433e9')
}


def eligible(instant):
    when=instant.astimezone(daily.ZONE).isoformat()[:16]
    return ('2026-12-18T23:00'<=when<'2026-12-19T05:30' and
            os.getenv('TAYVORIQ_AUTO_PAUSED','').strip().lower() in ('','0','false'))


def request_id(slot):
    return 'story-'+ORDERS[slot][0]+'-20261219'


def signal(slot):
    assert slot in ORDERS
    name = f'.automation/next-20261219/{slot}.json'
    row = dict(date=DAY,slot=slot,producer=PRODUCER)
    old = read(STUDIO,name,BRANCH)
    if old:
        assert old == row, 'SIGNAL_CONFLICT'
        return False
    data = base64.b64encode((json.dumps(row,indent=2)+'\n').encode()).decode()
    api(STUDIO, 'contents/'+name, dict(branch=BRANCH,message='Prepare December 19 private '+slot+' preview',content=data),'PUT')
    assert read(STUDIO,name,BRANCH) == row
    return True


def commit(base, files, slot):
    tree = api(CONTROL, 'git/commits/'+base)['tree']['sha']
    additions = [dict(path=str(path),type='blob',mode='100644',
                      content=json.dumps(row,indent=2,ensure_ascii=False)+'\n') for path,row in files.items()]
    built = api(CONTROL, 'git/trees', dict(base_tree=tree,tree=additions))
    result = api(CONTROL, 'git/commits', dict(message='Queue verified December 19 '+slot+' preview',
                                             parents=[base],tree=built['sha']))
    api(CONTROL, 'git/refs/heads/main', dict(sha=result['sha'],force=False), 'PATCH')


def current(slot, backlog, stock, cc):
    matches = [i for b in backlog['batches'] if b.get('slot')==slot
               for i in b['items'] if i.get('target_date')==DAY]
    rows = [i for i in stock['items'] if i.get('request_id')==request_id(slot)]
    if not matches and not rows:
        assert not any(i.get('episode_id')==ORDERS[slot][0] or i.get('title')==ORDERS[slot][1] for i in stock['items'])
        assert not any(i.get('cut_id')==ORDERS[slot][0] for b in backlog['batches'] for i in b['items'])
        return None
    assert len(matches)==len(rows)==1 and matches[0]['request_id']==request_id(slot), 'SLOT_OCCUPIED'
    d = cc(daily.DECISIONS / (str(rows[0]['run_id'])+'.json'))
    assert d['target_date']==DAY and d['production_implementation_sha']==PRODUCER
    assert d['request_id']==request_id(slot) and daily.bound_slot(d,backlog,stock)==slot
    assert d['state'] in ('PENDING','APPROVED') and not d.get('daily_hold'), 'REVIEW_STOPPED'
    return d


def import_verified(slot, state, seal, backlog, stock, cc, instant):
    episode,title,brief,script = ORDERS[slot]
    rid = state['run_id']
    assert type(rid) is int and rid>0 and state['state']=='MASTER_VERIFIED'
    assert state['title']==title and state['brief_sha256']==brief and state['request_id']==request_id(slot)
    assert seal['schema']=='tayvoriq-verified-stock-v1' and seal['state']=='MASTER_VERIFIED'
    assert seal['cut_id']==episode and seal['target_date']==DAY and seal['publication_authorized'] is False
    d = seal['decision'].copy()
    assert d['review_id']==seal['review_id']==rid and d['portfolio_release_id']==f'{episode}-{rid}'
    assert d['studio_sha']==PRODUCER and d['request_id']==request_id(slot) and d['title']==title
    assert d['state']=='PENDING' and d['telegram_message_id'] is None
    assert not {'portfolio_delivery','daily_hold','decision_id','decided_via','daily_release'}.intersection(d)
    d.update(production_implementation_sha=PRODUCER,studio_sha=PUBLISHER,target_date=DAY)
    daily.validate_portfolio_binding(d,str(rid))
    digest = seal['preview_sha256']
    assert d['files_sha256']['short_youtube.mp4']==d['files_sha256']['short_tiktok.mp4']==digest
    path = daily.DECISIONS / f'{rid}.json'
    assert not cc(path) and not cc(daily.PUBLICATIONS/path.name)
    assert not any(i.get('request_id')==d['request_id'] or i.get('preview_sha256')==digest
                   for b in backlog['batches'] for i in b['items']), 'DUPLICATE_STOCK'
    manifest = read(STUDIO,'portfolio/telegram-cuts/'+d['portfolio_release_id']+'/manifest.json',d['studio_asset_sha'])
    assert manifest['id']==d['portfolio_release_id'] and manifest['sha256']==digest
    assert manifest['size_bytes']==d['size_bytes'] and manifest['parts']>0
    now = instant.isoformat()
    stock['items'].append(dict(episode_id=episode,action_id=episode+'-20261219',request_id=d['request_id'],
        title=title,brief_sha256=brief,script_sha256=script,voice_head_sha=PRODUCER,voice_run_id=rid,
        publication_authorized=False,target_date=DAY,run_id=rid,head_sha=PRODUCER,state='STOCKED',
        detail='Beide Plattformfassungen sind geprüft und im Videovorrat.',review_run_id=rid,
        storage_run_id=rid,storage_transport='private_pinned_portfolio'))
    stock['checked_at'] = now
    item = dict(state='CUT_READY',cut_id=episode,topic=title,archive=seal['archive'],preview_run_id=rid,
                preview_sha256=digest,request_id=d['request_id'],placement='VIDEOVORRAT',target_date=DAY,
                control_center_release=dict(id=d['portfolio_release_id'],review_id=rid))
    backlog['batches'].append(dict(id='vorrat-'+episode+'-20261219',slot=slot,created=now,items=[item]))
    assert daily.bound_slot(d,backlog,stock)==slot
    return {path:d, daily.BACKLOG:backlog, daily.STOCK:stock}


def tick(instant):
    if not eligible(instant):
        return 'inactive'
    head = api(CONTROL,'git/ref/heads/main')['object']['sha']
    cc = lambda path: read(CONTROL,path,head)
    policy=cc(daily.POLICY)
    if not daily.enabled(policy) or policy.get('tiktok_business_enabled') is not False:
        return 'inactive'
    backlog,stock = cc(daily.BACKLOG),cc(daily.STOCK)
    for slot,(episode,title,brief,_) in ORDERS.items():
        d = current(slot,backlog,stock,cc)
        if d:
            if not daily.ready(d):
                return slot+' waiting for Telegram'
            continue
        assert not cc(daily.slot_path(DAY,slot)), 'SLOT_RESERVED'
        state = read(STUDIO,'state/tayvoriq-documentary-preparation/'+episode+'.json')
        if not state:
            return slot+(' signalled' if signal(slot) else ' waiting for studio')
        assert state['request_id']==request_id(slot) and state['brief_sha256']==brief and state['title']==title
        assert state['state']!='STOPPED', slot+' targeted repair required'
        if state['state']=='MASTER_VERIFIED':
            seal = read(STUDIO,f"state/tayvoriq-documentary-stock/{episode}-{state['run_id']}.json")
            if seal:
                files = import_verified(slot,state,seal,backlog,stock,cc,instant)
                commit(head,files,slot)
                api(CONTROL,'dispatches',dict(event_type='tayvoriq_daily_shorts_tick'))
                return slot+' verified and queued'
        return slot+' '+state['state']
    return 'both previews confirmed'


if __name__ == '__main__':
    assert os.environ['GITHUB_REPOSITORY']==CONTROL and os.environ['GITHUB_REF']=='refs/heads/'+BRANCH
    assert os.environ['GITHUB_EVENT_NAME']=='push' and os.environ['GITHUB_RUN_ATTEMPT']=='1'
    assert json.loads(Path('.automation/prepare-20261219.json').read_text())==dict(date=DAY,producer=PRODUCER)
    assert eligible(daily.local_now())
    assert api(STUDIO,'git/ref/heads/'+BRANCH)['object']['sha']==CHECK
    previous=None
    deadline=time.monotonic()+240*60
    while time.monotonic()<deadline:
        status = tick(daily.local_now())
        if status != previous:
            print(status,flush=True)
            previous=status
        if status=='both previews confirmed':
            break
        assert status!='inactive','PREPARATION_PAUSED_OR_EXPIRED'
        time.sleep(60)
    else:
        raise TimeoutError('December 19 studio preparation needs attention')
