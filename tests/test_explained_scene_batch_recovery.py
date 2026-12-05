import base64
import json
from pathlib import Path
import pytest
from test_tayvoriq_contabo_checkpoint_audit_recovery import (
    bound_request,evidence_files,archive_files,packed,unpack,ARTIFACT,CONTROLLER,SCENE_RECOVERY)
import tayvoriq_contabo_recovery_decision as recovery


def fixture():
    args=bound_request()
    args[1]['quality_recovery']=dict(controller_run_id=CONTROLLER,repair_kind=SCENE_RECOVERY,
                                    visual_score_contract_recovery_verified=True)
    args[3]['explained_scene_batch_verified']=True
    files=evidence_files(args[1]);audit=files['job/preapproval_ai_audit.json']
    targets={('tiktok',3),('youtube_shorts',3),('youtube_shorts',5)}
    audit['blockers']=['score_below_threshold:visual:68<78']+[
        f'visual_agent:scene_off_topic:{p}:{n}' for p,n in sorted(targets)]
    audit['visual_review'].update(score_contract_version='visual-score-v1',quality_defects=[
        dict(platform=p,scene=n,observation='wrong motif or framing',correction='replace this clip') for p,n in targets],
        scene_checks=[dict(platform=p,scene=n,relevant=(p,n) not in targets,distinct=True)
                      for p in ('tiktok','youtube_shorts') for n in range(1,7)])
    return args,files


def classify(args,files,ready=True):
    return recovery.contabo_decision(*args,explained_batch_worker_ready=lambda:ready,
        diagnostics=lambda _: (ARTIFACT,'2026-11-28T14:11:48Z',unpack(*packed(archive_files(files)))))


def test_only_the_three_explicit_failed_scenes_are_admitted_once():
    args,files=fixture();proof=classify(args,files)
    assert proof['state']=='RETRY_ELIGIBLE' and proof['explained_scene_plan_verified']
    assert proof['scenes']==[dict(platform='tiktok',scene=3),dict(platform='youtube_shorts',scene=3),dict(platform='youtube_shorts',scene=5)]
    assert proof['planned_attempts']==1 and proof['quality_gates_weakened'] is False
    args[1]['quality_recovery_history']=[{'explained_scene_plan_verified':True}]
    assert classify(args,files)['state']=='AWAITING_VERIFIED_SCENE_FIX'


@pytest.mark.parametrize('fault',['old_pin','same_code','missing_defect','bad_other_scene','unverified','missing_new_green','nonvisual_failure'])
def test_missing_proof_or_wrong_scope_cannot_run(fault):
    args,files=fixture()
    if fault=='same_code':args[3]['implementation_sha']='a'*40
    if fault=='missing_defect':files['job/preapproval_ai_audit.json']['visual_review']['quality_defects'].pop()
    if fault=='bad_other_scene':files['job/preapproval_ai_audit.json']['visual_review']['scene_checks'][0]['relevant']=False
    if fault=='unverified':args[3]['full_preflight_passed']=False
    if fault=='missing_new_green':args[3]['explained_scene_batch_verified']=False
    if fault=='nonvisual_failure':files['job/preapproval_ai_audit.json']['blockers'].append('score_below_threshold:factual_accuracy:40<85')
    assert classify(args,files,ready=fault!='old_pin')['state']!='RETRY_ELIGIBLE'


def test_caller_requires_the_batch_contract_in_the_actual_immutable_private_pin(monkeypatch):
    content=(Path(__file__).parents[1]/'.github/workflows/tayvoriq-deliver-video-now.yml').read_text()
    def response(command,**kwargs):
        text=('uses: control/repo/.github/workflows/tayvoriq-deliver-video-now.yml@'+'c'*40
              if 'shorts-agent-studio' in command[-1] else content)
        return json.dumps({'content':base64.b64encode(text.encode()).decode()})
    monkeypatch.setattr(recovery.subprocess,'check_output',response)
    assert recovery.private_scene_worker_ready('token','control/repo',explained_batch=True)
    content=content.replace('EXPLAINED_SCENE_BATCH_V1','OLD_CALLER')
    assert not recovery.private_scene_worker_ready('token','control/repo',explained_batch=True)
