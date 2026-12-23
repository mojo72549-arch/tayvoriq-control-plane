"""Private, render-only adapter. No platform credentials and no upload commands."""
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

from tayvoriq_platform_plan import (PRIVATE, PLATFORMS, VERSION, HOURS, digest, stamp, load, write,
                                    require, prepare, BACKLOG)
from tayvoriq_platform_bundle import pack
from tayvoriq_platform_metadata import platform_metadata
import tayvoriq_subscribe_cue as subscribe_cue

GREEN = Path('.github/state/tayvoriq-production-green.json')


def accept(queue, now):
    """No new render for an occupied slot, an obsolete assignment or a pending predecessor."""
    day, slot = queue['target_date'], queue['slot']
    require(queue['policy'] == VERSION and queue['publication_authorized'] is False
            and slot in HOURS and re.fullmatch(r'20\d\d-\d\d-\d\d', day)
            and queue['research']['slot'] == slot and set(queue['topics']) == set(PLATFORMS),
            'INVALID_QUEUE')
    require(timedelta(0) <= now-stamp(queue['requested_at']) <= timedelta(hours=2), 'STALE_QUEUE')
    require(not any(b['slot']==slot and i.get('target_date')==day
                    for b in load(BACKLOG,{})['batches'] for i in b['items']), 'EXISTING_SLOT')
    from tayvoriq_daily_shorts import prior_releases_verified, POLICY, enabled
    require(enabled(load(POLICY,{})) and os.getenv('TAYVORIQ_AUTO_PAUSED','').strip().lower() in
            ('','0','false'), 'AUTOMATION_INACTIVE')
    current = load(Path('.github/state/tayvoriq-active-production-request.json'),{})
    require(not current or current.get('state') in ('COMPLETED','IDLE','ARCHIVED'), 'OTHER_PRODUCTION_ACTIVE')
    require(prior_releases_verified(day, slot), 'PRIOR_RELEASE_UNVERIFIED')


def replay(folder):
    q = load(folder/'queue.json',{})
    accept(q,datetime.now(timezone.utc))
    require(not PRIVATE.exists(),'FRESH_WORKSPACE_REQUIRED')
    slot = q['slot']
    write(Path(f'state/tayvoriq-verified-research-{slot}.json'),q['research'])
    for k in ('signals','bridges'):
        write(PRIVATE/(k+'.json'),q[k])
    write(PRIVATE/'observations.json',load(folder/'observations.json',[]))
    result = prepare(q['target_date'],slot)
    require(q['topics']=={p:result[p]['title'] for p in PLATFORMS},'RESEARCH_CHANGED')
    return result


def finalize(path, platform, request, brief, rid):
    """Bind the native GP-35 result and compose metadata before the final two-target audit."""
    job = load(path/'job.json',{})
    contract = job['text_package']['retention_contract_v5']
    require(job.get('render_status')=='DONE' and job['quality_report']['passed'] is True
            and contract['request_id']==request['request_id'] and contract['topic']==brief['title']
            and contract['source_context_sha256']==brief['source_context_sha256']
            and load(path/'preapproval_ai_audit.json',{}).get('passed') is True, 'UNCONFIRMED_RENDER')
    for k,v in dict(topic=brief['title'],source_context_sha256=brief['source_context_sha256'],
                    github_run_id=rid).items():
        require(str(job.setdefault(k,v))==str(v),'WRONG_RENDER_IDENTITY')
    meta = platform_metadata(job,request)
    selected = meta[platform]
    experiment = (brief.get('source_context') or {}).get('platform_production',{})
    series = experiment.get('space_series') if platform == 'youtube' else None
    if series:
        line = 'TAYVORIQ · ' + series
        if line not in selected['description']:
            selected['description'] = selected['description'].rstrip() + '\n\n' + line
    if brief.get('bridge'):
        field = 'description' if platform=='youtube' else 'caption'
        selected[field] = selected[field].rstrip()+'\n\n'+brief['bridge']['line']
    require(len(meta['youtube']['description'].encode())<=5000 and
            len(meta['tiktok']['caption'].encode('utf-16-le'))<=1800, 'METADATA_TOO_LONG')
    variant = 'youtube_shorts' if platform=='youtube' else 'tiktok'
    text = job['variants'][variant]['text_package']
    scenes = text['scenes']
    require(len(scenes)>1 and all(s.get('visual_query') and s.get('spoken_chunk') for s in scenes),
            'VISUAL_PROOF_REQUIRED')
    opener = scenes[0]['spoken_chunk'].strip()
    require(text['script'].strip().startswith(opener),'HOOK_NOT_FIRST')
    tracking = {}
    if series:
        tracking = dict(space_series=series,subscriber_variant=subscribe_cue.verified_variant(path,brief,text))
    write(path/'job.json',job)
    (path/'tiktok_caption.txt').write_text(meta['tiktok']['caption']+'\n')
    # The reviewed opening frame is the in-video cover. Do not claim a custom native thumbnail.
    first = subprocess.check_output(['ffmpeg','-v','error','-i',str(path/f'short_{platform}.mp4'),
              '-frames:v','1','-vf','scale=270:480','-f','hash','-hash','sha256','-'],timeout=45).decode().strip()
    require(re.fullmatch(r'SHA256=[a-f0-9]{64}',first),'OPENING_FRAME_REQUIRED')
    write(path/'treatment.json',dict(platform=platform,brief_sha256=digest(brief),hook=opener,
          cover=first,first_frame=scenes[0]['visual_query'],cut=[s['visual_query'] for s in scenes],
          payoff=brief['payoff'],hashtags=selected['hashtags'],**tracking))


