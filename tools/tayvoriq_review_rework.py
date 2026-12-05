"""Keep an operator-requested story rebuild bound to the delivered, rejected version."""
import hashlib
import json
import re
from copy import deepcopy
from urllib.parse import urlparse

QUALITY = ['realistic_subjects', 'scene_subject_match', 'meaningful_motion',
           'character_continuity', 'narrative_causality', 'no_schematic_fallback']
VOICE_QUALITY = ['natural_german_narration', 'verifiable_wording', 'balanced_audio']
VOICE_NEXT_ACTION = 'Eine natürliche deutsche Erzähleraufnahme erstellen und den vollständigen Sprechertext prüfen.'


def quality_rework(decision, request):
    value = deepcopy(decision.get('rework') or {})
    if (not value and request.get('production_profile') == 'story_explainer_v1'
            and decision.get('followup_action') in {None, 'auto', 'repair'}):
        value = dict(schema='tayvoriq-story-rework-v1', state='QUALITY_REWORK_REQUESTED',
            scope='full_story_rebuild', owner='TAYVORIQ', reference_required=False,
            production_started=False, publish_allowed=False)
    if (value.get('reference_required') is False and decision.get('rejection_reason_code') == 'voice'
            and value.get('scope') in {None, 'full_story_rebuild', 'voice_only'}):
        if value.get('scope')!='voice_only':
            value.pop('execution',None)
            value.pop('free_sourcing',None)
            value['next_action'] = VOICE_NEXT_ACTION
        value.update(scope='voice_only', state='QUALITY_REWORK_REQUESTED', acceptance_criteria=VOICE_QUALITY)
        value.setdefault('next_action',VOICE_NEXT_ACTION)
    elif value.get('reference_required') is False:
        if value.get('state')=='REFERENCE_REQUIRED':
            value.pop('next_action',None)
        value.update(state='QUALITY_REWORK_REQUESTED', acceptance_criteria=QUALITY)
        value.setdefault('next_action','Die beanstandete Fassung anhand deiner Kritikpunkte überarbeiten; passende realitätsnahe Szenen und bewegte Handlung erneut prüfen.')
    return value


def reconcile(result, pointer, request, decision):
    if decision.get('followup_action')=='new_trends':
        return False
    completion = request.get('production_completion') or {}
    rework = quality_rework(decision, request)
    run = pointer.get('golden_path_run_id')
    if not (pointer.get('schema') == 'tayvoriq-active-production-request-v1'
            and pointer.get('state') == 'COMPLETED' and type(run) is int and run > 0
            and request.get('golden_path_run_id') == run
            and pointer.get('request_id') == request.get('request_id') == decision.get('request_id')
            and pointer.get('source_context_sha256') == request.get('source_context_sha256') == decision.get('source_context_sha256')
            and pointer.get('source_context_sha256')
            and all(pointer.get(k) and pointer[k] == request.get(k) for k in ('approval_key','contract_sha256'))
            and decision.get('schema') == 'tayvoriq-artifact-approval'
            and decision.get('state') == 'REJECTED' and str(decision.get('review_id')) == str(run)
            and completion.get('state') == 'REVIEW_READY' and completion.get('golden_path_run_id') == run
            and completion.get('quality_gates_weakened') is False
            and type(completion.get('telegram_message_id')) is int and completion['telegram_message_id'] > 0
            and decision.get('telegram_message_id') == completion['telegram_message_id']
            and rework.get('schema') == 'tayvoriq-story-rework-v1'
            and (rework.get('state') == 'REFERENCE_REQUIRED' and rework.get('reference_verified') is False
                 or rework.get('state') == 'QUALITY_REWORK_REQUESTED' and rework.get('reference_required') is False)
            and rework.get('production_started') is False and rework.get('publish_allowed') is False
            and decision.get('decision_id') and decision.get('decided_at') and decision.get('rejection_reason')):
        return False
    result.update(action='NONE', state='REJECTED', reason='STORY_QUALITY_REWORK_REQUESTED' if rework['state']=='QUALITY_REWORK_REQUESTED' else 'STORY_STYLE_REFERENCE_REQUIRED',
                  dispatch_verified=False, next_check_at=None,
                  review_rework={**decision, 'rework':rework, 'controller_run_id':run,
                                 'worker_run_id':pointer.get('execution_run_id')})
    result['decision_key'] = hashlib.sha256(decision['decision_id'].encode()).hexdigest()
    return True


