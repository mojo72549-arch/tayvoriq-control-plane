"""Pack or restore two separate Golden Path jobs under one pinned private revision."""
from hashlib import sha256
import json
from pathlib import Path
import shutil
import subprocess
import sys

from tayvoriq_artifact_approval import FILES, verify_evidence
from tayvoriq_platform_plan import PLATFORMS, digest, load, require, validate_plan, write
from tayvoriq_telegram_cut import assemble


def validate_cut(path, platform, brief):
    job = load(path/'job.json', {})
    variant = 'youtube_shorts' if platform == 'youtube' else 'tiktok'
    require(job.get('source_context_sha256') == brief['source_context_sha256']
            and job.get('topic') == brief['title'], 'PRODUCTION_REQUEST_CHANGED')
    text = job.get('variants',{}).get(variant,{}).get('text_package') or job.get('text_package',{})
    meta = text.get('youtube_metadata' if platform=='youtube' else 'tiktok_metadata') or {}
    title = meta.get('title') if platform=='youtube' else (path/'tiktok_caption.txt').read_text().strip()
    require(title and text.get('script') and (platform!='youtube' or meta.get('description')), 'MISSING_PACKAGE')
    treatment = load(path/'treatment.json', {})
    require(treatment.get('brief_sha256') == digest(brief) and treatment.get('platform') == platform
            and all(treatment.get(k) for k in ('hook','cover','cut','hashtags','payoff','first_frame'))
            and treatment['hook'] in text['script'] and all(tag in (title+' '+str(meta)) for tag in treatment['hashtags']),
            'PRODUCTION_TREATMENT_CHANGED')
    public_copy = meta.get('description','') if platform=='youtube' else title
    if brief.get('bridge'):
        require(brief['bridge']['line'] in public_copy, 'MISSING_BRIDGE')
    else:
        handle = '@tayvoriqofficial' if platform=='youtube' else '@tayvoriq'
        require(handle not in public_copy.casefold(), 'UNVERIFIED_BRIDGE')
    seconds = float(subprocess.check_output(['ffprobe','-v','error','-show_entries','format=duration',
                    '-of','default=nw=1:nk=1',str(path/f'short_{platform}.mp4')], timeout=30))
    lo, hi = brief['target_seconds']
    require(lo <= seconds <= hi, 'DURATION_OUTSIDE_BRIEF')
    return title, treatment


def validate_pair(pair, plan):
    (y, a), (t, b) = [validate_cut(pair[p],p,plan[p]) for p in PLATFORMS]
    require(y != t and all(a[k] != b[k] for k in ('hook','cover','cut')), 'IDENTICAL_PLATFORM_TREATMENT')


def pack(plan, jobs, release, output):
    """Run on private storage only. Preserve the two complete publication-gate bundles."""
    require(not output.exists() and output.name == release, 'EXISTING_OR_WRONG_RELEASE')
    validate_pair(jobs,plan)
    proof = dict(portfolio_release_id=release)
    for p, folder in jobs.items():
        rid = load(folder/'job.json',{})['github_run_id']
        hashes = {k:sha256((folder/k).read_bytes()).hexdigest() for k in FILES}
        verify_evidence(folder,hashes,str(rid))
        item = dict(review_id=int(rid), source_context_sha256=plan[p]['source_context_sha256'],
                    size_bytes=(folder/f'short_{p}.mp4').stat().st_size, files_sha256=hashes)
        require(0 < item['size_bytes'] <= 50_000_000, 'INVALID_PREVIEW_SIZE')
        if p == 'youtube':
            proof.update(item)
            root = output
        else:
            proof['tiktok_cut'] = item
            root = output/'tiktok'
        dest = root/'release'
        dest.mkdir(parents=True)
        for f in folder.iterdir():
            if f.is_file() and not f.is_symlink() and (f.name in FILES or f.name in
                    ('story-evidence.json','treatment.json')) and f.suffix != '.mp4':
                shutil.copyfile(f,dest/f.name)
        write(dest/'publication-preparation.json',dict(item,plan_sha256=digest(plan)))
        for platform in PLATFORMS:
            name = f'short_{platform}.mp4'
            media = root/platform
            media.mkdir()
            with (folder/name).open('rb') as stream:
                n = 0
                while part := stream.read(750_000):
                    (media/f'part-{n:03}').write_bytes(part)
                    n += 1
            write(media/'manifest.json',dict(schema='tayvoriq-telegram-cut-v1',id=release,parts=n,
                  size_bytes=(folder/name).stat().st_size,sha256=hashes[name]))
    require(proof['files_sha256']['short_youtube.mp4']!=proof['tiktok_cut']['files_sha256']['short_tiktok.mp4'],
            'MEDIA_REUSE')
    return proof


def restore_pair(d, asset_path, target):
    plan = d['platform_plan']
    validate_plan(d,plan['slot'])
    pair = {'youtube':target, 'tiktok':target/'tiktok'}
    for p, folder in pair.items():
        item = d if p == 'youtube' else d['tiktok_cut']
        base = Path(asset_path) if p=='youtube' else Path(asset_path)/'tiktok'
        root = Path('studio-cut')/base
        proof = load(root/'release/publication-preparation.json',{})
        require(proof.get('plan_sha256') == digest(plan) and all(proof[k]==item[k] for k in
                ('review_id','source_context_sha256','files_sha256','size_bytes')), 'UNBOUND_CUT')
        shutil.copytree(root/'release',folder)
        for variant in PLATFORMS:
            name = f'short_{variant}.mp4'
            size = load(root/variant/'manifest.json',{})['size_bytes']
            require(type(size) is int and 0<size<=50_000_000 and (variant!=p or size==item['size_bytes']),
                    'INVALID_MEDIA_LENGTH')
            assemble(dict(asset_path=str(base/variant),id=d['portfolio_release_id'],sha256=item['files_sha256'][name],
                          size_bytes=size),folder/name)
        verify_evidence(folder,item['files_sha256'],str(item['review_id']))
    validate_pair(pair,plan)


if __name__ == '__main__':
    plan_file, youtube, tiktok, destination = map(Path, sys.argv[1:])
    proof = pack(load(plan_file,{}),dict(youtube=youtube,tiktok=tiktok),destination.name,destination)
    write(destination/'binding.json',proof)
