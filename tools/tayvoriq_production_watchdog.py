"""Observe one bound producer independently of Ollama and the dashboard polling loop."""
import base64
from datetime import datetime, timedelta, timezone
import hashlib
import json
from math import ceil
import os
from pathlib import Path
import subprocess
from zoneinfo import ZoneInfo

from tayvoriq_contabo_observation import STUDIO
from tayvoriq_native_voice_diagnostic_job import next_tick

PHASES = {"preflight", "script", "scenes", "voice", "visuals", "captions", "render", "quality", "repair"}
NAMES = {"preflight":"Vorbereitung","script":"Sprechertext","scenes":"Szenenplan","voice":"Sprecheraufnahme",
         "visuals":"Bilder","captions":"Untertitel","render":"Render","quality":"Qualitätsprüfung",
         "repair":"Reparatur","dispatch":"Worker-Übernahme"}
STEP_INCIDENTS = {"PHASE_FAILURE_REPORTED", "PHASE_STATUS_CONTRADICTION", "PHASE_HANDOFF_STALLED", "JOURNAL_BINDING_MISMATCH"}


def moment(stamp):
    try:
        value = datetime.fromisoformat(stamp.replace("Z","+00:00"))
        return value if value.tzinfo else None
    except (AttributeError,TypeError,ValueError):
        return None


def limits_from_history(files):
    samples = {}
    for path in files:
        try:
            journal=json.loads(path.read_bytes())
        except (OSError,ValueError):
            continue
        if journal.get("schema")!="tayvoriq-production-progress-v1":
            continue
        starts={}
        for event in journal.get("events") or []:
            phase=event.get("phase")
            key=(phase,event.get("call_id"),event.get("platform"))
            at=moment(event.get("at"))
            if not key[1] or phase not in PHASES or not at:
                continue
            if event.get("status")=="started":
                starts[key]=at
            if event.get("status")=="completed" and key in starts:
                seconds=(at-starts.pop(key)).total_seconds()
                if 0<seconds<=7200:
                    samples.setdefault(phase,[]).append(seconds)
    return {phase:{"samples":len(values),"p95_seconds":ceil(sorted(values)[ceil(.95*len(values))-1])}
            for phase,values in samples.items() if len(values)>=3}


def phase_incident(current, events, now):
    started_at = moment(current.get("at"))
    if current.get("status") == "failed" and started_at and started_at <= now:
        return "PHASE_FAILURE_REPORTED", started_at, current.get("phase")
    if current.get("status") == "started" and started_at and current.get("call_id"):
        conflicts = [event for event in events if event.get("call_id") == current["call_id"]
                     and event.get("phase") == current.get("phase") and event.get("platform") == current.get("platform")
                     and event.get("status") in {"completed", "failed"}
                     and (at := moment(event.get("at"))) and started_at <= at <= now]
        if conflicts:
            return "PHASE_STATUS_CONTRADICTION", started_at, current.get("phase")
    if not current:
        finished = [(at, event.get("phase")) for event in events if event.get("status") == "completed"
                    and (at := moment(event.get("at"))) and at <= now]
        if finished:
            latest, phase = max(finished,key=lambda item:item[0])
            if now - latest >= timedelta(minutes=5):
                return "PHASE_HANDOFF_STALLED", latest, phase
    return None


