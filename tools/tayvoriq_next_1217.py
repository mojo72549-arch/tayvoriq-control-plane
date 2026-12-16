"""One evening only. No platform credentials, no direct uploads and no synthetic approvals."""
import os
import re
import time
from datetime import datetime
import tayvoriq_daily_shorts as daily
from tayvoriq_next_1217_api import CONTROL, STUDIO, PRODUCER, DAY, api, read, signal, commit

TODAY = '2026-12-16'
TUFFI = '49672977026'
PUBLISHER = '865a24acbd8a9e520c4d0310fa5f93348131692d'
ORDERS = {
    'morning': ('wintersee', 'Warum ausgerechnet Eis die Fische vor Kälte schützt',
                '6d351c4260d7a5bc19cfa1b9e75d2c8d991fb77092e47927cad15785ca97a853',
                '3ae1f7f5af275e4f6c2fd3d1d77f391ce28893eaa0f904d21f30aebb937e8765'),
    'evening': ('feedtrend', 'TikTok will 2016 zurück. Würdest du heute noch so posten?',
                '21cf9889124105638556bec5e22d0009ab7358934da74fc9e24c773b080349d2',
                'c0684ccaef063873e5bd4565795c5cf9e3e7a9419d5f0c646f5880605a00280d')
}


def eligible(instant):
    local = instant.astimezone(daily.ZONE)
    return (((local.date().isoformat()==TODAY and local.hour>=19)
             or (local.date().isoformat()==DAY and local.hour<16))
            and os.getenv('TAYVORIQ_AUTO_PAUSED','').strip().lower() in ('','0','false'))


def verified(decision, pub, backlog, stock):
    if pub.get('state') != 'YOUTUBE_PUBLISHED':
        return False
    proof, upload = pub.get('youtube_verification',{}), pub.get('youtube',{})
    if not (str(pub.get('review_id'))==str(decision.get('review_id'))==TUFFI
            and decision.get('request_id')=='story-tuffi-wupper-20261216'
            and decision.get('target_date')==TODAY and decision.get('state')=='APPROVED'
            and decision.get('decision_id') and decision['decision_id']==pub.get('decision_id')
            and daily.ready(decision) and daily.bound_slot(decision,backlog,stock)=='evening'
            and proof.get('visibility')==upload.get('confirmed_privacy_status')=='public'
            and proof.get('embed_verified') is True and proof.get('video_id')==upload.get('video_id')
            and re.fullmatch('[a-zA-Z0-9_-]{11}',proof.get('video_id',''))):
        return False
    daily.validate_portfolio_authority(decision,TUFFI)
    return True


def request_id(slot):
    return 'story-'+ORDERS[slot][0]+'-20261217'


def producer_for(slot):
    return 'ac2dc90442b101db467966174f5264f8cdecb6e4' if slot == 'morning' else PRODUCER


def current(slot, backlog, stock, cc):
    matches = [i for b in backlog['batches'] if b.get('slot')==slot
               for i in b['items'] if i.get('target_date')==DAY]
    rows = [i for i in stock['items'] if i.get('request_id')==request_id(slot)]
    if not matches and not rows:
        return None
    assert len(matches)==len(rows)==1 and matches[0]['request_id']==request_id(slot), 'SLOT_OCCUPIED'
    d = cc(daily.DECISIONS / (str(rows[0]['run_id'])+'.json'))
    assert d['target_date']==DAY and d['production_implementation_sha']==producer_for(slot)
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
    assert d['studio_sha']==producer_for(slot) and d['request_id']==request_id(slot) and d['title']==title
    assert d['state']=='PENDING' and d['telegram_message_id'] is None
    assert not {'portfolio_delivery','daily_hold','decision_id','decided_via','daily_release'}.intersection(d)
    d.update(production_implementation_sha=producer_for(slot),studio_sha=PUBLISHER,target_date=DAY)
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
    stock['items'].append(dict(episode_id=episode,action_id=episode+'-20261217',request_id=d['request_id'],
        title=title,brief_sha256=brief,script_sha256=script,voice_head_sha=producer_for(slot),voice_run_id=rid,
        publication_authorized=False,target_date=DAY,run_id=rid,head_sha=producer_for(slot),state='STOCKED',
        detail='Beide Plattformfassungen sind geprüft und im Videovorrat.',review_run_id=rid,
        storage_run_id=rid,storage_transport='private_pinned_portfolio'))
    stock['checked_at'] = now
    item = dict(state='CUT_READY',cut_id=episode,topic=title,archive=seal['archive'],preview_run_id=rid,
                preview_sha256=digest,request_id=d['request_id'],placement='VIDEOVORRAT',target_date=DAY,
                control_center_release=dict(id=d['portfolio_release_id'],review_id=rid))
    backlog['batches'].append(dict(id='vorrat-'+episode+'-20261217',slot=slot,created=now,items=[item]))
    assert daily.bound_slot(d,backlog,stock)==slot
    return {path:d, daily.BACKLOG:backlog, daily.STOCK:stock}


def tick(instant):
    if not eligible(instant):
        return 'inactive'
    head = api(CONTROL,'git/ref/heads/main')['object']['sha']
    cc = lambda path: read(CONTROL,path,head)
    pub = cc(daily.PUBLICATIONS / (TUFFI+'.json'))
    if pub.get('state')!='YOUTUBE_PUBLISHED':
        return 'waiting for Tuffi'
    policy = cc(daily.POLICY)
    if not daily.enabled(policy):
        return 'inactive'
    backlog,stock = cc(daily.BACKLOG),cc(daily.STOCK)
    decision = cc(daily.DECISIONS / (TUFFI+'.json'))
    assert verified(decision,pub,backlog,stock), 'TUFFI_EVIDENCE_MISMATCH'
    evidence = dict(decision_id=pub['decision_id'], video_id=pub['youtube']['video_id'])
    for slot,(episode,title,brief,_) in ORDERS.items():
        d = current(slot,backlog,stock,cc)
        if d:
            if not daily.ready(d):
                return slot+' waiting for Telegram'
            evidence[slot] = d['review_id']
            continue
        state = read(STUDIO,'state/tayvoriq-documentary-preparation/'+episode+'.json')
        if slot=='morning' and state.get('run_id')==49888595615:
            assert state['state']=='STOPPED' and state['request_id']==request_id(slot)
            assert state['brief_sha256']=='4be77c14e98680f5c1ef670f8a40e5662bd775e57395c65a6aa5dc5096624a84'
            assert state['head_sha']=='a2a2b8d3509fc6e66cd5ca80895e10ffe962ce62'
            signal(slot,repair_of=state['run_id'],**evidence)
            return slot+' edit requested'
        if not state:
            # There is no first-time morning order in this revision.
            assert slot=='evening', 'EXPECTED_PREVIOUS_MORNING_CHECKPOINT'
            signal(slot,**evidence)
            return slot+' signalled'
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
    assert os.environ['GITHUB_REPOSITORY']==CONTROL and os.environ['GITHUB_REF']=='refs/heads/main'
    assert os.environ['GITHUB_EVENT_NAME'] in ('push','workflow_run','schedule','workflow_dispatch')
    previous = None
    deadline = time.monotonic()+270*60
    while time.monotonic()<deadline:
        status = tick(daily.local_now())
        if status != previous:
            print(status,flush=True)
            previous = status
        if status in ('inactive','both previews confirmed','waiting for Tuffi'):
            break
        time.sleep(45)
    else:
        raise TimeoutError('December 17 production still pending')
