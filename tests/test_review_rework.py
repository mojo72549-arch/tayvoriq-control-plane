import copy
import sys
import json
from pathlib import Path
import pytest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
from tayvoriq_review_rework import reconcile, operator_event, replacement, QUALITY


def inputs():
    pointer=dict(schema='tayvoriq-active-production-request-v1',state='COMPLETED',golden_path_run_id=10,execution_run_id=11,
                 approval_key='original-approval',contract_sha256='b'*64,
                 request_id='story-example',source_context_sha256='a'*64)
    request={**pointer,'production_completion':dict(state='REVIEW_READY',golden_path_run_id=10,
        telegram_message_id=123,quality_gates_weakened=False)}
    decision=dict(schema='tayvoriq-artifact-approval',state='REJECTED',review_id='10',request_id='story-example',
        source_context_sha256='a'*64,telegram_message_id=123,decision_id='user-rejection',decided_at='2026-11-30T16:00:00Z',
        rejection_reason='Passende bewegte Szenen und konsistente Figur fehlen.',
        rework=dict(schema='tayvoriq-story-rework-v1',state='REFERENCE_REQUIRED',reference_verified=False,
            production_started=False,publish_allowed=False,owner='TAYVORIQ',next_action='Referenzvideo zuordnen.'))
    return pointer,request,decision


def test_rejection_uses_existing_orchestrator_without_claiming_a_running_repair():
    result={'topic':'Wie die Eisenbahn unsere Uhrzeit veränderte'}
    assert reconcile(result,*inputs())
    assert result['action']=='NONE' and result['state']=='REJECTED' and result['next_check_at'] is None
    event=operator_event(result)
    assert event['diagnostic_operation']=='review_rework'
    assert 'noch nicht produziert' in event['text'] and event['user_action_required'] is True
    again=copy.deepcopy(result);again['checked_at']='2026-11-30T17:00:00Z'
    assert operator_event(again)['id']==event['id']


@pytest.mark.parametrize('field,value',[('request_id','other'),('source_context_sha256','b'*64),
    ('telegram_message_id',999),('review_id','99'),('state','APPROVED')])
def test_foreign_or_approved_decisions_cannot_request_a_rework(field,value):
    pointer,request,decision=inputs();decision[field]=value
    result={'action':'NONE','state':'REVIEW_READY'}
    assert not reconcile(result,pointer,request,decision)
    assert 'review_rework' not in result


def quality_inputs():
    pointer,request,decision=inputs()
    plan=json.loads((Path(__file__).resolve().parents[1]/'config/story-episodes/eisenbahn-uhrzeit.json').read_text())
    request.update(production_profile='story_explainer_v1',source_context={'story_plan':plan})
    decision.update(followup_action='repair',decided_via='control_center')
    decision['rework'].update(reference_required=False)
    return pointer,request,decision


def test_feedback_is_sufficient_and_its_notification_requires_no_reference_upload():
    result={};assert reconcile(result,*quality_inputs())
    assert result['reason']=='STORY_QUALITY_REWORK_REQUESTED'
    event=operator_event(result)
    assert event['user_action_required'] is False
    assert event['state']=='QUALITY_REWORK_REQUESTED'
    assert 'realitätsnahe' in event['next'] and 'noch nicht produziert' in event['text']


def test_voice_rejection_requires_new_audio_without_sourcing_new_visuals():
    pointer,request,decision=quality_inputs()
    decision['rework'].update(scope='full_story_rebuild')
    decision.update(rejection_reason_code='voice',rejection_reason='Die Stimme klingt künstlich.')
    result={}
    assert reconcile(result,pointer,request,decision)
    event=operator_event(result)
    assert 'Erzähleraufnahme' in event['next_proof'] and event['user_action_required'] is False
    task,child=replacement(pointer,request,decision,{'media_cost_policy':{'additional_cost_budget_eur':0}})
    assert child is None and task['state']=='VOICE_VERIFICATION_REQUIRED'
    assert set(task['preserve']) >= {'script','visuals'} and 'visuals' not in task['replace']
    assert 'free_sourcing' not in task


def test_new_story_rejections_derive_a_quality_rework_from_the_actual_reason():
    pointer,request,decision=quality_inputs();decision.pop('rework')
    result={};assert reconcile(result,pointer,request,decision)
    assert result['review_rework']['rework']['acceptance_criteria']==QUALITY
    decision.pop('followup_action')
    assert reconcile({},pointer,request,decision)
    decision['followup_action']='new_trends'
    assert reconcile({},pointer,request,decision) is False