def operator_event(result):
    decision = result['review_rework']
    rework = decision['rework']
    event = {k:decision[k] for k in ('request_id','source_context_sha256','controller_run_id','worker_run_id')}
    event.update(schema='tayvoriq-contabo-operator-event-v1', diagnostic_operation='review_rework',
        state=rework['state'], owner=rework['owner'], happened_at=decision.get('followup_requested_at') or decision['decided_at'],
        done='Deine Ablehnung und der Überarbeitungsauftrag sind gespeichert.',
        cause=decision['rejection_reason'], next=rework['next_action'],
        next_proof='Referenzvideo und daraus abgeleiteter Szenen- und Figurenplan.',
        decision_required='Link oder Dateiname des gemeinten Referenzvideos zuordnen.',
        user_action_required=True, next_check_at=None,
        review_forecast='Eine neue Videofassung ist noch nicht produziert. Es gibt noch keinen bestätigten Liefertermin.')
    if rework['state']=='QUALITY_REWORK_REQUESTED':
        event.update(user_action_required=False,
            next_proof='Neue realitätsnahe Szenenfassung mit bestandener Inhalts-, Bewegungs-, Kontinuitäts-, Sprach- und Exportprüfung.',
            decision_required='TAYVORIQ muss den passenden Produktionsweg und den tatsächlichen Start der Ersatzfassung bestätigen.')
        execution=rework.get('execution') or {}
        if rework.get('scope')=='voice_only':
            event.update(done='Die Ablehnung wegen Stimme und Ton ist gespeichert.',
                next_proof='Geprüfte deutsche Erzähleraufnahme und abspielbarer Export mit neuem Ton.',
                decision_required='TAYVORIQ prüft die Sprecheraufnahme und bestätigt den Export zur Videofreigabe.')
        if rework.get('scope')=='scenes_only':
            event['done']='Die abgelehnte Fassung ist archiviert. Nur die Szenen werden überarbeitet; Sprechertext und vorhandener Ton bleiben erhalten.'
        if (execution.get('request_id')==decision['request_id']
                and execution.get('source_context_sha256')==decision['source_context_sha256']
                and execution.get('decision_id')==decision['decision_id']
                and execution.get('state')=='IMPLEMENTATION_REQUIRED'):
            event.update(owner='TAYVORIQ-Produktionstechnik',
                next='Der Überarbeitungsauftrag ist gespeichert. Ein verifizierter Produktionsweg für die verlangten realitätsnahen, bewegten Szenen ist noch nicht bereit.')
        external=execution.get('external_blocker') or {}
        if (external.get('schema')=='tayvoriq-media-provider-blocker-v1'
                and execution.get('state')=='PROVIDER_AUTH_REQUIRED'):
            event.update(state='PROVIDER_AUTH_REQUIRED',owner='TAYVORIQ · Videogenerator',
                next=external['detail'],decision_required=external['required_action'],user_action_required=True,
                next_proof='Bestätigte Verbindung zum Videogenerator, danach erzeugte und unabhängig geprüfte Szenenclips. Die vorhandene Tonspur bleibt unverändert.')
        if (execution.get('media_cost_policy') or {}).get('additional_cost_budget_eur')==0:
            sourcing=execution.get('free_sourcing') or {}
            event.update(state=execution['state'],owner='TAYVORIQ · Contabo/Pexels',user_action_required=False,
                next='Passende vorhandene Bewegtbilder aus kostenlosen Quellen auswählen, prüfen und mit der gesicherten Tonspur zusammensetzen.',
                decision_required='Keine Anmeldung bei einem kostenpflichtigen Videogenerator erforderlich.',
                next_proof='Geprüfte kostenlose Szenenclips, unveränderte Tonspur und neuer Export zur Videofreigabe.')
            if sourcing.get('state')=='CANDIDATES_READY':
                event['next']='Die gefundenen kostenlosen Pexels-Clips auf Szenenbezug und Bildqualität prüfen.'
    event['text']='\n'.join(('TAYVORIQ · Video abgelehnt · Überarbeitung',result.get('topic',decision['request_id']),
        event['done'],event['cause'],event['next'],event['review_forecast'],
        'Aktueller Stand und bisherige Fassung: https://tayvoriq-control-center.vercel.app'))
    event['id']=hashlib.sha256(json.dumps(event,sort_keys=True,ensure_ascii=False).encode()).hexdigest()
    return event