def assess(pointer, run, receipt, journal, history, now):
    ctrl=pointer["golden_path_run_id"]
    worker=pointer.get("execution_run_id")
    if (run.get("id")!=ctrl or run.get("status") not in {"in_progress","queued","requested","waiting","pending"}
            or pointer.get("state")!="ACTIVE" or pointer.get("execution_backend")!="contabo_private_runner"):
        return None
    binding={k:pointer[k] for k in ("request_id","source_context_sha256")}
    accepted=(isinstance(worker,int) and receipt.get("schema")=="tayvoriq-contabo-worker-v1"
              and receipt.get("status")=="RUNNING" and receipt.get("controller_run_id")==ctrl
              and receipt.get("worker_run_id")==worker and all(receipt.get(k)==v for k,v in binding.items()))
    bound=(accepted and journal.get("schema")=="tayvoriq-production-progress-v1" and journal.get("run_id")==ctrl
           and journal.get("run_attempt")==1 and all(journal.get(k)==v for k,v in binding.items()))
    current=(journal.get("current") or {}) if bound else {}
    phase=current.get("phase") if current.get("phase") in PHASES else "dispatch"
    slot=moment(current.get("at")) or moment(run.get("run_started_at") or run.get("created_at")) or now
    heartbeat=moment(journal.get("observed_at")) if bound else None
    events=(journal.get("events") or []) if bound else []
    completions=[(moment(event.get("at")),event.get("phase")) for event in events
                 if event.get("status")=="completed"]
    valid=sorted(at for at,_ in completions if at and at<=now)
    stats=history.get(phase,{})
    # The producer writes every 30 s. Three missed writes trigger a direct private read.
    # A historical overrun with a fresh heartbeat prompts diagnosis; the declared process limit is hard.
    process=current.get("timeout_seconds")
    declared=type(process) is int and 0<process<=7200
    seconds=process if declared else max(90,ceil(1.5*stats["p95_seconds"])) if stats else None
    if phase=="dispatch" and seconds is None:
        seconds=300
    deadline=slot+timedelta(seconds=seconds) if seconds else None
    beat_due=heartbeat+timedelta(seconds=90) if heartbeat else slot+timedelta(minutes=5)
    state="RUNNING";reason="PRODUCER_HEARTBEAT_CONFIRMED"
    if not accepted or not heartbeat or heartbeat>now or current.get("status")!="started":
        state,reason="WAITING","PRODUCER_HANDOFF_AWAITED"
    if now>=beat_due or (heartbeat and heartbeat>now):
        state,reason="BLOCKED","PRODUCER_HEARTBEAT_MISSING"
    elif deadline and now>=deadline and current.get("status")=="started":
        state,reason="BLOCKED" if declared else "RUNNING","PHASE_PROCESS_LIMIT" if declared else "PHASE_SLOW_WITH_HEARTBEAT"
    incident = phase_incident(current,events,now)
    if accepted and journal.get("schema")=="tayvoriq-production-progress-v1" and not bound:
        incident = "JOURNAL_BINDING_MISMATCH", slot, "dispatch"
    if incident:
        reason, slot, reported_phase = incident
        phase = reported_phase if reported_phase in PHASES else "dispatch"
        state = "BLOCKED"
        deadline = None
    next_at=min([datetime.fromisoformat(next_tick(now))]+[d for d in (deadline,beat_due) if d and d>now])
    return {**binding,"controller_run_id":ctrl,"worker_run_id":worker,"owner":"tayvoriq-agent-orchestrator-v2",
            "phase":phase,"state":state,"reason":reason,"last_polled_at":now.isoformat(),
            "worker_heartbeat_at":heartbeat.isoformat() if heartbeat else None,
            "last_progress_at":valid[-1].isoformat() if valid else None,
            "next_check_at":next_at.isoformat(),"phase_deadline_at":deadline.isoformat() if deadline else None,
            "phase_started_at":slot.isoformat(),"history":stats,"process_limit_seconds":process if declared else None,
            "deadline_basis":"declared" if declared else "measured_p95" if stats else "handoff" if phase=="dispatch" else "heartbeat"}


def private_facts(pointer, token):
    if not token:
        return {},{},{}
    def get(path, content=False):
        proc=subprocess.run(["gh","api","repos/"+STUDIO+"/"+path],env={**os.environ,"GH_TOKEN":token},
            stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=12)
        if proc.returncode:
            return {}
        raw=json.loads(proc.stdout)
        return json.loads(base64.b64decode(raw["content"])) if content else raw
    rid=pointer["golden_path_run_id"]
    try:
        receipt=get(f"contents/.automation/contabo-workers/{rid}.json",True)
        if not pointer.get("execution_run_id") or receipt.get("worker_run_id")!=pointer["execution_run_id"]:
            return receipt,{},{}
        worker=get("actions/runs/"+str(receipt["worker_run_id"]))
        if worker.get("id")!=receipt["worker_run_id"] or worker.get("path","").split("@")[0]!=".github/workflows/tayvoriq-contabo-produce.yml":
            return {},{},{}
        journal=get(f"contents/run-status/live/{rid}-1.json",True)
        return receipt,journal,worker
    except (subprocess.TimeoutExpired,OSError,KeyError,TypeError,ValueError):
        return {},{},{}