def test_an_incapable_old_drawing_profile_cannot_restart_the_rejected_version():
    task,child=replacement(*quality_inputs(),{'enabled':True,'contract_tests_passed':True})
    assert child is None and task['state']=='IMPLEMENTATION_REQUIRED'
    assert task['production_started'] is False and task['publish_allowed'] is False


def test_ready_revision_preserves_topic_evidence_and_feedback_and_is_idempotent():
    pointer,request,decision=quality_inputs()
    plan=copy.deepcopy(request['source_context']['story_plan'])
    for scene in plan['scenes']:scene['visual_requirements']=QUALITY
    decision['rework']['replacement_plan']=plan
    profile={'enabled':True,'contract_tests_passed':True,'rework_on_rejection':True,
             'rework_capabilities':dict.fromkeys(QUALITY,True)}
    task,child=replacement(pointer,request,decision,profile)
    assert task['state']=='READY' and child['rework_of_request_id']==request['request_id']
    assert child['topic']==plan['title'] and child['rework_feedback']==decision['rejection_reason']
    assert child['approved_via']=='control_center'
    assert replacement(pointer,request,decision,profile)[1]['request_id']==child['request_id']
    plan['sources'][0]['url']='https://wrong.test/'
    with pytest.raises(ValueError,match='SOURCE_OR_TOPIC_CHANGED'):
        replacement(pointer,request,decision,profile)


def test_watchdog_records_the_actual_capability_blocker_without_requiring_a_reference(tmp_path,monkeypatch):
    import tayvoriq_story_dispatch as dispatch
    pointer,request,decision=quality_inputs();pointer['production_profile']='story_explainer_v1'
    monkeypatch.chdir(tmp_path)
    for path,data in [('requests/story-example.json',request),
        ('.automation/tayvoriq-artifact-decisions/10.json',decision),
        ('config/tayvoriq-story-profile.json',{'enabled':False})]:dispatch.write(Path(path),data)
    commits=[];monkeypatch.setattr(dispatch,'commit',lambda paths,message:commits.append(paths))
    assert dispatch.resume_rejected_story(pointer)
    assert dispatch.resume_rejected_story(pointer)
    assert len(commits)==1
    saved=dispatch.read(Path('.automation/tayvoriq-artifact-decisions/10.json'))
    assert saved['rework']['execution']['state']=='IMPLEMENTATION_REQUIRED'
    assert saved['rework']['reference_required'] is False
    assert saved['rejection_reason']==decision['rejection_reason']


def test_watchdog_hands_one_ready_revision_to_the_existing_dispatcher(tmp_path,monkeypatch):
    import tayvoriq_story_dispatch as dispatch
    pointer,request,decision=quality_inputs();pointer['production_profile']='story_explainer_v1'
    plan=copy.deepcopy(request['source_context']['story_plan'])
    for scene in plan['scenes']:scene['visual_requirements']=QUALITY
    decision['rework']['replacement_plan']=plan
    profile={'enabled':True,'contract_tests_passed':True,'rework_on_rejection':True,'rework_capabilities':dict.fromkeys(QUALITY,True)}
    monkeypatch.chdir(tmp_path)
    for path,data in [('requests/story-example.json',request),
        ('.automation/tayvoriq-artifact-decisions/10.json',decision),
        ('config/tayvoriq-story-profile.json',profile)]:dispatch.write(Path(path),data)
    monkeypatch.setattr(dispatch,'commit',lambda *args:None)
    monkeypatch.setattr(dispatch,'worker_finished',lambda value:True)
    calls=[]
    def bind(child,path,pointer,now):
        calls.append(child['request_id']);child['golden_path_run_id']=999;pointer['golden_path_run_id']=999
        dispatch.write(path,child);dispatch.write(dispatch.POINTER,pointer)
    monkeypatch.setattr(dispatch,'bind_dispatch',bind)
    monkeypatch.setattr(dispatch,'api',lambda path:{'status':'in_progress'})
    assert dispatch.resume_rejected_story(pointer)
    dispatch.watch()
    assert len(calls)==1
    child=dispatch.read(Path('requests')/(calls[0]+'.json'))
    assert child['rework_feedback']==decision['rejection_reason']
    assert child['original_source_context_sha256']==request['source_context_sha256']