def produce(implementation, plan, platform, rid):
    root = (PRIVATE/platform).resolve()
    root.mkdir()
    prefix = f"{plan['target_date']}-{plan['slot']}-{platform}"
    request = (PRIVATE/(prefix+'-request.json')).resolve()
    data = load(request,{})
    b = plan[platform]
    require(digest(b)==data['platform_brief_sha256'] and digest(plan)==data['platform_plan_sha256']
            and digest(data['source_context'])==b['source_context_sha256']
            and datetime.now(timezone.utc)<stamp(b['expires_at']),'STALE_RENDER')
    source, lock = root/'source.json', root/'contract.json'
    write(source,b['source_context'])
    env = dict(os.environ, TAYVORIQ_PRODUCTION_RUN_ID=rid, TOPIC=b['title'], TREND_ID=data['request_id'],
               TAYVORIQ_SOURCE_CONTEXT_FILE=str(source), SOURCE_CONTEXT_SHA256=b['source_context_sha256'],
               SOURCE_REQUEST_ID_PIN=data['request_id'], TAYVORIQ_TELEGRAM_PROGRESS='false')
    def run(tool, *args):
        subprocess.run([sys.executable,'tools/tayvoriq_'+tool+'.py',*args],check=True,cwd=implementation,env=env)
    run('retention_v5','lock','--request',request,'--out',lock)
    run('retention_v5','check','--contract',lock)
    run('lightweight_preflight')
    run('preflight_check','--report-out',root/'preflight.json')
    env['TAYVORIQ_RETENTION_CONTRACT_FILE'] = str(lock)
    if platform == 'youtube' and b['source_context']['platform_production'].get('planned_variant') == 'B':
        subscribe_cue.configure(env,root)
    out, state, report = root/'media', root/'state.json', root/'report.json'
    run('autonomous_entrypoint','--trend-mode','approved_trend','--trend-scope','auto_scope','--topic',b['title'],
        '--language','Deutsch','--platform','youtube_tiktok','--target-duration',('35' if platform=='youtube' else '72'),'--llm-provider','auto',
        '--outdir',out,'--site-root',root/'site','--run-id',rid,'--state-out',state,'--report-out',report,
        '--request-out',root/'request.json','--max-runtime-attempts','1','--self-heal-depth','0',
        '--target-branch','feature/multi-platform-distribution-package')
    job = (implementation/load(state,{})['job_dir']).resolve()
    require(job.is_relative_to(out) and load(report,{}).get('state')=='SUCCESS','RENDER_STOPPED')
    # The controller can place the site index in its review tree.
    site = root/'site/runs'/rid
    if not (job/'index.html').exists() and (site/'index.html').is_file():
        shutil.copyfile(site/'index.html',job/'index.html')
    finalize(job,platform,data,b,rid)
    run('publication_quality_gate_v2','--job-dir',job,'--targets','youtube_tiktok')
    return job


def main(queue, implementation, destination):
    rid = os.environ['GITHUB_RUN_ID']
    require(os.getenv('GITHUB_REPOSITORY')=='mojo72549-arch/shorts-agent-studio' and
            os.getenv('GITHUB_REF')=='refs/heads/main' and re.fullmatch(r'[1-9]\d{0,15}',rid),'PRIVATE_RUN_REQUIRED')
    head = subprocess.check_output(['git','-C',implementation,'rev-parse','HEAD'],text=True).strip()
    green = load(GREEN,{})
    require(green.get('full_preflight_passed') is True and head==green['implementation_sha'],'GREEN_PIN_REQUIRED')
    plan = replay(queue)
    jobs = {p:produce(implementation,plan,p,rid) for p in PLATFORMS}
    release = f"trends-{plan['target_date']}-{plan['slot']}-{rid}"
    target = destination/release
    proof = pack(plan,jobs,release,target)
    proof['studio_sha']=head
    write(target/'binding.json',proof)
    write(target/'plan.json',plan)
    print('Private portfolio ready:',release)


if __name__ == '__main__':
    main(*(Path(x).resolve() for x in sys.argv[1:]))
