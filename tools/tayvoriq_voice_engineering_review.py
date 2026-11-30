"""Process the evidence of a spent voice adjudication inside the owning lifecycle run."""
from __future__ import annotations

import base64
from datetime import datetime, timezone
from difflib import SequenceMatcher
import hashlib
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import wave
import zipfile
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener, urlopen

import tayvoriq_native_voice_adjudication_job as adjudication
from tayvoriq_native_voice_diagnostic_job import digest, next_tick, require

STUDIO = "mojo72549-arch/shorts-agent-studio"
CONTROL = "mojo72549-arch/tayvoriq-control-plane"
ROOT = "run-status/native-voice-engineering"
LIMIT = 16 * 1024 * 1024
IDENTITY = ("decision_key", "request_id", "source_context_sha256", "controller_run_id",
            "worker_run_id", "raw_audio_sha256", "input_sha256")
WAV = "voice_chatterbox_raw.wav"
SCRIPT = "voice_chatterbox_input.txt"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def git_blob(data):
    return hashlib.sha1(b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest()


def json_bytes(value):
    return (json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode()


class GitHubRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        require(req.get_method() == "GET" and newurl.startswith("https://"), "REVIEW_REDIRECT_INVALID")
        redirect = super().redirect_request(req, fp, code, msg, headers, newurl)
        if redirect:
            redirect.remove_header("Authorization")
        return redirect


class RepositoryFailure(OSError):
    def __init__(self, stage, status):
        super().__init__("GITHUB_" + str(status))
        self.stage = stage


def api(repo, path, *, method="GET", body=None, binary=False, optional=False):
    require(repo == STUDIO, "REVIEW_PRIVATE_REPOSITORY_INVALID")
    token = os.environ.get("GH_TOKEN")
    require(bool(token), "REVIEW_PRIVATE_CREDENTIAL_MISSING")
    req = Request("https://api.github.com/repos/" + repo + "/" + path, method=method,
                  headers={"User-Agent": "tayvoriq-private-voice-engineering", "Accept": "application/vnd.github+json",
                           "Content-Type": "application/json"}, data=json_bytes(body) if body is not None else None)
    req.add_unredirected_header("Authorization", "Bearer " + token)
    stage = method + "_" + path.split("/", 1)[0].split("?", 1)[0].upper()
    try:
        with build_opener(GitHubRedirect()).open(req, timeout=30) as response:
            data = response.read(LIMIT + 1)
    except HTTPError as error:
        if optional and error.code == 404:
            return None
        raise RepositoryFailure(stage, error.code) from None
    except (URLError, TimeoutError):
        raise RepositoryFailure(stage, "UNAVAILABLE") from None
    require(len(data) <= LIMIT, "REVIEW_RESPONSE_TOO_LARGE")
    return data if binary else json.loads(data)


def document(repo, path, ref="main"):
    if repo == CONTROL:
        # Use the public Git head and immutable raw file. Contabo does not need an anonymous REST quota
        # or a cross-repository token to verify the current production owner before writing.
        state_paths = {".github/state/tayvoriq-active-production-request.json", ".github/state/tayvoriq-lifecycle-decision.json"}
        require(ref == "main" and (path in state_paths or re.fullmatch(r"requests/[A-Za-z0-9_-]{4,80}\.json", path)),
                "REVIEW_PUBLIC_PATH_INVALID")
        head = subprocess.run(["git", "ls-remote", "--exit-code", "https://github.com/" + CONTROL + ".git", "refs/heads/main"],
                              capture_output=True, timeout=20)
        match = re.fullmatch(rb"([0-9a-f]{40})\s+refs/heads/main\s*", head.stdout)
        require(head.returncode == 0 and match, "REVIEW_PUBLIC_HEAD_UNAVAILABLE")
        revision = match.group(1).decode()
        url = "https://raw.githubusercontent.com/" + CONTROL + "/" + revision + "/" + path
        req = Request(url, headers={"User-Agent": "tayvoriq-voice-engineering"})
        try:
            with urlopen(req, timeout=20) as response:
                data = response.read(1024 * 1024 + 1)
        except HTTPError as error:
            raise RepositoryFailure("READ_PUBLIC_STATE", error.code) from None
        require(len(data) <= 1024 * 1024, "REVIEW_PUBLIC_STATE_TOO_LARGE")
        return json.loads(data)
    row = api(repo, "contents/" + path + "?ref=" + ref, optional=True)
    if row is None:
        return None
    require(row.get("type") == "file" and row.get("encoding") == "base64", "REVIEW_FILE_INVALID")
    return json.loads(base64.b64decode(row["content"]))


def bound_job(state):
    job = state.get("native_voice_adjudication_job")
    observation = state.get("native_voice_adjudication") or {}
    if not job or observation.get("automatic_diagnostic_budget_exhausted") is not True:
        return None
    if observation.get("status") not in {"BLOCKED", "COMPLETED"}:
        return None
    if observation.get("voice_completeness_state") == "COMPLETE":
        return None
    adjudication.validate_job(job)
    require(observation.get("queue_verified") is True and observation.get("decision_key") == job["decision_key"]
            and state.get("request_id") == job["request_id"] and str(job["controller_run_id"]) == state.get("run_id")
            and type(observation.get("executor_run_id")) is int and observation["executor_run_id"] > 0
            and re.fullmatch(r"[a-f0-9]{64}", observation.get("result_content_sha256", "")),
            "REVIEW_RESULT_UNCONFIRMED")
    return job


def active(job):
    p = document(CONTROL, ".github/state/tayvoriq-active-production-request.json") or {}
    return matches_pointer(job, p)


def matches_pointer(job, p):
    return (p.get("state") == "ACTIVE" and p.get("request_id") == job["request_id"]
            and p.get("source_context_sha256") == job["source_context_sha256"]
            and p.get("golden_path_run_id") == job["controller_run_id"]
            and p.get("execution_run_id") == job["worker_run_id"])


def due_wakeup(payload, pointer, state, now):
    allowed = {"VOICE_ENGINEERING_AWAITING_RECEIPT", "VOICE_ENGINEERING_HANDOFF_FAILED",
               "AWAITING_SPEECH_REVIEW", "VOICE_ENGINEERING_FOLLOWUP_READY"}
    from tayvoriq_voice_recovery_owner import ALLOWED
    if state.get("state") not in allowed | ALLOWED or state.get("decision_owner") != "tayvoriq-agent-orchestrator-v2":
        return False
    epoch = payload.get("scheduled_epoch")
    if type(epoch) is not int or not 0 <= now.timestamp() - epoch < 20 * 60:
        return False
    job = bound_job(state)
    if not job or not matches_pointer(job, pointer) or pointer.get("execution_backend") != "contabo_private_runner":
        return False
    fields = ("request_id", "controller_run_id", "worker_run_id", "decision_key")
    if any(payload.get(k) != job[k] for k in fields):
        return False
    due = datetime.fromisoformat(state["next_check_at"]).timestamp()
    checked = datetime.fromisoformat(state["checked_at"]).timestamp()
    return checked < epoch and due <= epoch


def listening_windows(audio, segments, other):
    """Index disagreements between existing observations; never decide what the recording actually says."""
    def words(text):
        text = re.sub(r"(?<=\d)\s*%", " prozent", text.casefold())
        return re.findall(r"\d+(?:[.,]\d+)?|[^\W\d_]+", text)

    reference, owners = [], []
    for i, segment in enumerate(segments):
        tokens = words(segment["text"])
        reference.extend(tokens)
        owners.extend([i] * len(tokens))
    if not owners:
        return [], {}
    alternatives = words(other)
    differences = {}
    for operation, start, end, other_start, other_end in SequenceMatcher(None, reference, alternatives, autojunk=False).get_opcodes():
        if operation == "equal":
            continue
        # An insertion between sentences can belong to either adjacent segment.
        affected = set(owners[start:end] or owners[max(0, start - 1):start + 1])
        for idx in sorted(affected):
            differences.setdefault(idx, []).append({"local": " ".join(reference[start:end]),
                                                   "independent": " ".join(alternatives[other_start:other_end])})
    windows, files = [], {}
    with wave.open(io.BytesIO(audio)) as src:
        rate, frames = src.getframerate(), src.getnframes()
        for idx in sorted(differences):
            segment = segments[idx]
            first = max(0, round((segment["start"] - .2) * rate))
            last = min(frames, round((segment["end"] + .2) * rate))
            require(first < last, "REVIEW_SEGMENT_TIMING_INVALID")
            src.setpos(first)
            name = f"stelle-{idx + 1:02}.wav"
            buf = io.BytesIO()
            with wave.open(buf, "wb") as out:
                out.setparams(src.getparams())
                out.writeframes(src.readframes(last - first))
            files[name] = buf.getvalue()
            windows.append(dict(start=first / rate, end=last / rate, file=name,
                                differences=differences[idx], sha256=sha(files[name])))
    return windows, files


def inspect_archive(data, job, observation):
    # Only known members are read; the archive is never extracted on disk.
    names = ("adjudication-job.json", "adjudication-result.json", "parent-diagnostic-result.json",
             "parent-corroboration-result.json", "native_voice_failure_receipt.json", WAV, SCRIPT)
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        require(all(archive.namelist().count(n) == 1 for n in names)
                and sum(archive.getinfo(n).file_size for n in names) <= LIMIT, "REVIEW_ARCHIVE_MEMBERS_INVALID")
        files = {n: archive.read(n) for n in names}
    result, local, independent, failure = [json.loads(files[n]) for n in names[1:5]]
    require(json.loads(files[names[0]]) == job and digest(result) == observation["result_content_sha256"]
            and result["executor_run_id"] == observation["executor_run_id"] and result["status"] == observation["status"]
            and digest(local) == job["parent_diagnostic_result_sha256"]
            and digest(independent) == job["parent_corroboration_result_sha256"], "REVIEW_ARCHIVE_BINDING_CHANGED")
    require(all(item.get(k) == job[k] for item in (local, independent, result)
                for k in ("raw_audio_sha256", "input_sha256", "source_context_sha256", "controller_run_id", "worker_run_id"))
            and sha(files[WAV]) == job["raw_audio_sha256"] and sha(files[SCRIPT]) == job["input_sha256"]
            and failure["source_context_sha256"] == job["source_context_sha256"]
            and failure["execution_worker_run_id"] == job["worker_run_id"]
            and failure["execution_controller_run_id"] == job["controller_run_id"], "REVIEW_SOURCE_CHANGED")
    with wave.open(io.BytesIO(files[WAV])) as wav:
        seconds = wav.getnframes() / wav.getframerate()
        require(wav.getnframes() == local["raw_audio"]["frames"] and wav.getframerate() == local["raw_audio"]["sample_rate"]
                and wav.getnchannels() == local["raw_audio"]["channels"], "REVIEW_MEDIA_CHANGED")
    local_text = local["utterance_completeness"]["evidence"]
    other_text = independent["transcript_evidence"]["transcript"]
    contract = failure["duration_contract"]
    case = {k: job[k] for k in IDENTITY}
    case.update(schema="tayvoriq-voice-engineering-case-v1", provider_attempt_run_id=result["executor_run_id"],
                result_content_sha256=digest(result), observed_provider_status=result.get("http_status"),
                observed_failure_stage=result.get("failure_stage"), attempt_error=result.get("error_code"),
                final_transcript_present=isinstance(result.get("transcript_evidence", {}).get("transcript"), str),
                audio_git_blob=git_blob(files[WAV]), input_git_blob=git_blob(files[SCRIPT]),
                duration_seconds=seconds, minimum_seconds=contract["minimum_duration_seconds"],
                maximum_seconds=contract["maximum_duration_seconds"], new_provider_calls=0,
                voice_generation_calls=0, quality_approved=False)
    windows, clips = listening_windows(files[WAV], local_text["segments"], other_text)
    case["listening_windows"] = windows
    marks = "\n".join("- [%.2f–%.2f s](%s)" % (w["start"], w["end"], w["file"]) for w in windows)
    transcript_lines = ["- %.2f–%.2f s · %s" % (s["start"], s["end"], s["text"].strip())
                        for s in local_text["segments"]]
    notes = ("# Hörprüfung für " + job["request_id"] + "\n\n"
             "Zuständig ist die TAYVORIQ-Produktionstechnik. Die automatische Auswertung des letzten "
             "Prüfversuchs ist abgeschlossen. Die Entscheidung über die gesprochene Fassung steht aus.\n\n"
             "1. [Originalaufnahme öffnen](aufnahme.wav) und die gesamte Aufnahme in Originalgeschwindigkeit anhören.\n"
             "2. Gehörten Wortlaut und unklare Stellen mit Zeitmarken festhalten. Dann mit dem "
             "[freigegebenen Sprechertext](sprechertext.txt) abgleichen, einschließlich Zahlen, Bezugsgrößen und Schluss.\n"
             "3. Den Befund auf dem Hauptbranch in [hoerbefund.json](hoerbefund.json) eintragen. "
             "Mögliche Entscheidungen sind VOLLSTAENDIG, ABWEICHUNG oder UNKLAR. Für ABWEICHUNG und UNKLAR "
             "mindestens eine Stelle mit den Feldern sekunde (Zahl) und beobachtung (gehörte Wortfolge) angeben. Der Orchestrator übernimmt den Eintrag.\n\n"
             + ("Unterschiedlich erkannte Stellen zum direkten Anhören\n\n" + marks + "\n\n" if marks else "")
             + "<details><summary>Gesicherte maschinelle Lesarten zum Abgleich nach dem Anhören</summary>\n\n"
             + "\n".join(transcript_lines) + "\n\nUnabhängige Volltranskription\n\n" + other_text
             + "\n\n</details>\n").encode()
    form = {"raw_audio_sha256": job["raw_audio_sha256"], "input_sha256": job["input_sha256"],
            "entscheidung": "OFFEN", "vollstaendig_angehoert": False, "gehoerter_wortlaut": "", "stellen": []}
    return case, {**clips, "aufnahme.wav": files[WAV], "sprechertext.txt": files[SCRIPT], "README.md": notes,
                  "hoerbefund.json": json_bytes(form)}


def collect(job, observation):
    run = observation["executor_run_id"]
    name = f"retained-voice-adjudication-{run}"
    entries = api(STUDIO, f"actions/runs/{run}/artifacts?name={name}")["artifacts"]
    selected = [r for r in entries if r["name"] == name and r.get("expired") is False
                and r.get("workflow_run", {}).get("id") == run]
    require(len(selected) == 1 and selected[0]["size_in_bytes"] <= LIMIT, "REVIEW_ARTIFACT_UNAVAILABLE")
    meta = selected[0]
    data = api(STUDIO, f"actions/artifacts/{meta['id']}/zip", binary=True)
    require("sha256:" + sha(data) == meta.get("digest"), "REVIEW_ARTIFACT_DIGEST_CHANGED")
    return inspect_archive(data, job, observation)


def save_new_files(folder, files, message, job, sentinel):
    # All files and their receipt appear together. A branch race cannot overwrite another owner's commit.
    entries = []
    for name, data in files.items():
        blob = api(STUDIO, "git/blobs", method="POST",
                   body={"encoding": "base64", "content": base64.b64encode(data).decode()})
        entries.append({"path": folder + "/" + name, "mode": "100644", "type": "blob", "sha": blob["sha"]})
    for attempt in range(3):
        head = api(STUDIO, "git/ref/heads/main")["object"]["sha"]
        if document(STUDIO, folder + "/" + sentinel) is not None:
            return
        require(active(job), "REVIEW_SUPERSEDED")
        base_tree = api(STUDIO, "git/commits/" + head)["tree"]["sha"]
        tree = api(STUDIO, "git/trees", method="POST", body={"base_tree": base_tree, "tree": entries})
        commit = api(STUDIO, "git/commits", method="POST",
                     body={"message": message, "tree": tree["sha"], "parents": [head]})
        try:
            api(STUDIO, "git/refs/heads/main", method="PATCH", body={"sha": commit["sha"], "force": False})
            return
        except OSError as error:
            if str(error) not in {"GITHUB_409", "GITHUB_422"} or attempt == 2:
                raise
            time.sleep(attempt + 1)


def followup_plan(case, form):
    require(form.get("raw_audio_sha256") == case["raw_audio_sha256"] and form.get("input_sha256") == case["input_sha256"],
            "REVIEW_REPORT_BINDING_CHANGED")
    if form.get("entscheidung") == "OFFEN":
        return None
    outcome = form.get("entscheidung")
    require(outcome in {"VOLLSTAENDIG", "ABWEICHUNG", "UNKLAR"} and form.get("vollstaendig_angehoert") is True
            and isinstance(form.get("gehoerter_wortlaut"), str) and form["gehoerter_wortlaut"].strip()
            and isinstance(form.get("stellen"), list), "REVIEW_REPORT_INCOMPLETE")
    for row in form["stellen"]:
        require(isinstance(row, dict) and type(row.get("sekunde")) in {float, int}
                and 0 <= row["sekunde"] < case["duration_seconds"] and isinstance(row.get("beobachtung"), str)
                and row["beobachtung"].strip(), "REVIEW_TIMESTAMP_INVALID")
    require(bool(form["stellen"]) == (outcome != "VOLLSTAENDIG"), "REVIEW_REPORT_SPANS_REQUIRED")
    kind = {"VOLLSTAENDIG": "NATIVE_DURATION_ENGINEERING", "ABWEICHUNG": "LOCAL_SPEECH_REPAIR_ENGINEERING",
            "UNKLAR": "LOCAL_SPEECH_REPAIR_ENGINEERING"}[outcome]
    plan = {k: case[k] for k in IDENTITY}
    plan.update(schema="tayvoriq-voice-engineering-followup-v1", kind=kind, hearing=outcome,
                hearing_report_sha256=digest(form), affected_spans=form["stellen"], quality_approved=False,
                production_dispatch_authorized=False, voice_generation_calls=0)
    if outcome == "VOLLSTAENDIG":
        plan["measured_seconds"] = case["duration_seconds"]
        plan["target_window_seconds"] = [case["minimum_seconds"], case["maximum_seconds"]]
        plan["minimum_seconds_to_remove"] = round(max(0, case["duration_seconds"] - case["maximum_seconds"]), 3)
    return plan


def engineering_ticket(job, folder, case_url):
    receipt_path = folder + "/arbeitsauftrag.json"
    receipt = document(STUDIO, receipt_path)
    marker = "<!-- tayvoriq-voice-engineering:" + job["decision_key"] + " -->"
    if receipt is None:
        # Listing the private work queue also recovers an issue created before a lost acknowledgement.
        ticket = None
        for page in range(1, 11):
            rows = api(STUDIO, f"issues?state=all&sort=created&direction=desc&per_page=100&page={page}")
            ticket = next((row for row in rows if "pull_request" not in row
                           and (row.get("body") or "").startswith(marker)), None)
            if ticket or len(rows) < 100:
                break
        else:
            raise ValueError("REVIEW_ISSUE_LOOKUP_INCOMPLETE")
        if ticket is None:
            require(active(job), "REVIEW_SUPERSEDED")
            ticket = api(STUDIO, "issues", method="POST", body={
                "title": "Hörprüfung der gesicherten Aufnahme · " + job["request_id"],
                "body": marker + "\n\nDie automatischen Vollprüfungen lassen den gesprochenen Wortlaut offen. "
                    "Die Produktionstechnik prüft die Originalaufnahme und hinterlegt den zeitmarkierten Hörbefund "
                    "im Auftrag. Der Orchestrator liest die Entscheidung beim regulären Abgleich ein.\n\n"
                    "[Aufnahme, Sprechertext und Befundformular](" + case_url + ")"})
        require(type(ticket.get("number")) is int and ticket["number"] > 0
                and (ticket.get("body") or "").startswith(marker), "REVIEW_ISSUE_UNCONFIRMED")
        value = {"decision_key": job["decision_key"], "number": ticket["number"]}
        save_new_files(folder, {"arbeitsauftrag.json": json_bytes(value)}, "Bind private hearing work order",
                       job, "arbeitsauftrag.json")
        receipt = document(STUDIO, receipt_path)
    require(receipt and receipt.get("decision_key") == job["decision_key"] and type(receipt.get("number")) is int
            and receipt["number"] > 0, "REVIEW_ISSUE_RECEIPT_CHANGED")
    return "https://github.com/" + STUDIO + "/issues/" + str(receipt["number"])


def deliver_followup(ticket_url, case_url, filename, plan):
    number = ticket_url.rsplit("/", 1)[-1]
    require(number.isdecimal(), "REVIEW_FOLLOWUP_TICKET_INVALID")
    marker = "<!-- tayvoriq-hearing-followup:" + plan["review_commit"] + " -->"
    path = "issues/" + number + "/comments"
    for page in range(1, 11):
        comments = api(STUDIO, path + f"?per_page=100&page={page}")
        previous = next((row for row in comments if (row.get("body") or "").startswith(marker)), None)
        if previous:
            return previous["html_url"]
        if len(comments) < 100:
            break
    else:
        raise ValueError("REVIEW_FOLLOWUP_LOOKUP_INCOMPLETE")
    if plan["kind"] == "NATIVE_DURATION_ENGINEERING":
        action = ("Der vollständige Wortlaut wurde bestätigt. Gemessen wurden "
                  + str(plan["measured_seconds"]) + " Sekunden. Für das zugelassene Zeitfenster müssen mindestens "
                  + str(plan["minimum_seconds_to_remove"]) + " Sekunden eingespart werden. "
                  "Die Produktionstechnik prüft die native Längenkorrektur gegen den vollständigen Sprechertext.")
    else:
        action = ("Der Hörbefund nennt " + str(len(plan["affected_spans"])) + " beanstandete Stellen. "
                  "Die Produktionstechnik prüft die gezielte Nachvertonung dieser Stellen anhand der gesicherten Zeitmarken.")
    plan_url = case_url.replace("/tree/main/", "/blob/main/") + "/" + filename
    row = api(STUDIO, path, method="POST", body={"body": marker + "\n\n" + action
              + "\n\n[Gebundener technischer Folgeauftrag](" + plan_url + ")"})
    require((row.get("body") or "").startswith(marker) and row.get("html_url", "").startswith(ticket_url + "#issuecomment-"),
            "REVIEW_FOLLOWUP_DELIVERY_UNCONFIRMED")
    return row["html_url"]


def process(state, *, now):
    job = bound_job(state)
    if job is None:
        return
    require(active(job), "REVIEW_SUPERSEDED")
    obs = state["native_voice_adjudication"]
    folder = ROOT + "/" + job["decision_key"]
    case_path = folder + "/case.json"
    case = document(STUDIO, case_path)
    if case is None:
        case, files = collect(job, obs)
        case.update(opened_at=now.isoformat(), engineering_run_id=int(os.environ["GITHUB_RUN_ID"]))
        files["case.json"] = json_bytes(case)
        save_new_files(folder, files, "Open voice engineering case for " + job["request_id"], job, "case.json")
        case = document(STUDIO, case_path)
    require(case and case.get("schema") == "tayvoriq-voice-engineering-case-v1"
            and all(case.get(k) == job[k] for k in IDENTITY)
            and case.get("result_content_sha256") == obs["result_content_sha256"]
            and case.get("provider_attempt_run_id") == obs["executor_run_id"]
            and case.get("quality_approved") is False, "REVIEW_CASE_UNCONFIRMED")
    tip = api(STUDIO, "git/ref/heads/main")["object"]["sha"]
    listing = api(STUDIO, "contents/" + folder + "?ref=" + tip)
    blobs = {item["name"]: item["sha"] for item in listing if item.get("type") == "file"}
    require(blobs.get("aufnahme.wav") == case["audio_git_blob"] and blobs.get("sprechertext.txt") == case["input_git_blob"],
            "REVIEW_STORED_MEDIA_CHANGED")
    form_path = folder + "/hoerbefund.json"
    form = document(STUDIO, form_path, tip)
    require(isinstance(form, dict), "REVIEW_REPORT_UNAVAILABLE")
    case_url = "https://github.com/" + STUDIO + "/tree/main/" + folder
    ticket_url = engineering_ticket(job, folder, case_url)
    public = dict(case_url=case_url, ticket_url=ticket_url, decision_key=job["decision_key"], opened_at=case["opened_at"],
                  engineering_run_id=case["engineering_run_id"], provider_attempt_run_id=case["provider_attempt_run_id"],
                  final_transcript_present=case["final_transcript_present"], duration_seconds=case["duration_seconds"],
                  listening_window_count=len(case.get("listening_windows", [])))
    state.update(action="NONE", state="AWAITING_SPEECH_REVIEW", reason="VOICE_ENGINEERING_CASE_ACCEPTED",
                 voice_engineering=public, next_check_at=next_tick(now))
    try:
        plan = followup_plan(case, form)
    except (TypeError, KeyError, ValueError):
        state["reason"] = "VOICE_ENGINEERING_REPORT_NEEDS_CORRECTION"
        return
    if plan is None:
        return
    history = api(STUDIO, "commits?path=" + form_path + "&sha=" + tip + "&per_page=1")
    require(len(history) == 1, "REVIEW_REPORT_PROVENANCE_MISSING")
    author = history[0]["author"] or {}
    if author.get("type") != "User" or not author.get("login"):
        state["reason"] = "VOICE_ENGINEERING_REPORT_NEEDS_CORRECTION"
        return
    plan.update(review_commit=history[0]["sha"], reviewed_by=author["login"],
                reviewed_at=history[0]["commit"]["committer"]["date"])
    # Pin the verified result to a specific accepted report. A later edit creates a distinct order.
    filename = "folgeauftrag-" + plan["review_commit"] + ".json"
    save_path = folder + "/" + filename
    prior = document(STUDIO, save_path)
    if prior is None:
        save_new_files(folder, {filename: json_bytes(plan)}, "Record scoped voice follow-up for " + job["request_id"], job, filename)
    require(document(STUDIO, save_path) == plan, "REVIEW_FOLLOWUP_UNCONFIRMED")
    require(active(job), "REVIEW_SUPERSEDED")
    link = deliver_followup(ticket_url, case_url, filename, plan)
    public.update(followup_kind=plan["kind"], hearing=plan["hearing"], reviewed_at=plan["reviewed_at"], followup_url=link)
    state.update(state="VOICE_ENGINEERING_FOLLOWUP_READY", reason=plan["kind"], next_check_at=next_tick(now))


def observation_path(job):
    return ROOT + "/" + job["decision_key"] + "/worker-status.json"


def wake_key():
    if os.environ.get("GITHUB_EVENT_NAME") != "push" or not os.environ.get("GITHUB_EVENT_PATH"):
        return None
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
    files = [path for commit in event.get("commits", []) for path in commit.get("added", [])]
    keys = {m[1] for path in files if (m := re.fullmatch(r"\.automation/native-voice-engineering/([0-9a-f]{64})\.json", path))}
    return keys.pop() if len(keys) == 1 else None


def worker():
    key = wake_key()
    intent = document(STUDIO, ".automation/native-voice-engineering/" + key + ".json") if key else None
    deadline = time.monotonic() + 90
    while True:
        state = document(CONTROL, ".github/state/tayvoriq-lifecycle-decision.json") or {}
        job = bound_job(state)
        if not key or (job and job["decision_key"] == key):
            break
        if not intent or intent.get("decision_key") != key or not active(intent):
            return
        require(time.monotonic() < deadline, "REVIEW_PUBLIC_DECISION_PENDING")
        time.sleep(5)
    if not job or not active(job):
        return
    now = datetime.now(timezone.utc)
    process(state, now=now)
    if state.get("reason") == "VOICE_ENGINEERING_CASE_ACCEPTED":
        from tayvoriq_voice_recovery_owner import execute, accepted_listener, secondary_conflict
        case = document(STUDIO, ROOT + "/" + job["decision_key"] + "/case.json")
        require(case and all(case.get(k) == job[k] for k in IDENTITY), "REVIEW_CASE_UNCONFIRMED")
        execute(state, job, case)
        packet = document(STUDIO, ROOT + "/" + job["decision_key"] + "/secondary-offline-evidence.json")
        if packet:
            prior = document(STUDIO, observation_path(job)) or {}
            verified = (prior.get("voice_engineering") or {}).get("secondary_check") or {}
            if verified.get("packet_sha256") != digest(packet):
                verified = secondary_conflict(job, case, packet)
            state["voice_engineering"]["secondary_check"] = verified
        # The private worker owns issue-read access. The public observer only needs repository contents.
        listener = accepted_listener(state["voice_engineering"]["ticket_url"], datetime.now(timezone.utc))
        state["voice_engineering"]["listener_receipt"] = listener
    require(active(job), "REVIEW_SUPERSEDED")
    report = {key: job[key] for key in IDENTITY}
    report.update(schema="tayvoriq-private-voice-engineering-observation-v1", state=state["state"], reason=state["reason"],
                  result_content_sha256=state["native_voice_adjudication"]["result_content_sha256"],
                  voice_engineering=state["voice_engineering"])
    path = observation_path(job)
    target = api(STUDIO, "contents/" + path + "?ref=main", optional=True)
    if target and json.loads(base64.b64decode(target["content"])) == report:
        return
    payload = {"branch": "main", "message": "Confirm private voice engineering status for " + job["request_id"],
               "content": base64.b64encode(json_bytes(report)).decode()}
    if target:
        payload["sha"] = target["sha"]
    api(STUDIO, "contents/" + path, method="PUT", body=payload)
    require(document(STUDIO, path) == report, "REVIEW_OBSERVATION_UNCONFIRMED")


def queue_private_review(job):
    require(active(job), "REVIEW_SUPERSEDED")
    read, create = adjudication.local.client(os.environ.get("VOICE_ENGINEERING_WAKE_TOKEN", ""))
    path = ".automation/native-voice-engineering/" + job["decision_key"] + ".json"
    wake = {k: job[k] for k in IDENTITY}
    wake.update(schema="tayvoriq-voice-engineering-wakeup-v1", diagnostic_only=True, additional_provider_calls=0)
    row = read(path)
    if row is None:
        try:
            create(path, wake)
        except OSError:
            if read(path) is None:
                raise
        row = read(path)
    require(row and row.get("document") == wake, "REVIEW_WAKEUP_UNCONFIRMED")


def observe(state, now):
    job = bound_job(state)
    if not job:
        return
    report = document(STUDIO, observation_path(job))
    if report is None:
        queue_private_review(job)
        state.update(action="NONE", state="VOICE_ENGINEERING_AWAITING_RECEIPT", reason="VOICE_ENGINEERING_RECEIPT_PENDING",
                     next_check_at=next_tick(now))
        return
    require(report.get("schema") == "tayvoriq-private-voice-engineering-observation-v1"
            and all(report.get(k) == job[k] for k in IDENTITY)
            and report.get("result_content_sha256") == state["native_voice_adjudication"]["result_content_sha256"]
            and report.get("state") in {"AWAITING_SPEECH_REVIEW", "VOICE_ENGINEERING_FOLLOWUP_READY"},
            "REVIEW_PRIVATE_OBSERVATION_CHANGED")
    case = report["voice_engineering"]
    folder = ROOT + "/" + job["decision_key"]
    require(case.get("decision_key") == job["decision_key"]
            and case.get("case_url") == "https://github.com/" + STUDIO + "/tree/main/" + folder
            and re.fullmatch(r"https://github\.com/" + STUDIO + r"/issues/[1-9]\d*", case.get("ticket_url", ""))
            and case.get("provider_attempt_run_id") == state["native_voice_adjudication"]["executor_run_id"]
            and type(case.get("engineering_run_id")) is int and case["engineering_run_id"] > 0,
            "REVIEW_PRIVATE_WORK_ORDER_CHANGED")
    states = {"AWAITING_SPEECH_REVIEW": {"VOICE_ENGINEERING_CASE_ACCEPTED", "VOICE_ENGINEERING_REPORT_NEEDS_CORRECTION"},
              "VOICE_ENGINEERING_FOLLOWUP_READY": {"NATIVE_DURATION_ENGINEERING", "LOCAL_SPEECH_REPAIR_ENGINEERING"}}
    require(report["reason"] in states[report["state"]], "REVIEW_PRIVATE_DECISION_INVALID")
    state.update(action="NONE", state=report["state"], reason=report["reason"],
                 voice_engineering=case, next_check_at=next_tick(now))


def main():
    path = Path("/tmp/tayvoriq-lifecycle-decision.json")
    is_worker = sys.argv[1:] == ["work"]
    require(is_worker or sys.argv[1:] == ["observe"], "REVIEW_MODE_INVALID")
    if is_worker:
        require(os.environ.get("GITHUB_REPOSITORY") == STUDIO, "REVIEW_PRIVATE_EXECUTOR_REQUIRED")
    state = None if is_worker else json.loads(path.read_text())
    now = datetime.now(timezone.utc)
    try:
        if is_worker:
            worker()
        else:
            observe(state, now)
            job = bound_job(state)
            if job and state.get("voice_engineering"):
                from tayvoriq_voice_recovery_owner import supervise
                case = document(STUDIO, ROOT + "/" + job["decision_key"] + "/case.json")
                require(case and all(case.get(k) == job[k] for k in IDENTITY), "REVIEW_CASE_UNCONFIRMED")
                state["voice_engineering"].update(minimum_seconds=case["minimum_seconds"], maximum_seconds=case["maximum_seconds"])
                supervise(state, job, now)
    except (KeyError, ValueError, OSError, subprocess.SubprocessError, zipfile.BadZipFile, wave.Error) as error:
        if state is not None:
            state.update(action="NONE", state="VOICE_ENGINEERING_HANDOFF_FAILED", reason="VOICE_ENGINEERING_HANDOFF_UNCONFIRMED",
                         next_check_at=next_tick(now))
            path.write_bytes(json_bytes(state))
        code = str(error) if re.fullmatch(r"(?:REVIEW|GITHUB)_[A-Z0-9_]+", str(error)) else "UNCONFIRMED"
        stage = getattr(error, "stage", type(error).__name__)
        raise SystemExit("Voice engineering handoff: " + code + " (" + stage + ")") from None
    if state is not None:
        path.write_bytes(json_bytes(state))


if __name__ == "__main__":
    main()