def scene_only_inputs():
    from tayvoriq_story_profile import digest
    pointer,request,decision=quality_inputs()
    plan=copy.deepcopy(request['source_context']['story_plan'])
    for scene in plan['scenes']:scene['visual_requirements']=QUALITY
    audio=dict(schema='tayvoriq-story-audio-reuse-v1',source_request_id=request['request_id'],source_run_id=10,
        source_context_sha256=request['source_context_sha256'],source_video_sha256='c'*64,audio_stream_sha256='d'*64,
        script_sha256=digest([s['spoken'] for s in plan['scenes']]),forbid_tts=True,preserve_timing=True,
        source_video_url='https://mojo72549-arch.github.io/mind-reset-daily/tayvoriq/runs/10/short_youtube.mp4')
    decision['rework'].update(scope='scenes_only',audio_reuse=audio,replacement_plan=plan)
    return pointer,request,decision


def test_scene_rework_preserves_audio_and_never_uses_a_route_without_audio_reuse_support():
    args=scene_only_inputs()
    profile=dict(enabled=True,contract_tests_passed=True,rework_on_rejection=True,rework_capabilities=dict.fromkeys(QUALITY,True))
    task,child=replacement(*args,profile)
    assert child is None and task['state']=='IMPLEMENTATION_REQUIRED'
    assert 'audio' in task['preserve'] and task['replace']==['visuals','scene_direction','final_export']
    profile['rework_capabilities']['preserve_existing_audio']=True
    task,child=replacement(*args,profile)
    assert child['audio_reuse']==args[2]['rework']['audio_reuse'] and child['rework_scope']=='scenes_only'


@pytest.mark.parametrize('change',['request','run','hash','tts','script'])
def test_scene_rework_fails_closed_if_audio_or_the_spoken_text_changes(change):
    pointer,request,decision=scene_only_inputs();audio=decision['rework']['audio_reuse']
    if change=='request':audio['source_request_id']='another'
    if change=='run':audio['source_run_id']=99
    if change=='hash':audio['audio_stream_sha256']='invalid'
    if change=='tts':audio['forbid_tts']=False
    if change=='script':decision['rework']['replacement_plan']['scenes'][0]['spoken']+=' Anderer Text.'
    with pytest.raises(ValueError,match='STORY_REWORK_AUDIO_'):
        replacement(pointer,request,decision,{})


def test_an_observed_provider_auth_failure_is_actionable_without_fake_retry_or_render():
    pointer,request,decision=scene_only_inputs()
    external=dict(schema='tayvoriq-media-provider-blocker-v1',code='VIDEO_PROVIDER_AUTH_REQUIRED',
        provider='runway',observed_at='2026-11-30T18:30:00Z',detail='Die Verbindung zum Videogenerator ist abgelaufen.',
        required_action='Den Videogenerator in dieser Unterhaltung erneut verbinden.')
    decision['rework']['external_blocker']=external
    task,child=replacement(pointer,request,decision,{})
    assert child is None and task['production_started'] is False
    assert task['state']=='PROVIDER_AUTH_REQUIRED' and task['user_action_required'] is True
    decision['rework']['execution']=task;result={};assert reconcile(result,pointer,request,decision)
    event=operator_event(result)
    assert event['user_action_required'] is True and event['decision_required']==external['required_action']
    assert event['next_check_at'] is None and event['state']=='PROVIDER_AUTH_REQUIRED'


def test_zero_additional_budget_uses_existing_free_media_and_ignores_paid_provider_auth():
    pointer,request,decision=scene_only_inputs()
    decision['rework']['external_blocker']=dict(schema='tayvoriq-media-provider-blocker-v1',code='VIDEO_PROVIDER_AUTH_REQUIRED',
        observed_at='2026-11-30T18:00:00Z',detail='Expired Runway login',required_action='Reconnect')
    policy=dict(additional_cost_budget_eur=0,paid_generation_allowed=False,allowed_sources=['pexels','public_domain_archive'])
    task,child=replacement(pointer,request,decision,{'media_cost_policy':policy})
    assert child is None and task['state']=='FREE_MEDIA_SOURCING' and task['user_action_required'] is False
    assert task['media_cost_policy']==policy and 'external_blocker' not in task
    decision['rework']['execution']=task;result={};assert reconcile(result,pointer,request,decision)
    event=operator_event(result);assert event['user_action_required'] is False
    assert 'kostenlosen' in event['next'] and 'Anmeldung' in event['decision_required']


