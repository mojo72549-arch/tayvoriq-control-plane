"""Serialize explicit story starts and resume the same bound request after worker failure."""
from __future__ import annotations

import argparse
import base64
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import time

from tayvoriq_story_profile import PROFILE, make_request, require, validate_request, verified_series_pilot

REPO = "mojo72549-arch/tayvoriq-control-plane"
POINTER = Path(".github/state/tayvoriq-active-production-request.json")
WORKFLOW = "tayvoriq-contabo-controller.yml"


def read(path):
    return json.loads(path.read_text()) if path.is_file() else {}


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def push_payload(before, after):
    for revision in (before, after):
        require(re.fullmatch(r"[0-9a-f]{40}", revision) and revision != "0" * 40,
                "STORY_PUSH_REVISION_INVALID")
    # Checkout follows main for writes. Read the approval from the exact push,
    # which may have arrived before a newer commit or into a shallow checkout.
    subprocess.run(["git", "fetch", "--no-tags", "--depth=1", "origin", before, after], check=True)
    trigger = ".github/run-now/tayvoriq-story-start.json"
    changed = subprocess.check_output([
        "git", "diff", "--no-renames", "--diff-filter=AM", "--name-only", before, after, "--",
        trigger, ":(glob)state/story-intents/*.json",
    ], text=True).splitlines()
    require(len(changed) <= 1, "STORY_ONE_APPROVAL_PER_CHANGE_REQUIRED")
    if not changed:
        return None
    return json.loads(subprocess.check_output(["git", "show", f"{after}:{changed[0]}"], text=True))


def api(path, *, private=False):
    env = dict(os.environ)
    if private:
        env["GH_TOKEN"] = os.environ["STUDIO_READ_TOKEN"]
    response = subprocess.run(["gh", "api", path], check=True, text=True, capture_output=True, env=env, timeout=25)
    return json.loads(response.stdout)


def worker_finished(pointer):
    worker = int(pointer['execution_run_id'])
    controller = int(pointer['golden_path_run_id'])
    try:
        return api(f'repos/mojo72549-arch/shorts-agent-studio/actions/runs/{worker}', private=True)['status'] == 'completed'
    except subprocess.CalledProcessError:
        # The existing private token can read terminal worker receipts even when
        # its scope does not include the separate Actions run endpoint.
        metadata = api(f'repos/mojo72549-arch/shorts-agent-studio/contents/.automation/contabo-workers/{controller}.json', private=True)
        receipt = json.loads(base64.b64decode(metadata['content']))
        return (receipt.get('schema') == 'tayvoriq-contabo-worker-v1'
                and receipt.get('status') in {'FAILED', 'SUCCEEDED'}
                and receipt.get('worker_run_id') == worker
                and receipt.get('controller_run_id') == controller
                and receipt.get('request_id') == pointer['request_id']
                and receipt.get('source_context_sha256') == pointer['source_context_sha256'])


def checkpoint_score(request, pointer, progress):
    """Count only completed scene transitions from this exact private worker."""
    if (progress.get('schema') != 'tayvoriq-production-progress-v1'
            or progress.get('production_profile') != PROFILE
            or progress.get('request_id') != request['request_id']
            or progress.get('source_context_sha256') != request['source_context_sha256']
            or progress.get('run_id') != pointer['golden_path_run_id']
            or progress.get('worker_run_id') != pointer.get('execution_run_id')):
        return 0
    scene_count = len(validate_request(request)['scenes'])
    current = progress.get('current') or {}
    phase, scene = current.get('phase'), current.get('scene')
    if phase in {'voice', 'repair'} and type(scene) is int and 1 <= scene <= scene_count:
        return scene - 1
    completed = set(progress.get('completed_phases') or [])
    if 'voice' in completed and phase in {'visuals', 'render', 'quality'}:
        return scene_count * (2 if phase == 'quality' and 'render' in completed else 1)
    return 0


def advanced_checkpoint(request, pointer):
    try:
        run = pointer['golden_path_run_id']
        metadata = api(f'repos/mojo72549-arch/shorts-agent-studio/contents/run-status/live/{run}-1.json', private=True)
        return checkpoint_score(request, pointer, json.loads(base64.b64decode(metadata['content'])))
    except (subprocess.CalledProcessError, KeyError, ValueError):
        return 0


