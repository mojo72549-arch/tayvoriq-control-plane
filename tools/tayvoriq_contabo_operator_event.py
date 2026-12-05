"""Render one durable Contabo lifecycle decision for both operator surfaces."""
import base64
import hashlib
import json
import os
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from tayvoriq_contabo_observation import CONTROL, api, mirror
from tayvoriq_tiktok_cta_repair import CALIBRATED, PLAIN, RESTART

OWNER = "TAYVORIQ-Produktionstechnik"


def build_event(result, dispatch_outcome=None):
    if result.get('review_rework'):
        from tayvoriq_review_rework import operator_event
        return operator_event(result)
    if result.get("review_delivery_only") and result.get("delivery_binding"):
        from tayvoriq_review_delivery_guard import operator_event
        return operator_event(result)
    if result.get("production_watchdog"):
        from tayvoriq_production_watchdog import operator_event
        return operator_event(result)
    repair = result.get("contabo_repair")
    if not repair:
        return None
    state = repair["state"]
    event = {key: repair[key] for key in ("request_id", "source_context_sha256", "controller_run_id", "worker_run_id")}
    event.update(schema="tayvoriq-contabo-operator-event-v1", state=state, owner=OWNER,
                 user_action_required=False, happened_at=repair.get("stopped_at") or repair.get("controller_ended_at"))
    timeout = repair.get("timeout")
    if timeout:
        event["happened_at"] = timeout["at"]
        event["cause"] = f"Die Reparatur wurde nach {timeout['seconds'] // 60} Minuten vom Gesamtlimit gestoppt."
        if timeout.get("repair_round"):
            event["cause"] += f" Zu diesem Zeitpunkt lief Bildkorrektur {timeout['repair_round']}."
    else:
        event["cause"] = "Die Produktion ist bei der Prüfung des Video-Zwischenstands stehen geblieben."
        if repair.get("voice_timeout_seconds"):
            event["cause"] = f"Die Sprachkorrektur wurde nach {repair['voice_timeout_seconds'] // 60} Minuten gestoppt."
    event["done"] = ("Der Zwischenstand ist für diesen Auftrag gesichert und die Prüfung hat offene Mängel gefunden."
                     if repair.get("artifact_id") else "Der Orchestrator hat den Stopp dem freigegebenen Auftrag zugeordnet.")
    if repair.get("attempt_used"):
        event["done"] += " Der einmal zugelassene Wiederanlauf wurde ausgeführt."
    if repair.get("voice_platforms_passed"):
        event["done"] += " Die Sprecherfassungen für YouTube und TikTok haben die Sprachprüfung bestanden."
    event["decision_required"] = "Die Produktionstechnik muss den Fehlernachweis prüfen und eine gezielte Korrektur bestätigen."
    if repair.get('failure_code') == 'AMBIGUOUS_SCENE_FRAME_BOUNDARY':
        event['cause'] = 'Die Szenenreparatur kann aus den gerundeten Laufzeiten keine eindeutigen Schnittgrenzen bestimmen.'
        event['decision_required'] = 'Die Produktionstechnik prüft die Rekonstruktion der ursprünglichen Schnittgrenzen.'
    if repair.get('failure_code') == 'REPEATED_SCENE_MOTIF':
        event['cause'] = 'Die Qualitätsprüfung beanstandet eine Bildwiederholung in TikTok-Szene 3.'
        event['decision_required'] = 'Die Clip-Auswahl muss bereits verwendetes Material ausschließen; nur Szene 3 benötigt eine neue Fassung.'
    if repair.get('failure_code') == 'VISUAL_SCORE_EXPLANATION_MISSING':
        event['cause'] = f"Die Bildprüfung nennt keine Mängel und meldet bestanden, vergibt aber nur {repair.get('visual_score')} von mindestens 78 Punkten."
        event['decision_required'] = 'Eine vollständige Prüfung mit begründetem Score muss die unveränderten Exporte bewerten; die widersprüchliche Antwort bleibt gesichert.'
    engineering = result.get('recovery_engineering') or {}
    if engineering.get('state') == 'ESCALATED' and engineering.get('issue_url'):
        event.update(state='TECHNICAL_ESCALATION', task_url=engineering['issue_url'],
                     next_check_at=result.get('next_check_at'),
                     next='Der technische Fehlerauftrag ist gespeichert: ' + engineering['issue_url'] +
                          ' Die geprüfte Codekorrektur und die gezielte Fortsetzung stehen noch aus.' +
                          ' Der Orchestrator gleicht den Stand beim regulären Fünf-Minuten-Abgleich und nach einer verifizierten Produktionsversion ab.')
    if state == "DIAGNOSTICS_REQUIRED":
        event["decision_required"] = "Die Produktionstechnik muss das Diagnoseartefakt des gestoppten Versuchs verifizieren."
    elif state == "AWAITING_VERIFIED_SCENE_FIX":
        scenes = ", ".join(f"{'TikTok' if row['platform'] == 'tiktok' else 'YouTube'}-Szene {row['scene']}"
                           for row in repair["scenes"])
        event["decision_required"] = (f"Die Produktionstechnik muss eine Reparatur für {scenes} "
                                      "ab dem gesicherten Zwischenstand prüfen und bestätigen.")
    elif state == "AWAITING_VERIFIED_PADDING_FIX":
        platform = "YouTube" if repair["platform"] == "youtube_shorts" else "TikTok"
        event["cause"] = f"Das Bildaudit ist bestanden. Die finale Mixprüfung beanstandet einen stummen Abschnitt bei {platform}."
        event["decision_required"] = f"Die Produktionstechnik prüft einen begrenzten Schnitt am stummen Ende von {platform}."
    if repair.get("repair_kind") == "EDITORIAL_CHECKPOINT_REPAIR":
        event["cause"] = "Im gesprochenen Text fehlen belegte Kernaussagen des freigegebenen Themas."
        event["done"] = "Der gespeicherte Text und die Quellen sind geprüft. Die bisherige Stimme kann für den korrigierten Text nicht wiederverwendet werden."
        event["decision_required"] = "Die Produktionstechnik prüft die Inhaltskorrektur mit neuer Stimme, Untertiteln und abschließender Qualitätsprüfung."
    if repair.get("repair_kind") == "EDITORIAL_CPU_TECHNICAL_CONTINUATION":
        event["cause"] = "Die neue Sprecheraufnahme wurde durch ihr Rechenzeitlimit gestoppt."
        event["done"] = "Der Inhaltsplan und der ursprüngliche Zwischenstand bleiben unverändert gesichert. Es liegt noch kein neuer fertiger Film vor."
        event["decision_required"] = "Die Produktionstechnik muss eine einmalige technische Fortsetzung mit passender Rechenzeit und unveränderten Qualitätsprüfungen verifizieren."
        if state == "EDITORIAL_CPU_DIAGNOSTICS_REQUIRED":
            event["cause"] = "Der neue Sprachversuch ist gestoppt; sein genauer technischer Fehlernachweis fehlt noch."
        if state == "RECOVERY_EXHAUSTED":
            # The consumed continuation can fail for a different reason than its parent.
            event["cause"] = "Die technische Fortsetzung ist fehlgeschlagen; der genaue Fehler dieses neuen Versuchs ist noch nicht verifiziert."
            event["decision_required"] = "Die einmalige technische Fortsetzung ist beendet. Die Produktionstechnik muss den neuen Fehler prüfen."
    if repair.get("repair_kind") == "CALIBRATED_NATIVE_EDITORIAL_DELIVERY":
        event["cause"] = "Die vollständige Sprecheraufnahme war für die freigegebene Filmlänge zu kurz."
        event["done"] = "Die gemessene Sprechgeschwindigkeit dient der Textplanung. Quellen, ursprünglicher Zwischenstand und bisherige Versuche bleiben gesichert."
        event["decision_required"] = "Die Produktionstechnik muss den ergänzten Text mit neuer Stimme, Untertiteln und unveränderten abschließenden Qualitätsprüfungen verifizieren."
        if state == "CALIBRATED_NATIVE_RATE_DIAGNOSTICS_REQUIRED":
            event["cause"] = "Der Nachweis zur gemessenen Sprecheraufnahme ist noch nicht verifiziert."
            event["done"] = "Die Quellen, der ursprüngliche Zwischenstand und die bisherigen Versuche bleiben gesichert."
            event["decision_required"] = "Die Produktionstechnik muss den vollständigen Diagnose- und Sprachnachweis verifizieren."
        if state == "RECOVERY_EXHAUSTED":
            event["cause"] = "Die Produktion mit dem neu berechneten Sprechertext ist fehlgeschlagen; der genaue Fehler ist noch nicht verifiziert."
            event["decision_required"] = "Dieser einmalige Lieferlauf ist beendet. Die Produktionstechnik muss seinen Fehlernachweis prüfen."
    if repair.get("repair_kind") == "CALIBRATED_NATIVE_BOOTSTRAP_CONTINUATION":
        event["done"] = "Die Quellen, der ursprüngliche Zwischenstand, der berechnete Sprechertext und alle bisherigen Versuche bleiben unverändert gesichert."
        event["decision_required"] = "Die Produktionstechnik muss die korrigierte Ausführungsbindung und eine separat gebundene technische Fortsetzung verifizieren."
        if repair.get("zero_generation_verified") is True:
            event["cause"] = "Der Lieferlauf wurde vor der ersten Sprecheraufnahme durch eine fehlende technische Ausführungsbindung gestoppt."
            event["done"] += " In diesem gestoppten Lauf wurde keine neue Sprecheraufnahme erzeugt."
        if state == "RETRY_ELIGIBLE":
            event["decision_required"] = "Die verifizierte einmalige technische Fortsetzung muss über den bestehenden Controller eingeplant werden."
        if state == "RECOVERY_EXHAUSTED":
            event["cause"] = "Die einmalige technische Fortsetzung des Lieferlaufs ist fehlgeschlagen; ihr genauer Fehler ist noch nicht verifiziert."
            event["decision_required"] = "Diese technische Fortsetzung ist beendet. Die Produktionstechnik muss ihren Fehlernachweis prüfen."
    if repair.get("repair_kind") == "NATIVE_SPEECH_COMPLETENESS_REPAIR":
        event["cause"] = "Die gesicherte Sprecheraufnahme ist zu kurz; eine lokale Sprachanalyse weist auf ausgelassene Textteile hin."
        event["done"] = "Der vollständige freigegebene Sprechertext, die Quellen, der Zwischenstand und alle bisherigen Versuche bleiben unverändert gesichert."
        event["decision_required"] = "Die Produktionstechnik muss eine gezielte Korrektur der nativen Sprachausgabe mit vollständiger Text- und Qualitätsprüfung verifizieren."
        if state == "RETRY_ELIGIBLE":
            event["decision_required"] = "Die verifizierte einmalige Sprachkorrektur muss über den bestehenden Controller eingeplant werden."
        if state == "RECOVERY_EXHAUSTED":
            event["cause"] = "Die einmalige Korrektur der nativen Sprachausgabe ist fehlgeschlagen; ihr genauer Fehler ist noch nicht verifiziert."
            event["decision_required"] = "Dieser zusätzliche Sprachversuch ist beendet. Die Produktionstechnik muss seinen Fehlernachweis prüfen."
    if (state == "RECOVERY_EXHAUSTED" and repair.get("repair_kind") in {
            "EDITORIAL_CPU_TECHNICAL_CONTINUATION", "CALIBRATED_NATIVE_EDITORIAL_DELIVERY",
            "CALIBRATED_NATIVE_BOOTSTRAP_CONTINUATION", "NATIVE_SPEECH_COMPLETENESS_REPAIR"}):
        if repair.get("diagnostic_state") == "VERIFIED":
            event["cause"] = "Die Produktion ist fehlgeschlagen. Der Fehlernachweis des neuen Versuchs ist gespeichert."
            event["decision_required"] = "Die Produktionstechnik muss anhand des gespeicherten Fehlernachweises eine gezielte Korrektur verifizieren."
            if repair.get("failure_code") == "NATIVE_DURATION_OUTSIDE_TARGET" and repair.get("voice_duration_seconds"):
                measured, minimum, maximum = (f"{repair[key]:g}".replace(".", ",") for key in
                    ("voice_duration_seconds", "minimum_voice_duration_seconds", "maximum_voice_duration_seconds"))
                event["cause"] = (f"Die neue Sprecheraufnahme dauert {measured} Sekunden. "
                                  f"Die unveränderte Längenprüfung verlangt {minimum} bis {maximum} Sekunden.")
                event["decision_required"] = ("Die Produktionstechnik muss zuerst die vollständige Wiedergabe des "
                    "gesicherten Sprechertexts einschließlich Zahlen und Satzende prüfen. Erst danach "
                    "dürfen Sprechgeschwindigkeit und Textlänge bewertet und gezielt korrigiert werden.")
                if (repair.get("voice_failure_classification") == "NATIVE_UTTERANCE_INCOMPLETE"
                        and repair.get("voice_completeness_state") == "INCOMPLETE"):
                    event["cause"] += " Die Sprachprüfung weist auf ausgelassene Textteile hin."
                    event["decision_required"] = ("Die Produktionstechnik muss zuerst die vollständige Wiedergabe "
                        "des gesicherten Sprechertexts wiederherstellen und prüfen. Die unvollständige "
                        "Aufnahme darf keine neue Sprechgeschwindigkeit für die Textplanung begründen.")
            event["failure_code"] = repair.get("failure_code")
            event["failure_evidence"] = repair.get("failure_evidence")
        elif repair.get("diagnostic_error_code"):
            event["decision_required"] = "Die Produktionstechnik muss den fehlenden oder ungültigen Fehlernachweis des neuen Versuchs wiederherstellen."
    if repair.get("repair_kind") == "PRE_VOICE_RESTART":
        event["cause"] = f"Die Sprecheraufnahme hat dreimal das Zeitlimit von {repair['voice_timeout_seconds']} Sekunden erreicht."
        event["done"] = "Thema und Quellen sind bestätigt. Für den gestoppten Versuch fehlt ein vollständiger Produktionszwischenstand."
        if repair.get("checked_pre_voice_platforms"):
            event["done"] = "Thema, Quellen und der geprüfte Produktionsplan vor der Sprachaufnahme sind gesichert."
        event["decision_required"] = "Der Orchestrator prüft eine Version, die den geprüften Produktionsplan vor der Sprachaufnahme sichert."
        if state == "RETRY_ELIGIBLE":
            event["decision_required"] = "Der Orchestrator übergibt den freigegebenen Auftrag einmalig an die verifizierte Produktionsversion."
        if state == "RECOVERY_EXHAUSTED":
            event["decision_required"] = "Die Produktionstechnik prüft den erneuten Sprachfehler anhand des Diagnosepakets."
        if repair.get("checked_pre_voice_platforms"):
            event["decision_required"] = "Die Produktionstechnik prüft die Fortsetzung am gesicherten Produktionsplan mit einem passenden lokalen Sprechermodell."
    if repair.get("repair_kind") == "PRE_VOICE_CTA_REPAIR":
        event["cause"] = f'Die Sprachprüfung für TikTok erkannte „{repair["recognized_cta"]}“ statt „{repair["required_cta"]}“.'
        event["done"] = "Die geprüften Produktionspläne für YouTube und TikTok liegen vor."
        event["decision_required"] = "Die Produktionstechnik muss den TikTok-Schlusssatz gezielt neu aufnehmen und prüfen."
        task = result.get("tiktok_cta_repair") or {}
        if task.get("executor_run_id"):
            event["executor_run_id"] = task["executor_run_id"]
        if task.get("next_check_at"):
            event["next_check_at"] = task["next_check_at"]
        if task.get("status") in {"QUEUED", "RUNNING", "SUCCEEDED", "FAILED", "UNCONFIRMED"}:
            event["owner"] = "Sprachreparatur auf Contabo"
            event["state"] = result["state"]
            event["next"] = {
                "QUEUED": "Die Neuaufnahme des TikTok-Schlusssatzes ist eingeplant. Contabo übernimmt den Auftrag.",
                "RUNNING": "Contabo nimmt den TikTok-Schlusssatz neu auf und prüft die Aufnahme unabhängig.",
                "SUCCEEDED": "Der TikTok-Schlusssatz ist neu aufgenommen und unabhängig bestätigt. Für die Freigabe fehlen eine geprüfte durchgehende Sprecheraufnahme und der vollständige Videoexport.",
                "FAILED": "Die gezielte Neuaufnahme konnte nicht bestätigt werden. Der Worker hat den Fehlernachweis gespeichert.",
                "UNCONFIRMED": "Der Orchestrator kann die Einplanung des Sprachreparaturjobs gerade nicht bestätigen.",
            }[task["status"]]
            if task.get("profile") == CALIBRATED:
                if task["status"] == "QUEUED":
                    event["next"] = "Der Orchestrator hat die Neuaufnahme mit dem kalibrierten Chatterbox-Profil eingeplant."
                elif task["status"] == "RUNNING":
                    event["next"] = "Contabo nimmt den TikTok-Schlusssatz mit dem kalibrierten Chatterbox-Profil neu auf und prüft ihn unabhängig."
            if task.get("profile") == PLAIN and task["status"] in {"QUEUED", "RUNNING"}:
                event["next"] = "Contabo prüft eine kürzere TikTok-Schlussformulierung für den Wiederanlauf der Videoproduktion."
            if task.get("profile") == PLAIN and task["status"] == "SUCCEEDED":
                event["next"] = "Die kürzere TikTok-Schlussformulierung ist unabhängig bestätigt. Der Orchestrator wartet auf die geprüfte Produktionsversion für die Fortsetzung."
            if task["status"] == "FAILED" and task.get("error") == "CTA_REPAIR_WORDING_NOT_VERIFIED":
                event["next"] = "Die unabhängige Sprachprüfung hat den vollständigen TikTok-Schlusssatz auch im Ausweichversuch nicht bestätigt."
            if task["status"] == "FAILED" and task.get("error") == "CTA_REPAIR_SYNTHESIS_UNAVAILABLE":
                event["next"] = "Contabo konnte im Ausweichversuch keine Sprecheraufnahme für die Sprachprüfung erzeugen."
            event.pop("decision_required")
    if repair.get("repair_kind") == RESTART:
        event["cause"] = "Die kürzere TikTok-Schlussformulierung hat die unabhängige Sprachprüfung bestanden."
        event["done"] = "Die geprüften Produktionspläne für YouTube und TikTok liegen vor."
        event["decision_required"] = "Der Orchestrator setzt den freigegebenen Auftrag aus den gesicherten Produktionsplänen fort."
        event["next"] = event["decision_required"]
    if repair.get("repair_kind") == "EV_VISUAL_CHECKPOINT_RECOVERY":
        event["cause"] = "Die Bildkorrektur für beide Plattformfassungen hat ihr Zeitlimit von 15 Minuten erreicht."
        event["done"] = "Die beiden Videozwischenstände und die Sprecheraufnahmen sind gesichert."
        event["decision_required"] = "Der Orchestrator wartet auf die geprüfte Fassung der Bildkorrektur für Elektroautos, Hybride und Ladepunkte."
        if state == "RETRY_ELIGIBLE":
            event["decision_required"] = "Der Orchestrator führt die Bildkorrektur am gesicherten Stand mit mehr Renderzeit fort und prüft beide Exporte erneut."
        event["next"] = event["decision_required"]
    if repair.get("repair_kind") == "VOICE_REVIEW_REVISION":
        event["cause"] = repair.get("failure_reason") or "Die Tonkorrektur für dieses Video ist stehen geblieben."
        event["done"] = "Die beiden Master mit dem freigegebenen Text und Bildschnitt sind gesichert."
        event["decision_required"] = "Die Produktionstechnik prüft den Fehler im Tonauftrag."
        event["next"] = event["decision_required"]
    if "ev_two_scene_plan_verified" in repair:
        event["cause"] = "Die Prüfung der gesicherten Exporte hat zwei unpassende TikTok-Motive gefunden."
        event["done"] = "Die Sprecheraufnahmen beider Fassungen haben ihre Prüfung bestanden."
        event["decision_required"] = "Der Orchestrator wartet auf die geprüfte Korrektur für die TikTok-Szenen 1 und 3."
        if repair["ev_two_scene_plan_verified"]:
            event["decision_required"] = "Der Orchestrator lässt die TikTok-Szenen 1 und 3 ersetzen und beide Exporte erneut prüfen."
        event["next"] = event["decision_required"]
    if result.get("dispatch_verified") or result.get("reason") == "CONTABO_REPAIR_RUN_DISPATCHED":
        executor = result.get("executor_run_id") or (result.get("last_dispatch") or {}).get("executor_run_id")
        if executor:
            event.update(state="RECOVERY_DISPATCHED", executor_run_id=int(executor),
                         next=f"Ein gezielter Reparaturlauf ist eingeplant (Run {executor}).")
            event.pop("decision_required")
    if "next" not in event:
        event["next"] = "Es ist kein Reparaturjob eingeplant. " + event["decision_required"]
        if state == "RETRY_ELIGIBLE" and dispatch_outcome == "failure":
            event["next"] = ("Die Einplanung ließ sich nicht bestätigen. "
                             "Die Produktionstechnik muss den vorgesehenen Reparaturlauf abgleichen.")
            event["decision_required"] = "Abgleichen, ob GitHub den vorgesehenen Reparaturlauf angenommen hat."
        if result.get("reason") == "CONTABO_REPAIR_HANDOFF_TIMEOUT":
            event["decision_required"] = "Prüfen, warum der bestätigte Reparaturlauf den Auftrag nicht übernommen hat."
            event["next"] = ("GitHub hat den Reparaturlauf angenommen. Die Übernahme wurde innerhalb von zehn Minuten "
                             "nicht bestätigt. " + event["decision_required"])
    closing = "Für dich ist keine Aktion nötig."
    adjudication = bool(result.get("native_voice_adjudication_job"))
    corroboration = bool(result.get("native_voice_corroboration_job"))
    diagnostic = result.get("native_voice_adjudication" if adjudication else
                            "native_voice_corroboration" if corroboration else "native_voice_diagnostic")
    if result.get("native_voice_diagnostic_job") and isinstance(diagnostic, dict):
        status = diagnostic.get("status")
        # The production stop is historical context, not the time at which a
        # later accepted diagnosis started or finished. No polling clock enters
        # this event's identity.
        event["stopped_at"] = repair.get("stopped_at") or repair.get("controller_ended_at")
        event["happened_at"] = (diagnostic.get("completed_at") or diagnostic.get("checked_at")
            if status in {"COMPLETED", "BLOCKED"} else
            diagnostic.get("started_at") or diagnostic.get("checked_at") if status == "RUNNING" else
            diagnostic.get("checked_at") if status == "RETRY_PENDING" else diagnostic.get("queued_at"))
        if diagnostic.get("queue_verified") is not True:
            event["happened_at"] = None
        event.update(state=result.get("state", "DIAGNOSTIC_REQUIRED"), owner="TAYVORIQ Agent Orchestrator V2",
            decision_owner="tayvoriq-agent-orchestrator-v2", diagnostic_only=True,
            cause="Die vollständige Sprachprüfung konnte wegen eines fehlenden lokalen Prüfmodells nicht ausgeführt werden.",
            next_check_at=diagnostic.get("next_check_at") if diagnostic.get("queue_verified") is True else None)
        if corroboration:
            event["cause"] = "Die lokale Prüfung der gesamten Sprecheraufnahme hat noch Abweichungen im Sprachnachweis ergeben."
            event["diagnostic_operation"] = "independent_full_recording_corroboration"
        if adjudication:
            event["cause"] = "Zwei vollständige Prüfungen der gespeicherten Aufnahme haben eine Sprachabweichung noch nicht eindeutig geklärt."
            event["diagnostic_operation"] = "independent_full_recording_adjudication"
        event.pop("executor_run_id", None)
        if diagnostic.get("queue_verified") is True and status in {"QUEUED", "RETRY_PENDING"}:
            event["next"] = ("Der Orchestrator hat die Prüfung der gespeicherten Aufnahme verbindlich eingeplant. "
                "Der lokale Diagnose-Worker übernimmt sie; sein automatischer Abgleich erfolgt alle fünf Minuten.")
            if status == "RETRY_PENDING":
                event["next"] = ("Der erste Diagnoseversuch konnte wegen eines vorübergehenden technischen Fehlers nicht abschließen. "
                    "Ein begrenzter weiterer Prüflauf ist über den bestehenden automatischen Abgleich eingeplant.")
            if corroboration:
                event["next"] = ("Der Orchestrator hat genau eine unabhängige Prüfung der gesamten gespeicherten Aufnahme "
                    "verbindlich eingeplant. Der Diagnose-Worker übernimmt sie über seinen automatischen Abgleich alle fünf Minuten.")
            if adjudication:
                event["next"] = ("Der Orchestrator hat genau eine abschließende Prüfung der gesamten Originalaufnahme durch eine andere "
                    "Modellfamilie verbindlich eingeplant. Sie erhält keinen vorgegebenen Sprechertext und erzeugt keine neue Aufnahme.")
            event.pop("decision_required", None)
        elif diagnostic.get("queue_verified") is True and status == "RUNNING":
            event["executor_run_id"] = diagnostic["executor_run_id"]
            event["next"] = f"Die Prüfung der vorhandenen Aufnahme läuft (Run {diagnostic['executor_run_id']}). Dabei wird keine neue Sprecheraufnahme erzeugt."
            if corroboration:
                event["next"] = f"Die unabhängige Prüfung der gesamten vorhandenen Aufnahme läuft (Run {diagnostic['executor_run_id']}). Dabei wird keine neue Sprecheraufnahme erzeugt."
            if adjudication:
                event["next"] = f"Die abschließende unabhängige Prüfung der gesamten Originalaufnahme läuft (Run {diagnostic['executor_run_id']}). Es wird keine neue Sprecheraufnahme erzeugt."
            event.pop("decision_required", None)
        elif diagnostic.get("queue_verified") is True and status == "COMPLETED":
            completeness = diagnostic.get("voice_completeness_state", "UNVERIFIED")
            event.update(executor_run_id=diagnostic["executor_run_id"], voice_completeness_state=completeness,
                         cause="Die erneute Prüfung der gespeicherten Sprecheraufnahme ist abgeschlossen.")
            if corroboration:
                event["cause"] = "Die unabhängige Prüfung der gesamten gespeicherten Sprecheraufnahme ist abgeschlossen."
            if adjudication:
                event["cause"] = "Die abschließende unabhängige Prüfung der gesamten Originalaufnahme ist abgeschlossen."
            event["decision_required"] = {
                "COMPLETE": "Der Orchestrator muss anhand der vollständigen Aufnahme die gezielte Längenkorrektur verifizieren und einplanen.",
                "INCOMPLETE": "Der Orchestrator muss die ausgelassenen Textteile gezielt korrigieren und die vollständige Wiedergabe erneut prüfen.",
            }.get(completeness, "Der Orchestrator muss die verbleibende Abweichung im Sprachnachweis auflösen, bevor Tempo oder Textlänge geändert werden.")
            event["next"] = event["decision_required"]
            closing = "Die Diagnose erteilt keine Video- oder Veröffentlichungsfreigabe. Die technische Folgeentscheidung ist noch offen."
            if adjudication and completeness != "COMPLETE":
                event.update(owner=OWNER, automatic_diagnostic_budget_exhausted=True,
                    decision_required="Die Produktionstechnik muss die verbleibende Sprachabweichung fachlich prüfen. Weitere automatische Sprachanalysen sind nicht freigegeben.")
                event["next"] = "Die Produktion bleibt angehalten. " + event["decision_required"]
        else:
            if diagnostic.get("executor_run_id"):
                event["executor_run_id"] = diagnostic["executor_run_id"]
            event["decision_required"] = "Der Orchestrator muss die gebundene Diagnoseausführung wiederherstellen und ihre Annahme bestätigen."
            if corroboration and status == "BLOCKED":
                event["decision_required"] = "Der Orchestrator muss den Fehlernachweis des einmaligen unabhängigen Prüfversuchs auswerten. Ein weiterer Anbieteraufruf ist nicht freigegeben."
            if adjudication and status == "BLOCKED":
                event.update(owner=OWNER, automatic_diagnostic_budget_exhausted=True,
                    decision_required="Die Produktionstechnik muss den Fehlernachweis des abschließenden Prüfversuchs auswerten. Ein weiterer Anbieteraufruf ist nicht freigegeben.")
            event["next"] = ("Die Diagnose ist blockiert. " if status == "BLOCKED" else "Die Einplanung der Diagnose ist noch nicht bestätigt. ") + event["decision_required"]
            event["next_check_at"] = None
            closing = "Die Produktion bleibt angehalten; ein weiterer Prüflauf ist noch nicht bestätigt."
    case = result.get("voice_engineering")
    if case:
        event.update(state=result["state"], owner=OWNER, decision_owner="tayvoriq-agent-orchestrator-v2",
                     diagnostic_operation="retained_voice_engineering_review", happened_at=case["opened_at"],
                     engineering_run_id=case["engineering_run_id"], case_url=case["case_url"], ticket_url=case["ticket_url"],
                     next_check_at=result.get("next_check_at"), user_action_required=False,
                     cause="Die Produktionstechnik hat die Originalaufnahme, den Sprechertext und die beiden Prüfberichte abgeglichen.")
        event["done"] = ("Der abschließende automatische Versuch endete ohne Transkript."
                         if not case["final_transcript_present"] else
                         "Der abschließende Prüfversuch hat die Sprachabweichung offengelassen.")
        event["decision_required"] = "Die Produktionstechnik muss den hörbaren Wortlaut der Originalaufnahme bestätigen oder die abweichende Stelle mit Zeitmarke melden."
        event["next"] = "Der Hörprüfauftrag liegt in der Arbeitsliste der Produktionstechnik. Aufnahme und Befundformular sind im Auftrag verlinkt. " + case["ticket_url"]
        closing = "Der Orchestrator prüft den Eingang beim regulären Fünf-Minuten-Abgleich. Ein Termin für die Videofreigabe ist offen."
        if result.get("reason") == "VOICE_ENGINEERING_REPORT_NEEDS_CORRECTION":
            event["next"] = "Der abgegebene Hörbefund ist unvollständig. Die Produktionstechnik ergänzt ihn im Auftrag " + case["case_url"]
        elif case.get("followup_kind"):
            event["happened_at"] = case["reviewed_at"]
            event["done"] = "Der Hörbefund liegt vor und ist an diese Originalaufnahme gebunden."
            event["decision_required"] = ("Die Produktionstechnik prüft die Aufnahme gegen das Zielfenster."
                if case["followup_kind"] == "NATIVE_DURATION_ENGINEERING" else
                "Die Produktionstechnik prüft die örtlich begrenzte Sprachkorrektur für die dokumentierten Zeitmarken.")
            event["next"] = event["decision_required"] + " Der technische Folgeauftrag ist gespeichert: " + case["case_url"]
            closing = "Ein neuer Produktionslauf benötigt eine bestätigte Übernahme des Folgeauftrags."
    elif result.get("state") == "VOICE_ENGINEERING_AWAITING_RECEIPT":
        event.update(state=result["state"], next_check_at=result.get("next_check_at"), owner=OWNER,
                     cause="Die automatische Sprachprüfung ist beendet. Der fachliche Hörbefund steht aus.",
                     decision_required="Die Produktionstechnik muss die Annahme des Prüfauftrags bestätigen.",
                     next="Der Orchestrator gleicht die Bestätigung mit dem privaten Produktionssystem ab.")
        closing = "Die Annahme des Prüfauftrags steht aus."
    elif result.get("state") == "VOICE_ENGINEERING_HANDOFF_FAILED":
        event.update(state=result["state"], next_check_at=result.get("next_check_at"), owner=OWNER,
                     cause="Die Übergabe der gesicherten Aufnahme an die Produktionstechnik ist fehlgeschlagen.",
                     decision_required="Der Orchestrator muss die Annahme des Hörprüfauftrags bestätigen.",
                     next="Der Orchestrator wiederholt die technische Übergabe beim regulären Fünf-Minuten-Abgleich.")
        closing = "Der Produktionslauf ist angehalten."
    text = None
    if result.get("owned_recovery"):
        from tayvoriq_owned_recovery_notice import project
        text = project(event, result)
    # A new polling deadline is not a new operator event or Telegram transition.
    identity = json.dumps({key: value for key, value in event.items() if key != "next_check_at"}, sort_keys=True, ensure_ascii=False).encode()
    event["id"] = hashlib.sha256(identity).hexdigest()
    event["text"] = text or "\n".join((event["cause"], event["done"], event["next"], closing))
    return event


