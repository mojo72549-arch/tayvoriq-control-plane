"""One factual operator projection for the lifecycle, Telegram and the live Control Center."""
from datetime import datetime, timedelta
import re
from zoneinfo import ZoneInfo

BERLIN = ZoneInfo("Europe/Berlin")


def berlin(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(BERLIN).strftime("%d.%m.%Y %H:%M")


def project(event, result):
    row = result["owned_recovery"]
    case = result["voice_engineering"]
    state, reason = row["state"], row["reason"]
    review_at = "Eine Freigabezeit lässt sich nach bestandener Sprachprüfung und bestätigter Weiterverarbeitung abschätzen."
    action = "Der Orchestrator überwacht die ausstehende Annahme."
    cause = "Der letzte externe Prüfversuch lieferte keinen verwertbaren Nachweis für den gesamten Wortlaut."
    detail = "Originalaufnahme, Sprechertext und die bisherigen Prüfergebnisse sind gesichert."
    alternative = "Abschnittsweise Erkennung der vollständigen Originalaufnahme auf Contabo."
    milestone = "Bestätigung des privaten Workers"
    if reason.startswith("VOICE_CANDIDATE_"):
        candidate = row.get("candidate", {})
        cause = "Die Aufnahme aus dem vorigen Lauf hat die Sprach- oder Längenprüfung nicht bestanden."
        alternative = "Contabo erzeugt die Sprecherfassung aus demselben Text mit einer anderen Satzaufteilung."
        action = "Keine. Der technische Folgeauftrag liegt beim Orchestrator."
        whole_audio = row.get("route") == "contabo-retained-contiguous-blind-speech-check-v1"
        sentence_repair = row.get("route") == "contabo-retained-scoped-sentence-repair-v1"
        duration_repair = row.get("route") == "contabo-retained-sentence-repair-pause-fit-v1"
        wording_repair = row.get("route") == "contabo-retained-verified-wording-repair-v1"
        independent_wording = row.get("route") == "contabo-retained-independent-wording-check-v1"
        restore_year = row.get("route") in {"contabo-retained-restore-conflicting-year-v1",
                                           "contabo-retained-restore-conflicting-year-v2"}
        third_recognizer = row.get("route") == "contabo-retained-third-recognizer-v1"
        if whole_audio:
            alternative = "Contabo prüft die gespeicherte Aufnahme vollständig und ohne Abschnittsgrenzen."
        if sentence_repair:
            alternative = "Contabo grenzt die beanstandeten Sätze ein, spricht sie neu ein und prüft anschließend die gesamte Aufnahme."
        if duration_repair:
            cause = "Die neu eingesprochenen Sätze haben die Aufnahme über das verbindliche Zeitfenster verlängert."
            alternative = "Contabo nutzt den gespeicherten Audiostand, kürzt belegte leise Pausen und prüft den vollständigen Wortlaut."
        if wording_repair:
            cause = "Die Aufnahme passt ins Zeitfenster. Der erkannte Wortlaut weicht vom freigegebenen Text ab."
            alternative = "Contabo vergleicht den Wortlaut der Aufnahme mit einer zweiten Erkennung der betroffenen Passagen."
        if independent_wording:
            cause = "Die bisherigen Prüfungen konnten den Wortlaut der Aufnahme nicht bestätigen."
            alternative = "Ein zweites lokales Sprachmodell prüft dieselbe Aufnahme unabhängig."
        if restore_year:
            cause = "Die beiden Erkennungsmodelle haben die Jahreszahl unterschiedlich verstanden."
            alternative = "Contabo übernimmt den früheren Audiostand des Jahressatzes und prüft die vollständige Aufnahme erneut."
        if third_recognizer:
            cause = "Ein Erkennungsmodell bestätigt den vollständigen Wortlaut. Das andere meldet noch Abweichungen."
            alternative = "Ein drittes lokales Modell prüft dieselbe Aufnahme anhand des freigegebenen Sprechertexts."
        info = {
            "VOICE_CANDIDATE_QUEUED": ("Der Ersatzauftrag steht in der Warteschlange.", "Bestätigte Übernahme durch Contabo"),
            "VOICE_CANDIDATE_RUNNING": ("Contabo erstellt und prüft eine neue Sprecheraufnahme je Plattform.", "Geprüfte Aufnahme für beide Plattformen"),
            "VOICE_CANDIDATE_READY": ("Die neuen Aufnahmen haben die lokale Sprach- und Längenprüfung bestanden.", "Übernahme in die finale Produktion und Prüfung"),
            "VOICE_CANDIDATE_REJECTED": ("Die neue Aufnahme konnte die Ersatzprüfung nicht abschließen.", "Verifizierte nächste technische Reparatur"),
        }
        active, milestone = info.get(reason, ("Für den Ersatzauftrag fehlt eine bestätigte Ausführung oder Zustellung des Ergebnisses.",
                                              "Bestätigter Ausführungsnachweis"))
        if whole_audio and reason == "VOICE_CANDIDATE_RUNNING":
            active = "Contabo prüft den Wortlaut der vorhandenen Aufnahme am Stück."
            milestone = "Vollständiger Wortlautnachweis der vorhandenen Aufnahme"
        if sentence_repair and reason == "VOICE_CANDIDATE_RUNNING":
            active = "Contabo bearbeitet die abweichenden Sätze am gesicherten Audiostand."
            milestone = "Neu eingesprochene Sätze und bestandene vollständige Sprach- und Längenprüfung"
        if duration_repair and reason == "VOICE_CANDIDATE_RUNNING":
            active = "Contabo hat die Korrektur der Sprecherdauer übernommen."
            milestone = "Nachweis der Dauer und des vollständigen Wortlauts"
        if wording_repair and reason == "VOICE_CANDIDATE_RUNNING":
            active = "Contabo hat die Wortlautprüfung und gezielte Korrektur übernommen."
            milestone = "Abgleich von Zahlen und Wortlaut mit dem freigegebenen Sprechertext"
        if independent_wording and reason == "VOICE_CANDIDATE_RUNNING":
            active = "Contabo hat die unabhängige Sprachprüfung übernommen."
            milestone = "Vergleich der beiden Transkripte mit dem freigegebenen Sprechertext"
        if restore_year and reason == "VOICE_CANDIDATE_RUNNING":
            active = "Contabo hat die gezielte Wiederherstellung des Jahressatzes übernommen."
            milestone = "Bestätigte Jahreszahl und erneute Prüfung des vollständigen Sprechertexts"
        if third_recognizer and reason == "VOICE_CANDIDATE_RUNNING":
            active = "Contabo hat die dritte unabhängige Sprachprüfung übernommen."
            milestone = "Zwei vollständige Prüfungen pro Plattformfassung"
        if reason == "VOICE_CANDIDATE_REJECTED" and candidate.get("reason"):
            failure = candidate["reason"]
            if failure in {"VOICE_CANDIDATE_BLIND_TRANSCRIPT_CONFLICT", "VOICE_CANDIDATE_REPAIRED_TRANSCRIPT_CONFLICT"}:
                cause = "Die Aufnahme passt ins Zeitfenster. Die Sprachprüfung hat Abweichungen im Wortlaut gefunden."
                detail = "Aufnahme, freigegebener Text und Prüfergebnis sind gespeichert."
                active = "Der geprüfte Zwischenstand wartet auf die gezielte Sprecherkorrektur."
                milestone = "Geprüfte Korrektur der abweichenden Passagen"
                if duration_repair:
                    active = "Die Sprachprüfung ist beendet. Für die verbleibenden Wortlautabweichungen läuft kein Folgejob."
                    alternative = "Der Orchestrator benötigt eine verifizierte Aussprachereparatur für die noch beanstandeten Stellen."
            elif failure in {"VOICE_CANDIDATE_QUIET_TRIM_LIMIT", "VOICE_CANDIDATE_NOT_ENOUGH_PROVEN_SILENCE",
                             "VOICE_CANDIDATE_DURATION_OUTSIDE_TARGET"}:
                cause = "Die neue Aufnahme liegt außerhalb des verbindlichen Zeitfensters."
                detail = "Der freigegebene Text und die erzeugten Audiodateien sind für den Auftrag gesichert."
                active = "Der Korrekturjob ist beendet. Eine weitere Reparatur hat Contabo noch nicht übernommen."
                milestone = "Sprecherdauer korrigieren und vollständigen Wortlaut erneut prüfen"
                if sentence_repair:
                    alternative = "Die kürzeren Neufassungen der betroffenen Sätze können am gesicherten Audiostand geprüft werden."
            else:
                detail = "Gespeicherter Grund: " + failure
        if wording_repair and reason == "VOICE_CANDIDATE_REJECTED":
            active = "Contabo hat die zusätzliche Prüfung beendet. Für die offene Abweichung läuft kein Folgejob."
            milestone = "Bestätigter Wortlaut der offenen Passage"
        if independent_wording and reason == "VOICE_CANDIDATE_REJECTED":
            active = "Der Orchestrator hat das Ergebnis der unabhängigen Prüfung übernommen."
            milestone = "Verifizierter Wortlaut der markierten Passagen"
            failure = candidate.get("reason")
            if failure == "REVIEW_INDEPENDENT_MODEL_UNAVAILABLE":
                active = "Contabo konnte das zweite Erkennungsmodell innerhalb des Zeitbudgets nicht bereitstellen."
                milestone = "Bestätigte Verfügbarkeit des zweiten Erkennungsmodells"
            elif failure == "VOICE_CANDIDATE_INDEPENDENT_WORDING_UNRESOLVED":
                active = "Der Abgleich beider Erkennungsmodelle hat die offene Passage nicht eindeutig bestätigt."
            alternative = "Die Produktionstechnik benötigt einen bestätigten Befund für die markierten Passagen."
        if restore_year and reason == "VOICE_CANDIDATE_REJECTED":
            active = "Der Orchestrator hat das Prüfergebnis der gezielten Wiederherstellung übernommen."
            milestone = "Wortlaut und Länge nach der Wiederherstellung bestätigt"
        if third_recognizer and reason == "VOICE_CANDIDATE_REJECTED":
            active = "Die dritte Sprachprüfung hat ihren Abschluss gemeldet."
            milestone = "Geprüfte Sprecherfassung für YouTube und TikTok"
        receipt = candidate.get("wording_repair") or {}
        year = receipt.get("prior_year_check") or {}
        expected, recognized = year.get("expected_year"), year.get("recognized_year")
        if (expected != recognized and all(isinstance(value, str) and re.fullmatch(r"\d{4}", value)
                                           for value in (expected, recognized))):
            cause = f"Im freigegebenen Text steht {expected}. Die erste Spracherkennung meldete {recognized}."
        if receipt.get("action") in {"RECHECK_FULL_RECORDING", "RETAKE_CONFIRMED_SENTENCES"}:
            actor = "Die interne KI" if receipt.get("decided_by") == "OLLAMA" else "Die automatische Ausweichregel"
            verb = "hat die vollständige Nachprüfung gewählt." if receipt["action"] == "RECHECK_FULL_RECORDING" else (
                "hat die gezielte Neuaufnahme bestätigter Abweichungen gewählt.")
            detail = actor + " " + verb + " Der Prüfnachweis ist gespeichert."
            if receipt.get("applied_fallback") == "RETAKE_CONFIRMED_SENTENCES":
                detail += " Die Nachprüfung führte zur gezielten Neuaufnahme."
            fallback = {"OLLAMA_TIMEOUT": "Ollama hat die Antwortfrist überschritten.",
                        "OLLAMA_UNREACHABLE": "Contabo konnte Ollama nicht erreichen.",
                        "OLLAMA_HTTP_404": "Die vorgesehenen Ollama-Modelle standen nicht bereit.",
                        "OLLAMA_RESPONSE_INVALID": "Ollama lieferte keine gültige Reparaturentscheidung."}
            if receipt.get("decision_fallback_reason") in fallback:
                detail += " " + fallback[receipt["decision_fallback_reason"]]
    elif state == "AUDIT_REPAIR_RUNNING":
        active = "Der private Worker prüft die Aufnahme abschnittsweise mit dem lokalen Sprachmodell."
        milestone = "Volltext und Vergleich mit dem unabhängigen Transkript"
        action = "Keine. Der Worker hat den Prüfauftrag angenommen."
    elif reason == "NAMED_LISTENER_ACCEPTED":
        active = row["reviewer"] + " hat die vollständige Hörprüfung mit Frist übernommen."
        milestone = "Zeitmarkierter Hörbefund"
        action = "Keine. Der Orchestrator überwacht die zugesagte Frist."
    elif state == "LOCAL_REPAIR_PENDING":
        active = "Der Folgeauftrag steht in der privaten Warteschlange. Die Übernahme ist offen."
        if reason == "CHECKPOINT_TAKEOVER_REQUESTED":
            cause = "Der vorherige Worker endete vor dem Ergebnis."
            active = "Die Fortsetzung ab dem letzten geprüften Audioabschnitt wurde angefordert."
    else:
        active = "Kein bestätigter Reparaturworker arbeitet an diesem Schritt."
        action = "Einen erreichbaren Prüfer für die vollständige Originalaufnahme im Hörprüfauftrag benennen."
        milestone = "Annahme durch einen Prüfer mit verbindlicher Frist"
        alternative = "Der Hörprüfauftrag enthält Originalaufnahme und strittige Zeitmarken."
        if reason == "INDEPENDENT_WORDING_UNRESOLVED":
            detail = f"Die lokale Ersatzprüfung hat {row['segments_verified']} Abschnitte verarbeitet."
            cause = "Die tatsächlichen Lesarten stimmen im vollständigen Wortlaut weiterhin nicht sicher überein."
            alternative = "Eine neue Sprecheraufnahme aus dem freigegebenen Text, mit vollständiger Sprach- und Längenprüfung."
            action = "Keine. Der technische Folgeauftrag liegt beim Orchestrator."
            milestone = "Bestätigte Übernahme der Sprecherreparatur durch den Produktionsworker"
        elif reason in {"DURATION_WORKER_REQUIRED", "CHECKPOINT_IMPORT_REQUIRED", "SCOPED_VOICE_WORKER_REQUIRED"}:
            detail = "Der Hör- oder Sprachnachweis für die gesicherte Aufnahme liegt vor."
            cause = {"DURATION_WORKER_REQUIRED":"Die Aufnahme liegt außerhalb des verbindlichen Zeitfensters.",
                     "CHECKPOINT_IMPORT_REQUIRED":"Für den geprüften Audiostand ist die Fortsetzung der Produktion noch offen.",
                     "SCOPED_VOICE_WORKER_REQUIRED":"Der Hörbefund erfordert eine gezielte Korrektur der markierten Stellen."}[reason]
            action = "Die technische Fortsetzung liegt beim Orchestrator. Es fehlt ein angenommener Produktionsjob."
            milestone = "Bestätigte Annahme der gebundenen Folgearbeit"
            alternative = "Nur die im Befund bezeichnete Folgearbeit ist zulässig."
        elif reason in {"RECOVERY_CONSUMER_UNAVAILABLE","OFFLINE_EXECUTOR_OVERDUE"}:
            cause = "Die Annahme- oder Ausführungsfrist des privaten Workers ist überschritten."
            action = "Den privaten Contabo-Runner für diesen Auftrag wieder erreichbar machen."
            milestone = "Bestätigte Runner-Aktivität und übernommener Folgeauftrag"
        elif reason.startswith("REQUEST_"):
            cause = "Das dauerhafte Ausführungsbudget für diese lokale Ersatzprüfung ist gebunden oder ausgeschöpft."
        else:
            cause = "Die lokale Ersatzprüfung konnte den erforderlichen Nachweis nicht liefern (" + reason + ")."
    anchor = row.get("last_progress_at") or case["opened_at"]
    if state == "AUDIT_REPAIR_RUNNING":
        anchor = row["worker_heartbeat_at"]
    if row.get("queue_at") and state == "LOCAL_REPAIR_PENDING":
        anchor = row["queue_at"]
    if reason in {"RECOVERY_CONSUMER_UNAVAILABLE","OFFLINE_EXECUTOR_OVERDUE"}:
        anchor = row["deadline_at"]
    # Each unresolved missed information deadline produces one new notification, regardless of polling frequency.
    checked = datetime.fromisoformat(row["last_polled_at"])
    start = datetime.fromisoformat(anchor.replace("Z", "+00:00"))
    stopped = state in {"EXTERNAL_BLOCKER", "DETERMINISTIC_STOP"}
    interval = timedelta(hours=2) if stopped else timedelta(minutes=5)
    slot = max(0, int((checked - start) // interval))
    next_info = start + (slot + 1) * interval
    due = row.get("deadline_at")
    if due and datetime.fromisoformat(due) > checked:
        next_info = min(next_info, datetime.fromisoformat(due))
    decision = reason in {"INDEPENDENT_WORDING_UNRESOLVED","REVIEWER_ACCEPTANCE_REQUIRED",
        "REVIEW_OFFLINE_ENGINE_UNAVAILABLE","REVIEW_OFFLINE_RECOGNIZER_FAILED","REVIEW_OFFLINE_PROCESS_TIMEOUT",
        "REVIEW_OFFLINE_ENVIRONMENT_FAILED","REQUEST_OFFLINE_BUDGET_SPENT","REQUEST_OFFLINE_BUDGET_BOUND"}
    event.update(state=state, owner=row["owner"], reason=reason, diagnostic_operation="owned_voice_recovery",
        happened_at=(start + slot * interval).isoformat(), deadline_at=due, next_check_at=row["next_check_at"],
        worker_heartbeat_at=row.get("worker_heartbeat_at"), last_progress_at=row.get("last_progress_at"),
        next_info_at=next_info.isoformat(), cause=cause, done=detail, next=active, alternative=alternative,
        decision_required=action, user_action_required=state=="EXTERNAL_BLOCKER" and decision,
        next_proof=milestone, review_forecast=review_at)
    if row.get("executor_run_id"):
        event["executor_run_id"] = row["executor_run_id"]
    else:
        event.pop("executor_run_id",None)
    title = "Technischer Stopp" if state == "DETERMINISTIC_STOP" else "Blocker" if stopped else "Alternativroute"
    deadline_text = " bis " + berlin(due) if due and datetime.fromisoformat(due) > checked else ""
    run_line = f"Reparaturlauf: {row['executor_run_id']}" if row.get("executor_run_id") else "Ausführung: Übernahme noch nicht bestätigt"
    return "\n".join(["TAYVORIQ · " + title, "Thema: " + result.get("topic", result["request_id"]), run_line,
        "Stand: " + berlin(event["happened_at"]), "Sicher erledigt: " + detail, "Problem: " + cause,
        "Jetzt aktiv: " + active, "Alternative: " + alternative, "Nächster überprüfbarer Schritt: " + milestone + deadline_text,
        "Review-Prognose: " + review_at, "Nächste Nachricht spätestens: " + berlin(next_info.isoformat()), "Deine Aktion: " + action])