def verified_codefix_version(request, config, receipt):
    """A changed pin receives a bounded resume only after the real offline quality run."""
    sha = config.get('implementation_sha')
    used = {row.get('implementation_sha') for row in request.get('story_dispatches', [])}
    used.add(request.get('active_story_implementation_sha'))
    used.add(request.get('codefix_recovery',{}).get('replay_implementation_sha'))
    used.update(row.get('implementation_sha') for row in request.get('technical_repairs', []))
    known = {value for value in used if isinstance(value,str) and re.fullmatch('[a-f0-9]{40}',value)}
    if (config.get('profile') != PROFILE or config.get('enabled') is not True
            or config.get('contract_tests_passed') is not True
            or not isinstance(sha,str) or not re.fullmatch('[a-f0-9]{40}',sha)
            or not known or sha in used or len(request.get('story_codefix_resumes', [])) >= 2
            or receipt.get('state') != 'TAYVORIQ_QUALITY_GATES_PASSED'
            or receipt.get('tested_sha') != sha
            or not str(receipt.get('run_id','')).isdigit()
            or int(receipt.get('run_id',0)) <= 0):
        return None
    for key in ('compile_passed','editorial_selftests_passed','all_tayvoriq_tests_passed','diff_gate_passed'):
        if receipt.get(key) is not True:
            return None
    return sha


def available_codefix(request):
    config = read(Path('config/tayvoriq-story-profile.json'))
    ref = config.get('verification_receipt_ref','')
    if not isinstance(ref,str) or not re.fullmatch('[a-f0-9]{40}',ref):
        return None
    sha=config.get('implementation_sha','')
    if not isinstance(sha,str) or not re.fullmatch('[a-f0-9]{40}',sha):
        return None
    path=config.get('verification_receipt_path','.automation/tayvoriq-quality-status.json')
    if path not in {'.automation/tayvoriq-quality-status.json','.automation/story-verifications/'+sha+'.json'}:
        return None
    try:
        metadata = api('repos/mojo72549-arch/shorts-agent-studio/contents/'+path+'?ref='+ref,private=True)
        receipt = json.loads(base64.b64decode(metadata['content']))
        sha = verified_codefix_version(request, config, receipt)
        return {'implementation_sha':sha,'verification_run_id':int(receipt['run_id']),
                'verification_receipt_ref':ref} if sha else None
    except (subprocess.SubprocessError,OSError,ValueError,KeyError):
        return None


def next_watch_slot(now):
    current = datetime.fromisoformat(now.replace('Z','+00:00'))
    following = current.replace(second=0,microsecond=0) + timedelta(minutes=5-current.minute%5)
    return following.isoformat(timespec='seconds').replace('+00:00','Z')


def commit(paths, message):
    subprocess.run(["git", "add", *map(str, paths)], check=True)
    if subprocess.run(["git", "diff", "--cached", "--quiet"]).returncode == 0:
        return
    subprocess.run(["git", "commit", "-m", message], check=True, stdout=subprocess.DEVNULL)
    # Fast-forward push is the compare-and-swap for the entire request and pointer.
    subprocess.run(["git", "push", "origin", "HEAD:main"], check=True, stdout=subprocess.DEVNULL)