def repair_final_receipt(pointer,worker,receipt,token):
    from urllib.error import HTTPError
    from tayvoriq_contabo_observation import CONTROL, api, mirror
    run=pointer["golden_path_run_id"]
    if receipt.get("status") in {"FAILED","SUCCEEDED"}:
        mirror(f"run-status/contabo/{run}.json",receipt,os.environ["GH_TOKEN"])
        return "TERMINAL_RECEIPT_MIRRORED"
    env={**os.environ,"GH_TOKEN":token}
    base="repos/"+STUDIO+"/actions/"
    jobs=subprocess.run(["gh","api",base+"runs/"+str(worker["id"])+"/jobs?per_page=100"],
                        capture_output=True,env=env,timeout=12)
    if jobs.returncode:
        return "FINISH_JOB_EVIDENCE_UNAVAILABLE"
    items=json.loads(jobs.stdout).get("jobs",[])
    finish=[j for j in items if j.get("name")=="finish" and j.get("run_id")==worker["id"]
            and j.get("status")=="completed" and j.get("conclusion") in {"failure","cancelled","timed_out"}]
    if len(finish)!=1:
        return "VERIFIED_FINALIZER_REQUIRED"
    key=hashlib.sha256((pointer["request_id"]+"/"+pointer["source_context_sha256"]+"/finish-only").encode()).hexdigest()
    path=f"run-status/contabo/dispatch-claims/{key}.json"
    claim={"operation":"RETRY_PRIVATE_FINISH_ONLY","decision_key":key,"request_id":pointer["request_id"],
           "controller_run_id":run,"worker_run_id":worker["id"],"job_id":finish[0]["id"]}
    public=os.environ["GH_TOKEN"]
    try:
        api(CONTROL,path,public,{"message":"Reserve one original finalizer retry","branch":"main",
            "content":base64.b64encode(json.dumps(claim).encode()).decode()})
    except HTTPError as error:
        if error.code not in {409,422}:
            raise
        return "FINALIZER_ROUTE_ALREADY_RESERVED"
    response=subprocess.run(["gh","api","--method","POST",base+"jobs/"+str(finish[0]["id"])+"/rerun"],
                            capture_output=True,env=env,timeout=12)
    return "FINALIZER_RETRY_REQUESTED" if response.returncode==0 else "FINALIZER_RETRY_UNCONFIRMED"