def validate_footage_montage(row, require):
    shots = row.get('shots')
    require(isinstance(shots, list) and 1 <= len(shots) <= 6, 'STORY_REAL_SCENE_SHOTS_REQUIRED')
    for index, shot in enumerate(shots):
        media = urlparse(shot.get('url', ''))
        source = urlparse(shot.get('source_url', ''))
        stock = (
            shot.get('media_source') == 'pexels' and media.netloc == 'videos.pexels.com'
            and source.netloc == 'www.pexels.com' and source.path.startswith('/video/')
            and shot.get('license_url') == 'https://www.pexels.com/license/'
        )
        archive = (
            shot.get('media_source') == 'dvids' and media.netloc == 'd34w7g4gy10iej.cloudfront.net'
            and source.netloc == 'www.dvidshub.net' and source.path.startswith('/video/')
            and shot.get('license') == 'Public Domain'
            and shot.get('license_url') == 'https://www.dvidshub.net/about/copyright'
        )
        require(media.scheme == source.scheme == 'https' and (stock or archive)
                and shot.get('additional_cost_eur') == 0 and shot.get('creator'),
                'STORY_REAL_FOOTAGE_SOURCE_INVALID')
        require(re.fullmatch('[a-f0-9]{64}', str(shot.get('sha256', '')))
                and type(shot.get('start_frame')) is int and shot['start_frame'] >= 0
                and type(shot.get('frames')) is int and shot['frames'] >= 42
                and shot.get('layout') in {'crop', 'fit'}
                and type(shot.get('horizontal_anchor')) in {int, float}
                and 0 <= shot['horizontal_anchor'] <= 1
                and type(shot.get('vertical_anchor')) in {int, float}
                and 0 <= shot['vertical_anchor'] <= 1
                and type(shot.get('zoom')) in {int, float}
                and 1 <= shot['zoom'] <= 1.8
                and isinstance(shot.get('subject'), str) and shot['subject'].strip(),
                'STORY_REAL_FOOTAGE_SHOT_INVALID')
        evidence = shot.get('independent_audit') or {}
        frames = evidence.get('frame_sha256') or []
        require(evidence.get('schema') == 'tayvoriq-real-scene-audit-v1'
                and evidence.get('origin') == 'independent_visual_review'
                and evidence.get('model_revision')
                and evidence.get('scene_id') == row['scene_id']
                and evidence.get('shot_index') == index
                and evidence.get('asset_sha256') == shot['sha256']
                and len(set(frames)) >= 3
                and all(re.fullmatch('[a-f0-9]{64}', str(value)) for value in frames)
                and all((evidence.get('criteria') or {}).get(key) is True for key in QUALITY)
                and (not archive or evidence.get('historical_context_checked') is True),
                'STORY_REAL_FOOTAGE_AUDIT_REQUIRED')
    return shots



def verified_free_rework_route(request):
    """Enable only the audited scene revision; the unapproved drawing profile stays paused."""
    if request.get('series_pilot_route'):
        if __package__:
            from .tayvoriq_story_profile import verified_series_pilot
        else:
            from tayvoriq_story_profile import verified_series_pilot
        return verified_series_pilot(request)
    if __package__:
        from .tayvoriq_story_profile import digest, require
    else:
        from tayvoriq_story_profile import digest, require
    route=request.get('scene_rework_route') or {};bundle=request.get('visual_rework_bundle') or {}
    audio=request.get('audio_reuse') or {};receipt=route.get('verification_receipt') or {}
    if not route:return None
    require(request.get('rework_scope')=='scenes_only'
        and (request.get('media_cost_policy') or {}).get('additional_cost_budget_eur')==0
        and audio.get('forbid_tts') is True and audio.get('preserve_timing') is True
        and route.get('schema')=='tayvoriq-free-scene-route-v1'
        and route.get('source_run_id')==audio.get('source_run_id')
        and route.get('original_source_context_sha256')==request.get('original_source_context_sha256')
        and route.get('bundle_sha256')==digest(bundle)
        and receipt.get('schema')=='tayvoriq-scene-rework-verification-v1'
        and receipt.get('state')=='SCENE_REWORK_ASSEMBLY_VERIFIED'
        and receipt.get('tests_passed') is True and receipt.get('ffmpeg_audio_preservation_passed') is True
        and re.fullmatch('[a-f0-9]{40}',str(receipt.get('tested_sha','')))
        and type(receipt.get('run_id')) is int and receipt['run_id']>0,
        'STORY_FREE_SCENE_ROUTE_UNVERIFIED')
    plan=request['source_context']['story_plan']
    require(bundle.get('schema')=='tayvoriq-visual-rework-bundle-v1'
        and bundle.get('source_run_id')==audio['source_run_id']
        and bundle.get('plan_sha256')==request['story_plan_sha256']
        and [row.get('scene_id') for row in bundle.get('scenes',[])]==[scene['id'] for scene in plan['scenes']],
        'STORY_FREE_SCENE_BUNDLE_CHANGED')
    if route.get('footage_montage') is True:
        require(receipt.get('bundle_sha256') == route['bundle_sha256']
                and receipt.get('all_shots_passed') is True
                and receipt.get('tested_encoded_audio_sha256') == audio['audio_stream_sha256'],
                'STORY_REAL_FOOTAGE_PROOF_CHANGED')
    for row in bundle['scenes']:
        if route.get('footage_montage') is True:
            validate_footage_montage(row, require)
            continue
        audit=row.get('independent_audit') or {}
        require(row.get('media_source')=='pexels' and row.get('additional_cost_eur')==0
            and str(row.get('url','')).startswith('https://videos.pexels.com/')
            and str(row.get('source_url','')).startswith('https://www.pexels.com/video/')
            and re.fullmatch('[a-f0-9]{64}',str(row.get('sha256','')))
            and audit.get('asset_sha256')==row['sha256'] and audit.get('scene_id')==row['scene_id']
            and audit.get('origin')=='independent_visual_review'
            and len(set(audit.get('frame_sha256',[])))>=3
            and all((audit.get('criteria') or {}).get(key) is True for key in QUALITY),
            'STORY_FREE_SCENE_AUDIT_REQUIRED')
    return dict(enabled=True,contract_tests_passed=True,implementation_sha=receipt['tested_sha'])


