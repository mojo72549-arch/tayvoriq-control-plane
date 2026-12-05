"""Execute the actual pinned workflow's authorization, without any network."""
import hashlib
import json
import os
from pathlib import Path
from types import SimpleNamespace
import textwrap
import pytest


@pytest.mark.parametrize('fault',['valid','old_limit','wrong_hash','extra_scene','legacy_two'])
def test_exact_three_scene_transport_keeps_identity_and_checkpoint_guards(tmp_path,monkeypatch,capsys,fault):
    source=(Path(__file__).parents[1]/'.github/workflows/tayvoriq-deliver-video-now.yml').read_text()
    fragment=source.split("          mode = repair.get('repair_kind')",1)[1].split('\n          SCENE',1)[0]
    code=textwrap.dedent("          mode = repair.get('repair_kind')"+fragment)
    meta={'source':'exact retained checkpoint'}
    digest=hashlib.sha256(json.dumps(meta,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()).hexdigest()
    repair=dict(repair_kind='SINGLE_SCENE_CHECKPOINT_REPAIR',request_id='approved',controller_run_id=123,
        source_context_sha256='a'*64,next_implementation_sha='b'*40,planned_attempts=1,quality_gates_weakened=False,
        parent_run_id=122,voice_platforms_passed=True,scoped_scene_plan_verified=True,
        explained_scene_plan_verified=True,checkpoint_content_sha256=digest,
        scenes=[dict(platform='tiktok',scene=3),dict(platform='youtube_shorts',scene=3),dict(platform='youtube_shorts',scene=5)])
    if fault=='old_limit':repair.pop('explained_scene_plan_verified')
    if fault=='wrong_hash':repair['checkpoint_content_sha256']='c'*64
    if fault=='extra_scene':repair['scenes'].append(dict(platform='tiktok',scene=1))
    if fault=='legacy_two':
        repair.pop('explained_scene_plan_verified');repair['scenes']=repair['scenes'][:2]
    request=dict(request_id='approved',golden_path_run_id=123,source_context_sha256='a'*64)
    monkeypatch.chdir(tmp_path)
    (tmp_path/'out/recovery-checkpoint').mkdir(parents=True)
    (tmp_path/'out/recovery-checkpoint/meta.json').write_text(json.dumps(meta))
    monkeypatch.setenv('TAYVORIQ_PRODUCTION_RUN_ID','123')
    monkeypatch.setenv('SOURCE_CONTEXT_SHA256','a'*64)
    ns=dict(repair=repair,request=request,request_id='approved',Path=Path,json=json,os=os,
        subprocess=SimpleNamespace(check_output=lambda *a,**k:'b'*40))
    if fault in ('valid','legacy_two'):
        exec(compile(code,'actual-scene-transport','exec'),ns)
        output=capsys.readouterr().out
        assert 'tiktok:3,youtube_shorts:3' in output
        if fault=='valid':assert 'youtube_shorts:5 122' in output
    else:
        with pytest.raises(AssertionError):exec(compile(code,'actual-scene-transport','exec'),ns)