def reconcile(result,pointer,run,receipt,journal,now=None,inspect=private_facts,history=None,restore=repair_final_receipt,previous=None):
    now=now or datetime.now(timezone.utc)
    if result["reason"] not in {"VERIFIED_CONTABO_OWNER_ACTIVE","CONTABO_EXECUTOR_START_UNCONFIRMED"}:
        return
    if history is None:
        paths=sorted(Path("run-status/live").glob("*-1.json"),key=lambda p:p.name,reverse=True)[:60]
        history=limits_from_history(paths)
    report=assess(pointer,run,receipt,journal,history,now)
    if not report:
        return
    if report["state"]=="BLOCKED" or report["reason"]=="PHASE_SLOW_WITH_HEARTBEAT":
        fresh_receipt,fresh_journal,worker=inspect(pointer,os.environ.get("STUDIO_READ_TOKEN",""))
        bound=(worker.get("id") is not None and worker.get("id")==pointer.get("execution_run_id")
               and all(fresh_receipt.get(k)==pointer[k] for k in ("request_id","source_context_sha256"))
               and fresh_receipt.get("controller_run_id")==pointer["golden_path_run_id"])
        if bound:
            report=assess(pointer,run,fresh_receipt,fresh_journal,history,now) or report
        report["direct_check"]="PRIVATE_ACTION_AND_JOURNAL" if bound else "PRIVATE_EVIDENCE_UNAVAILABLE"
        if bound and worker.get("status")=="completed":
            report.update(state="BLOCKED",reason="TERMINAL_WORKER_AWAITING_CONTROLLER",private_conclusion=worker.get("conclusion"))
            try:
                report["recovery_action"]=restore(pointer,worker,fresh_receipt,os.environ.get("STUDIO_READ_TOKEN",""))
            except (OSError,ValueError,KeyError,subprocess.TimeoutExpired):
                report["recovery_action"]="FINALIZER_RETRY_UNCONFIRMED"
        origin=moment(report["worker_heartbeat_at"] or report["phase_started_at"])
        if report["state"]=="BLOCKED" and report["reason"] not in STEP_INCIDENTS and now-origin>=timedelta(minutes=10) and report.get("recovery_action") not in {
                "TERMINAL_RECEIPT_MIRRORED","FINALIZER_RETRY_REQUESTED"}:
            report.update(state="EXTERNAL_BLOCKER",reason="BOUND_WORKER_OR_CHECKPOINT_REQUIRED")
    if (previous and previous.get("state") in {"BLOCKED","EXTERNAL_BLOCKER"} and report["state"]=="RUNNING"
            and previous.get("request_id")==report["request_id"] and previous.get("controller_run_id")==report["controller_run_id"]
            and moment(report.get("last_progress_at")) and moment(report["last_progress_at"])>moment(previous["last_polled_at"])):
        report["reason"]="PRODUCER_PROGRESS_RESUMED"
    result.update(state=report["state"],reason=report["reason"],production_watchdog=report,next_check_at=report["next_check_at"])


def due(payload,pointer,state,now):
    try:
        epoch=payload["scheduled_epoch"]
        return (type(epoch) is int and 0<=now.timestamp()-epoch<=300
            and state["decision_owner"]=="tayvoriq-agent-orchestrator-v2" and pointer["state"]=="ACTIVE"
            and pointer["execution_backend"]=="contabo_private_runner" and payload["request_id"]==pointer["request_id"]==state["request_id"]
            and payload["controller_run_id"]==pointer["golden_path_run_id"]==int(state["run_id"])
            and payload["source_context_sha256"]==pointer["source_context_sha256"]
            and bool(state.get("production_watchdog") or state.get("review_delivery_only"))
            and moment(state["next_check_at"]).timestamp()<=epoch)
    except (KeyError,TypeError,AttributeError,ValueError):
        return False