def bind_dispatch(request, path, pointer, now):
    existing = api(f"repos/{REPO}/actions/runs?per_page=50")
    expected = "TAYVORIQ Contabo " + request["request_id"]
    history = request.get("story_dispatches", [])
    admitted = {r["run_id"] for r in history}
    pending_at = request.get("story_pending_at", now)
    matches = [r for r in existing["workflow_runs"] if r["display_title"] == expected
               and r["path"] == ".github/workflows/" + WORKFLOW
               and r["id"] not in admitted and r["created_at"] >= pending_at]
    if not matches:
        require(not request.get("story_dispatch_submitted_at"), "STORY_DISPATCH_ACK_REQUIRED")
        request["story_dispatch_submitted_at"] = now
        write(path, request)
        commit([path], "Reserve one story controller submission")
        subprocess.run(["gh", "workflow", "run", WORKFLOW, "--repo", REPO,
                        "--ref", "main", "-f", "source_request_id=" + request["request_id"]], check=True)
        for _ in range(18):
            rows = api(f"repos/{REPO}/actions/runs?per_page=30")["workflow_runs"]
            matches = [r for r in rows if r["display_title"] == expected and r["id"] not in admitted
                       and r["created_at"] >= pending_at]
            if matches:
                break
            time.sleep(2)
    require(len(matches) == 1, "STORY_DISPATCH_ACK_REQUIRED")
    run_id = matches[0]["id"]
    from tayvoriq_review_rework import verified_free_rework_route
    scoped=verified_free_rework_route(request)
    implementation=(scoped or read(Path('config/tayvoriq-story-profile.json')))['implementation_sha']
    request.update(status="DISPATCHED", golden_path_run_id=run_id, story_pending_at=None, story_dispatch_submitted_at=None,
                   active_story_implementation_sha=implementation,
                   story_dispatches=history + [{"run_id": run_id, "accepted_at": now,"implementation_sha":implementation}])
    request.setdefault("state_history", []).append({"state": "DISPATCHED", "at": now, "actor": "story-dispatcher"})
    pointer.update(state="ACTIVE", golden_path_run_id=run_id, execution_run_id=None)
    write(path, request)
    write(POINTER, pointer)
    commit([path, POINTER], "Bind the accepted story controller " + str(run_id))


def start(payload, *, scheduled=False):
    from tayvoriq_autonomous_editorial import ACTOR, plan_day
    if payload.get("requested_via")==ACTOR:
        require(scheduled, "STORY_SCHEDULE_INTERNAL_ENTRY_REQUIRED")
        _, expected=plan_day(Path("."),datetime.now(timezone.utc))
        require(payload==expected, "STORY_SCHEDULE_ADMISSION_CHANGED")
    action = payload.get("action_id", "")
    episode = payload.get("episode_id", "")
    require(re.fullmatch(r"[A-Za-z0-9_-]{8,64}", action) and re.fullmatch(r"[a-z0-9-]{3,60}", episode),
            "STORY_START_INPUT_INVALID")
    now = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    path = Path("requests/story-" + action + ".json")
    request = read(path)
    pointer = read(POINTER)
    if request:
        validate_request(request)
        if request.get("story_dispatches") or request.get("production_completion"):
            print("STORY_REQUEST_ALREADY_ACCEPTED")
            return
        require(pointer.get("request_id") == request["request_id"], "STORY_PENDING_OWNER_CHANGED")
        # An ambiguous dispatch is reconciled by the watchdog using the saved intent.
        print("STORY_DISPATCH_CONFIRMATION_PENDING")
        return
    plan = read(Path("config/story-episodes") / (episode + ".json"))
    from tayvoriq_story_series_progress import require_next_story
    require_next_story(plan)
    request = make_request(plan, action_id=action, actor=payload.get("requested_via"),
                           approved_at=now, telegram_message_id=payload.get("telegram_message_id"),
                           scheduled_editorial=payload.get("scheduled_editorial") if scheduled else None)
    if request.get('series_pilot_route'):
        verified_series_pilot(request)
    else:
        require(read(Path('config/tayvoriq-story-profile.json')).get('enabled') is True,
                'STORY_PROFILE_PAUSED')
    prior = pointer.get("golden_path_run_id")
    suspended = []
    if scheduled:
        from tayvoriq_autonomous_editorial import prior_complete
        from tayvoriq_video_archive import build
        require(prior_complete(pointer,build(Path("."))["records"]), "STORY_SCHEDULE_PREVIOUS_REVIEW_OPEN")
    if pointer.get("state") == "ACTIVE" and prior:
        run = api(f"repos/{REPO}/actions/runs/{int(prior)}")
        require(run["status"] == "completed", "STORY_EXISTING_PRODUCTION_ACTIVE")
        worker = pointer.get("execution_run_id")
        if worker:
            require(worker_finished(pointer), "STORY_EXISTING_WORKER_ACTIVE")
        archive = Path("run-status/suspended-requests") / (pointer["request_id"] + "-" + str(prior) + ".json")
        write(archive, {"pointer": pointer, "state": "SUSPENDED_FOR_EXPLICIT_STORY_START", "at": now,
                        "replacement_request_id": request["request_id"], "approval_key": request["approval_key"]})
        suspended.append(archive)
    request["story_pending_at"] = now
    pointer = {"schema": "tayvoriq-active-production-request-v1", "state": "ACTIVE",
               **{k: request[k] for k in ("request_id", "selection_id", "approval_key", "approved_at",
                                           "contract_sha256", "source_context_sha256")},
               "golden_path_run_id": 0, "recovery_generation": 0, "production_profile": PROFILE,
               "execution_backend": "contabo_private_runner", "execution_repository": "mojo72549-arch/shorts-agent-studio",
               "allow_recovery": False, "allow_publish": False, "allow_notifications": True,
               "reason": "story-controller-dispatch-pending", "updated_at": now}
    write(path, request)
    write(POINTER, pointer)
    commit([path, POINTER, *suspended], "Save the explicit story approval and dispatch intent")
    bind_dispatch(request, path, pointer, now)