def replacement(pointer, request, decision, profile):
    """Prepare one authorized revision; the existing story dispatcher owns execution."""
    result={}
    if not reconcile(result,pointer,request,decision) or result['review_rework']['rework']['state']!='QUALITY_REWORK_REQUESTED':
        return None, None
    from tayvoriq_story_profile import digest, make_request, validate_plan, require
    directive=result['review_rework']['rework']
    task=dict(schema='tayvoriq-story-rework-task-v1',request_id=request['request_id'],
        source_context_sha256=request['source_context_sha256'],rejected_run_id=pointer['golden_path_run_id'],
        decision_id=decision['decision_id'],feedback=decision['rejection_reason'],
        acceptance_criteria=QUALITY,preserve=['topic','sources','claims'],
        replace=['visuals','scene_direction','script_when_needed','voice_when_script_changed','captions_when_changed','final_export'],
        production_started=False,publish_allowed=False,owner='TAYVORIQ Story Watchdog')
    if directive.get('scope')=='voice_only':
        task.update(scope='voice_only', acceptance_criteria=VOICE_QUALITY,
            preserve=['topic','sources','claims','script','visuals'],
            replace=['voice','audio_mix','caption_timing','final_export'],
            state='VOICE_VERIFICATION_REQUIRED',next_action='VERIFY_GERMAN_NARRATOR',user_action_required=False)
        return task,None
    audio=directive.get('audio_reuse')
    if directive.get('scope')=='scenes_only':
        original=request['source_context']['story_plan']
        require(isinstance(audio,dict) and audio.get('schema')=='tayvoriq-story-audio-reuse-v1'
            and audio.get('source_request_id')==request['request_id']
            and audio.get('source_run_id')==pointer['golden_path_run_id']
            and audio.get('source_context_sha256')==request['source_context_sha256']
            and audio.get('script_sha256')==digest([s['spoken'] for s in original['scenes']])
            and re.fullmatch('[a-f0-9]{64}',str(audio.get('audio_stream_sha256','')))
            and re.fullmatch('[a-f0-9]{64}',str(audio.get('source_video_sha256','')))
            and audio.get('source_video_url')==f"https://mojo72549-arch.github.io/mind-reset-daily/tayvoriq/runs/{pointer['golden_path_run_id']}/short_youtube.mp4"
            and audio.get('forbid_tts') is True and audio.get('preserve_timing') is True,
            'STORY_REWORK_AUDIO_BINDING_REQUIRED')
        plan=directive.get('replacement_plan') or {}
        require([(s.get('id'),s.get('spoken'),s.get('caption')) for s in plan.get('scenes',[])]
            ==[(s['id'],s['spoken'],s['caption']) for s in original['scenes']],
            'STORY_REWORK_AUDIO_SCRIPT_CHANGED')
        task.update(scope='scenes_only',audio_reuse=deepcopy(audio),
            preserve=['topic','sources','claims','script','voice','audio','captions','timing'],
            replace=['visuals','scene_direction','final_export'])
    policy=profile.get('media_cost_policy') or directive.get('media_cost_policy') or {}
    if policy.get('additional_cost_budget_eur')==0:
        task['media_cost_policy']=deepcopy(policy)
        sourcing=directive.get('free_sourcing') or {}
        if (sourcing.get('request_id')==request['request_id']
                and sourcing.get('source_context_sha256')==request['source_context_sha256']
                and sourcing.get('source_run_id')==pointer['golden_path_run_id']):
            task['free_sourcing']=deepcopy(sourcing)
        if not directive.get('visual_rework_bundle'):
            state='FREE_MEDIA_REVIEW' if task.get('free_sourcing',{}).get('state')=='CANDIDATES_READY' else 'FREE_MEDIA_SOURCING'
            return {**task,'state':state,'next_action':'VERIFY_FREE_STOCK_SCENES','user_action_required':False},None
    external=directive.get('external_blocker') or {}
    if (external.get('schema')=='tayvoriq-media-provider-blocker-v1'
            and external.get('code')=='VIDEO_PROVIDER_AUTH_REQUIRED'
            and policy.get('additional_cost_budget_eur')!=0
            and external.get('detail') and external.get('required_action') and external.get('observed_at')):
        return {**task,'state':'PROVIDER_AUTH_REQUIRED','external_blocker':deepcopy(external),
            'next_action':'RECONNECT_VIDEO_PROVIDER','user_action_required':True},None
    scoped=dict(rework_scope=task.get('scope'),media_cost_policy=policy,audio_reuse=audio,
        visual_rework_bundle=directive.get('visual_rework_bundle'),scene_rework_route=directive.get('scene_rework_route'),
        original_source_context_sha256=request['source_context_sha256'],
        source_context={'story_plan':directive.get('replacement_plan')},
        story_plan_sha256=digest(directive.get('replacement_plan')))
    free_route=verified_free_rework_route(scoped)
    capabilities=profile.get('rework_capabilities') or {}
    if free_route:
        profile={**profile,**free_route,'rework_on_rejection':True}
        capabilities={**dict.fromkeys(QUALITY,True),'preserve_existing_audio':True}
    if (profile.get('rework_on_rejection') is not True or profile.get('enabled') is not True or profile.get('contract_tests_passed') is not True
            or audio and capabilities.get('preserve_existing_audio') is not True
            or not all(capabilities.get(key) is True for key in QUALITY)):
        return {**task,'state':'IMPLEMENTATION_REQUIRED','next_action':'VERIFY_REALISTIC_MOTION_PRODUCTION_ROUTE'},None
    plan=directive.get('replacement_plan')
    if not isinstance(plan,dict):
        return {**task,'state':'SCENE_PLAN_REQUIRED','next_action':'PREPARE_FEEDBACK_BOUND_SCENES'},None
    original=request['source_context']['story_plan']
    require(all(plan.get(key)==original.get(key) for key in ('title','question','episode_id','sources','claims')),
            'STORY_REWORK_SOURCE_OR_TOPIC_CHANGED')
    validate_plan(plan)
    require(all(scene.get('visual_requirements')==QUALITY for scene in plan['scenes']),
            'STORY_REWORK_VISUAL_CONTRACT_REQUIRED')
    action='rework-'+str(pointer['golden_path_run_id'])+'-'+digest([decision['decision_id'],plan])[:12]
    actor={'user_chat':'chat_direct_user_authorization','control_center':'control_center',
           'telegram_callback':'telegram_callback','telegram_legacy_review_rejection':'telegram_callback'}.get(decision.get('decided_via'))
    require(actor is not None,'STORY_REWORK_DECISION_ORIGIN_INVALID')
    child=make_request(plan,action_id=action,actor=actor,telegram_message_id=decision['telegram_message_id'],
                       approved_at=decision.get('followup_requested_at') or decision['decided_at'])
    child.update(rework_of_request_id=request['request_id'],rejected_review_id=pointer['golden_path_run_id'],
        rework_decision_id=decision['decision_id'],rework_feedback=decision['rejection_reason'],
        original_source_context_sha256=request['source_context_sha256'],visual_acceptance_criteria=QUALITY)
    if task.get('scope')=='scenes_only':
        child.update(rework_scope='scenes_only',audio_reuse=deepcopy(audio),
                     rework_preserve=task['preserve'],rework_replace=task['replace'])
    if free_route:
        child.update(media_cost_policy=deepcopy(policy),visual_rework_bundle=deepcopy(directive['visual_rework_bundle']),
            scene_rework_route=deepcopy(directive['scene_rework_route']),active_story_implementation_sha=free_route['implementation_sha'])
    return {**task,'state':'READY','replacement_request_id':child['request_id']},child