def operator_event(result):
    row=result["production_watchdog"]
    if row["state"] not in {"BLOCKED","EXTERNAL_BLOCKER"} and row["reason"] not in {"PHASE_SLOW_WITH_HEARTBEAT","PRODUCER_PROGRESS_RESUMED"}:
        return None
    phase=NAMES[row["phase"]]
    why={"PRODUCER_PROGRESS_RESUMED":"Der Worker meldet sich wieder. Ein neuer abgeschlossener Arbeitsschritt ist belegt.",
         "PRODUCER_HEARTBEAT_MISSING":"Die bestätigte Worker-Aktivität ist überfällig.",
         "PHASE_PROCESS_LIMIT":"Die für diesen Prozess gemeldete Ausführungsfrist ist überschritten.",
         "PHASE_SLOW_WITH_HEARTBEAT":"Der Schritt dauert länger als die bisherigen Vergleichsläufe. Der Worker meldet Aktivität.",
         "PHASE_FAILURE_REPORTED":"Der Worker hat einen fehlgeschlagenen Schritt gemeldet. Eine erfolgreiche Fortsetzung ist noch offen.",
         "PHASE_STATUS_CONTRADICTION":"Der Arbeitsschritt steht noch auf laufend, obwohl dafür ein Abschluss gemeldet wurde.",
         "PHASE_HANDOFF_STALLED":"Der letzte Schritt ist abgeschlossen. Seit mindestens fünf Minuten fehlt die bestätigte Übernahme des Folgeschritts.",
         "JOURNAL_BINDING_MISMATCH":"Der Fortschrittsnachweis passt nicht zum freigegebenen Auftrag und gebundenen Lauf.",
         "BOUND_WORKER_OR_CHECKPOINT_REQUIRED":"Die Übergabefrist ist überschritten. Es fehlt ein erreichbarer Worker oder ein verifizierter fortsetzbarer Zwischenstand.",
         "TERMINAL_WORKER_AWAITING_CONTROLLER":"Der private Lauf ist beendet. Der Controller hat seinen Abschluss noch nicht bestätigt."}[row["reason"]]
    at=row["phase_deadline_at"] if row["reason"] in {"PHASE_PROCESS_LIMIT","PHASE_SLOW_WITH_HEARTBEAT"} else (
        row["phase_started_at"] if row["reason"] in STEP_INCIDENTS else row["worker_heartbeat_at"] or row["phase_started_at"])
    now=moment(row["last_polled_at"]); anchor=moment(row["last_progress_at"] if row["reason"]=="PRODUCER_PROGRESS_RESUMED" else at)
    repeat=max(0,int((now-anchor).total_seconds()//1800))
    start=anchor+timedelta(minutes=30*repeat)
    next_info=start+timedelta(minutes=30)
    report=dict(schema="tayvoriq-contabo-operator-event-v1",diagnostic_operation="production_watchdog",state=row["state"],
        owner=row["owner"],reason=row["reason"],happened_at=start.isoformat(),next_info_at=next_info.isoformat(),user_action_required=False,
        cause=why,done="Der Auftrag und der letzte bestätigte Fortschritt sind gebunden.",worker_heartbeat_at=row["worker_heartbeat_at"],
        last_progress_at=row["last_progress_at"],next="Der Orchestrator gleicht Worker und Ergebnisbeleg direkt mit dem privaten Lauf ab.",
        next_proof="Gebundener Worker-Nachweis oder Abschlussbeleg",review_forecast="Für die Review-Prognose fehlt ein bestätigter Abschluss dieses Schritts.",
        decision_required="Der Orchestrator überwacht die gebundene Ausführung.")
    if row.get("direct_check")=="PRIVATE_EVIDENCE_UNAVAILABLE":
        report.update(decision_required="Für die Fortsetzung fehlt der Zugriff auf den privaten Worker oder seinen Ergebnisbeleg.",
                      next_proof="Erreichbarer privater Worker mit auftragsgebundenem Beleg")
    recovery=row.get("recovery_action")
    if recovery=="TERMINAL_RECEIPT_MIRRORED":
        report["next"]="Der Orchestrator hat den privaten Abschlussbeleg gesichert und gleicht den ursprünglichen Controller damit ab."
    elif recovery=="FINALIZER_RETRY_REQUESTED":
        report["next"]="Der technische Abschlussjob wurde einmalig zur erneuten Ausführung angefordert. Seine Annahme steht aus."
    if row["state"]=="EXTERNAL_BLOCKER":
        report["decision_required"]="Benötigt wird der gebundene Worker oder sein gesicherter Ergebnisbeleg."
    report.update({k:row[k] for k in ("request_id","source_context_sha256","controller_run_id","worker_run_id")})
    identity={k:report[k] for k in ("request_id","source_context_sha256","controller_run_id","worker_run_id","reason","happened_at","next")}
    report["id"]=hashlib.sha256(json.dumps(identity,sort_keys=True).encode()).hexdigest()
    report["next_check_at"]=row["next_check_at"]
    berlin=lambda t:t.astimezone(ZoneInfo("Europe/Berlin")).strftime("%d.%m. %H:%M")
    report["text"]="\n".join(["TAYVORIQ · Produktionsüberwachung",result.get("topic",row["request_id"]),phase+" · "+why,
        report["next"],report["next_proof"],report["review_forecast"],"Nächste Nachricht spätestens "+berlin(next_info)+" Uhr.",report["decision_required"]])
    return report