def notify(event, token, bot, chat, *, fetch=api, save=mirror, open_response=urlopen):
    """Update the already confirmed Telegram stop message from the saved event."""
    run = event["controller_run_id"]
    path = f"run-status/contabo/notifications/{run}.json"
    try:
        current = json.loads(base64.b64decode(fetch(CONTROL, path, token)["content"]))
    except HTTPError as error:
        if error.code == 404 and event.get("diagnostic_operation") in {"owned_voice_recovery","production_watchdog","review_delivery_recovery","review_rework"}:
            current = {}
        elif error.code == 404:
            return False
        else:
            raise
    if event.get("diagnostic_operation") in {"owned_voice_recovery","production_watchdog","review_delivery_recovery","review_rework"}:
        from tayvoriq_notification_outbox import deliver
        matched = all(current.get(k)==event[k] for k in ("request_id","source_context_sha256","controller_run_id"))
        parent = current.get("telegram_message_id") if matched else None
        if current and not matched:
            return False
        done = deliver(event, parent, token, bot, chat, fetch=fetch, http=open_response)
        if done.get("status")=="DELIVERED" and current:
            save(path, {**current,"operator_event_id":event["id"],
                        "operator_message_id":done["message_id"],"operator_confirmed_at":done["confirmed_at"]}, token)
        return done.get("status")=="DELIVERED"
    if (any(current.get(key) != event[key] for key in ("request_id", "source_context_sha256", "controller_run_id"))
            or current.get("phase_key") != "terminal:FAILED"
            or type(current.get("telegram_message_id")) is not int):
        return False
    if current.get("operator_event_id") == event["id"]:
        return True
    body = {"chat_id": chat, "message_id": current["telegram_message_id"],
            "text": f"TAYVORIQ · Update zur Reparatur\nAuftrag: {event['request_id']}\n\n{event['text']}\n"
                    "Live-Stand: https://tayvoriq-control-center.vercel.app",
            "disable_web_page_preview": True}
    request = Request(f"https://api.telegram.org/bot{bot}/editMessageText", data=json.dumps(body).encode(),
                      headers={"Content-Type": "application/json"})
    try:
        with open_response(request, timeout=15) as response:
            result = json.load(response)
        if not result.get("ok") or result.get("result", {}).get("message_id") != body["message_id"]:
            raise RuntimeError("Telegram did not confirm the repair update")
    except HTTPError as error:
        # A previous process can have updated Telegram before saving the receipt.
        if error.code != 400 or "message is not modified" not in json.load(error).get("description", ""):
            raise
    save(path, {**current, "operator_event_id": event["id"]}, token)
    return True


if __name__ == "__main__":
    lifecycle = json.loads(Path(".github/state/tayvoriq-lifecycle-decision.json").read_text())
    event = lifecycle.get("operator_event")
    if event:
        notify(event, os.environ["GH_TOKEN"], os.environ["TELEGRAM_BOT_TOKEN"], os.environ["TELEGRAM_CHAT_ID"])