def test_scoped_free_scene_bundle_uses_verified_assembly_without_enabling_the_old_profile(tmp_path,monkeypatch):
    from tayvoriq_story_profile import digest
    from tayvoriq_review_rework import verified_free_rework_route
    from tayvoriq_contabo_handoff import production_pin
    pointer,parent,decision=scene_only_inputs();directive=decision['rework'];plan=directive['replacement_plan']
    rows=[]
    for i,scene in enumerate(plan['scenes']):
        sha=digest([scene['id'],i]);rows.append(dict(scene_id=scene['id'],sha256=sha,media_source='pexels',additional_cost_eur=0,
            url='https://videos.pexels.com/video-files/1/test.mp4',source_url='https://www.pexels.com/video/example-1/',
            independent_audit=dict(asset_sha256=sha,scene_id=scene['id'],origin='independent_visual_review',
                frame_sha256=[digest([i,j]) for j in range(3)],criteria=dict.fromkeys(QUALITY,True))))
    bundle=dict(schema='tayvoriq-visual-rework-bundle-v1',source_run_id=10,plan_sha256=digest(plan),scenes=rows)
    receipt=dict(schema='tayvoriq-scene-rework-verification-v1',state='SCENE_REWORK_ASSEMBLY_VERIFIED',tested_sha='f'*40,
        run_id=99,tests_passed=True,ffmpeg_audio_preservation_passed=True)
    route=dict(schema='tayvoriq-free-scene-route-v1',source_run_id=10,original_source_context_sha256=parent['source_context_sha256'],
        bundle_sha256=digest(bundle),verification_receipt=receipt)
    directive.update(visual_rework_bundle=bundle,scene_rework_route=route)
    policy={'additional_cost_budget_eur':0};profile={'enabled':False,'rework_on_rejection':True,'media_cost_policy':policy}
    task,child=replacement(pointer,parent,decision,profile)
    assert task['state']=='READY' and child['media_cost_policy']==policy
    assert child['active_story_implementation_sha']=='f'*40
    assert profile['enabled'] is False
    monkeypatch.chdir(tmp_path);Path('config').mkdir();Path('config/tayvoriq-story-profile.json').write_text(json.dumps(profile))
    assert production_pin(child)['implementation_sha']=='f'*40 and production_pin(child)['enabled'] is True
    changed=copy.deepcopy(child);changed['visual_rework_bundle']['scenes'][0]['additional_cost_eur']=1
    with pytest.raises(ValueError,match='BUNDLE|ROUTE'):verified_free_rework_route(changed)
    changed=copy.deepcopy(child);changed['scene_rework_route']['verification_receipt']['tests_passed']=False
    with pytest.raises(ValueError,match='UNVERIFIED'):verified_free_rework_route(changed)
    changed=copy.deepcopy(child);changed['active_story_implementation_sha']='a'*40
    with pytest.raises(AssertionError,match='PIN_CHANGED'):production_pin(changed)


def test_oversized_checked_export_waits_for_a_verified_fix_instead_of_replaying_the_renderer(tmp_path,monkeypatch):
    import tayvoriq_story_dispatch as dispatch
    rid='story-exportfix';pointer=dict(state='ACTIVE',request_id=rid,production_profile='story_explainer_v1',golden_path_run_id=99)
    request=dict(request_id=rid,source_context_sha256='a'*64,active_story_implementation_sha='f'*40,
        story_export_repair_hold=dict(implementation_sha='f'*40,failure_code='STORY_MASTER_TRANSPORT_BUDGET_EXCEEDED',controller_run_id=99))
    monkeypatch.chdir(tmp_path);dispatch.write(dispatch.POINTER,pointer);dispatch.write(Path('requests')/(rid+'.json'),request)
    monkeypatch.setattr(dispatch,'validate_request',lambda value:None)
    monkeypatch.setattr(dispatch,'commit',lambda *args:None)
    def never_replay(*args,**kwargs):raise AssertionError('The oversized renderer must not run again')
    monkeypatch.setattr(dispatch,'api',never_replay);dispatch.watch()
    saved=dispatch.read(Path('state/story-recovery')/(rid+'.json'))
    assert saved['state']=='VERIFIED_EXPORT_FIX_REQUIRED' and saved['next_scheduled_check_at']