def resume_rejected_story(pointer):
    from tayvoriq_review_rework import replacement
    if pointer.get('state')!='COMPLETED' or pointer.get('production_profile')!=PROFILE:
        return False
    run=pointer.get('golden_path_run_id')
    parent=read(Path('requests')/(pointer['request_id']+'.json'))
    decision=read(Path('.automation/tayvoriq-artifact-decisions')/(str(run)+'.json'))
    profile=read(Path('config/tayvoriq-story-profile.json'))
    if (decision.get('rejection_reason_code')!='voice'
            and (profile.get('media_cost_policy') or {}).get('additional_cost_budget_eur')==0):
        try:
            sourcing=read(Path('.automation/free-scene-search')/(str(run)+'.json'))
            if not sourcing:
                metadata=api('repos/mojo72549-arch/shorts-agent-studio/contents/.automation/free-scene-search/'+str(run)+'.json?ref=main',private=True)
                sourcing=json.loads(base64.b64decode(metadata['content']))
            if (sourcing.get('schema')=='tayvoriq-free-scene-search-v1' and sourcing.get('request_id')==parent['request_id']
                    and sourcing.get('source_context_sha256')==parent['source_context_sha256'] and sourcing.get('source_run_id')==run
                    and sourcing.get('provider')=='pexels' and sourcing.get('additional_cost_budget_eur')==0):
                compact={key:sourcing.get(key) for key in ('schema','request_id','source_context_sha256','source_run_id','search_run_id','state','started_at','completed_at','failure_code')}
                compact['candidate_count']=sum(len(s.get('candidates',[])) for s in sourcing.get('scenes',[]))
                compact['scenes_with_candidates']=sum(bool(s.get('candidates')) for s in sourcing.get('scenes',[]))
                decision.setdefault('rework',{})['free_sourcing']=compact
        except (subprocess.SubprocessError,OSError,ValueError,KeyError):
            pass
    task,child=replacement(pointer,parent,decision,profile)
    if not task:
        return False
    ledger=Path('state/story-rework')/(str(run)+'.json')
    if child is None:
        if read(ledger)!=task:
            write(ledger,task)
            from tayvoriq_review_rework import quality_rework
            decision['rework']=quality_rework(decision,parent)
            decision['rework']['execution']=task
            decision['rework']['next_action']=(decision['rework']['next_action']
                if task.get('scope')=='voice_only' else task['external_blocker']['required_action']
                if task['state']=='PROVIDER_AUTH_REQUIRED' else 'Kostenlose passende Pexels-Bewegtbilder prüfen und mit dem vorhandenen Ton zusammensetzen.'
                if task['state'] in {'FREE_MEDIA_SOURCING','FREE_MEDIA_REVIEW'} else 'TAYVORIQ muss den verifizierten Produktionsweg für realitätsnahe, bewegte Szenen bereitstellen.'
                if task['state']=='IMPLEMENTATION_REQUIRED' else 'TAYVORIQ bereitet den an deine Kritikpunkte gebundenen Szenenplan vor.')
            decision_path=Path('.automation/tayvoriq-artifact-decisions')/(str(run)+'.json')
            write(decision_path,decision)
            commit([ledger,decision_path],'Record the feedback-bound story rework requirement')
        return True
    path=Path('requests')/(child['request_id']+'.json')
    require(not path.exists(),'STORY_REWORK_ALREADY_RESERVED')
    require(worker_finished(pointer),'STORY_REWORK_ORIGINAL_WORKER_ACTIVE')
    now=datetime.now(timezone.utc).isoformat(timespec='seconds').replace('+00:00','Z')
    child['story_pending_at']=now
    new_pointer={**pointer,**{key:child[key] for key in ('request_id','selection_id','approval_key',
        'approved_at','contract_sha256','source_context_sha256')},'state':'ACTIVE','golden_path_run_id':0,
        'execution_run_id':None,'recovery_generation':0,'reason':'feedback-bound-story-rework','updated_at':now}
    for key in ('completed_at',):new_pointer.pop(key,None)
    write(path,child);write(POINTER,new_pointer);write(ledger,task)
    commit([path,POINTER,ledger],'Reserve one feedback-bound story replacement')
    bind_dispatch(child,path,new_pointer,now)
    return True


def watch():
    pointer = read(POINTER)
    if resume_rejected_story(pointer):
        return
    rid = str(pointer.get("request_id", ""))
    if pointer.get("production_profile") != PROFILE or pointer.get("state") != "ACTIVE":
        # Durable UI/Telegram approvals survive an interrupted start workflow.
        for intent in sorted(Path('state/story-intents').glob('*.json')):
            payload = read(intent)
            action = str(payload.get('action_id', ''))
            if re.fullmatch(r'[A-Za-z0-9_-]{8,64}', action) and not Path('requests/story-'+action+'.json').is_file():
                if pointer.get('state') == 'ACTIVE' and pointer.get('golden_path_run_id'):
                    active = api(f"repos/{REPO}/actions/runs/{int(pointer['golden_path_run_id'])}")
                    if active['status'] != 'completed':
                        return
                start(payload)
                return
        return
    require(re.fullmatch(r"story-[A-Za-z0-9_-]{8,64}", rid), "STORY_WATCH_ID_INVALID")
    path = Path("requests") / (rid + ".json")
    request = read(path)
    validate_request(request)
    now = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    hold=request.get('story_export_repair_hold') or {}
    if hold.get('implementation_sha')==request.get('active_story_implementation_sha') and hold.get('failure_code')=='STORY_MASTER_TRANSPORT_BUDGET_EXCEEDED':
        ledger=Path('state/story-recovery')/(rid+'.json')
        write(ledger,dict(request_id=rid,state='VERIFIED_EXPORT_FIX_REQUIRED',checked_at=now,
            source_context_sha256=request['source_context_sha256'],failed_controller_run_id=hold['controller_run_id'],
            owner='TAYVORIQ production',next_action='VERIFY_EXPORT_ONLY_CODEFIX',next_scheduled_check_at=next_watch_slot(now)))
        commit([ledger],'Retain the checked scenes while waiting for the targeted export fix')
        return
    run_id = pointer.get("golden_path_run_id")
    if not run_id or request.get("story_dispatch_submitted_at"):
        if not request.get('story_dispatch_submitted_at'):
            bind_dispatch(request, path, pointer, now)
            return
        # A prior submit might have reached GitHub. Observe before another dispatch.
        rows = api(f"repos/{REPO}/actions/runs?per_page=50")["workflow_runs"]
        matches = [r for r in rows if r["display_title"] == "TAYVORIQ Contabo " + rid
                   and r["created_at"] >= request["story_pending_at"]
                   and r["id"] not in {row["run_id"] for row in request.get("story_dispatches", [])}]
        if len(matches) != 1:
            write(Path("state/story-recovery") / (rid + ".json"), {"state": "DISPATCH_UNCONFIRMED",
                  "request_id": rid, "owner": "TAYVORIQ production", "checked_at": now,
                  "decision_required": "VERIFY_STORY_DISPATCH_RECEIPT"})
            commit([Path("state/story-recovery") / (rid + ".json")], "Record the unresolved story dispatch")
            return
        request["story_dispatches"] = request.get("story_dispatches", []) + [{"run_id": matches[0]["id"], "accepted_at": now}]
        request.update(story_pending_at=None, story_dispatch_submitted_at=None)
        request["golden_path_run_id"] = pointer["golden_path_run_id"] = matches[0]["id"]
        write(path, request);write(POINTER, pointer)
        commit([path, POINTER], "Recover the accepted story dispatch receipt")
        return
    run = api(f"repos/{REPO}/actions/runs/{run_id}")
    if os.environ.get('SIGNAL_RUN_ID') == str(run_id):
        for poll in range(10):
            if run['status'] == 'completed':
                break
            time.sleep(3)
            run = api(f"repos/{REPO}/actions/runs/{run_id}")
    if run["status"] != "completed" or run.get("conclusion") == "success":
        return
    worker = pointer.get("execution_run_id")
    if worker and not worker_finished(pointer):
        return
    history = request.get("story_dispatches", [])
    ledger = Path("state/story-recovery") / (rid + ".json")
    score = advanced_checkpoint(request, pointer) if len(history) >= 3 else 0
    checkpoint_resume = (len(history) < 5 and score > request.get('story_last_resume_checkpoint_score', 0))
    codefix = available_codefix(request) if len(history) >= 3 and not checkpoint_resume else None
    if len(history) >= 3 and not checkpoint_resume and not codefix:
        write(ledger, {"request_id": rid, "state": "BLOCKED", "checked_at": now,
                       "owner": "TAYVORIQ Story Watchdog", "decision_required": "VERIFY_STORY_FAILURE_AND_CHECKPOINT",
                       "next_action":"OBSERVE_VERIFIED_CODEFIX_OR_PROVIDER_RECOVERY",
                       "next_scheduled_check_at":next_watch_slot(now),
                       "schedule_workflow":".github/workflows/tayvoriq-story-watchdog.yml",
                       "schedule_is_execution_ack":False,
                       "source_context_sha256":request['source_context_sha256'],
                       "failed_controller_run_id": run_id, "attempts": len(history)})
        commit([ledger], "Record exhausted story routes with the last verified run")
        return
    request["story_pending_at"] = now
    if checkpoint_resume:
        request['story_last_resume_checkpoint_score'] = score
    if codefix:
        request.setdefault('story_codefix_resumes',[]).append({**codefix,'requested_at':now,
            'failed_controller_run_id':run_id,'source_context_sha256':request['source_context_sha256']})
    write(path, request)
    write(ledger, {"request_id": rid, "state": "RECOVERY_REQUESTED", "checked_at": now,
                   "failed_controller_run_id": run_id, "next_action": "RESUME_VERIFIED_STORY_CHECKPOINT",
                   "checkpoint_score": score, "additional_attempt_requires_new_checkpoint": len(history) >= 3 and not codefix,
                   "verified_codefix":codefix,
                   "source_context_sha256": request['source_context_sha256']})
    commit([path, ledger], "Persist the bounded story continuation decision")
    bind_dispatch(request, path, pointer, now)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("operation", choices=("start", "watch", "scheduled"))
    args = parser.parse_args()
    if args.operation == "watch":
        watch()
    elif args.operation == "scheduled":
        from tayvoriq_autonomous_editorial import plan_day, STATE
        state,payload=plan_day(Path("."),datetime.now(timezone.utc))
        write(Path(STATE),state)
        commit([Path(STATE)],"Record autonomous editorial readiness (not a production receipt)")
        if payload:
            start(payload,scheduled=True)
    else:
        event = read(Path(os.environ["GITHUB_EVENT_PATH"]))
        payload = event.get("client_payload") or event.get("inputs")
        if os.environ.get("GITHUB_EVENT_NAME") == "push":
            payload = push_payload(event["before"], os.environ["GITHUB_SHA"])
            if payload is None:
                print("STORY_PUSH_NO_APPROVAL_CHANGED")
                raise SystemExit(0)
        start(payload or {})
