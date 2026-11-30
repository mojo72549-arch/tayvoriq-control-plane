# Erklärgeschichten: Geschichte und Gegenwart

Das Profil `story_explainer_v1` produziert deutschsprachige Erklärgeschichten mit einer geplanten Länge von 90 bis 150 Sekunden. Der erste geprüfte Themenplan heißt **Wie die Eisenbahn unsere Uhrzeit veränderte** und enthält elf Szenen für etwa zwei Minuten.

## Start und Freigabe

Im Control Center öffnet **Erklärgeschichte** den verfügbaren Themenkatalog mit Sprechertext, Quellen und geplanter Länge. **Thema freigeben und produzieren** speichert einen dauerhaften, eindeutigen Produktionsauftrag. Der persönliche Zugang wird wie bisher über `/control` im privaten Telegram-Chat geöffnet.

In Telegram zeigen `/geschichte` und `/story` denselben Katalog. Eine Themenfreigabe wird an die konkrete Telegram-Nachricht gebunden. Wiederholtes Tippen erzeugt denselben Auftrag.

Die Videofreigabe bleibt eine eigene Entscheidung nach der Produktion. Sie verwendet den vorhandenen unveränderlichen Review-Beleg für beide Plattformfassungen. YouTube wird erst nach dieser Freigabe veröffentlicht. Für TikTok wird weiterhin das geprüfte Video mit Caption für den bestehenden manuellen Upload bereitgestellt.

Der neue Katalog enthält zunächst zwei redaktionell geprüfte Episoden: die gemeinsame Uhrzeit und den Containerverkehr. Die vorhandene Nachrichtenrecherche bleibt als eigener Weg erhalten. Beliebige neue Themen werden durch dieses Profil noch nicht automatisch recherchiert oder als geprüft ausgegeben.

## Gemeinsamer Auftrag

Control Center und Telegram schreiben nach `state/story-intents/`. Der Story-Dispatcher speichert daraus genau eine Datei unter `requests/story-*.json` und bindet den öffentlichen Contabo-Controller. Der private Worker übernimmt den Auftrag über die bestehende kanonische Warteschlange.

Profil, Sprechertext, Szenen, Quellen und geplanter Zeitrahmen sind über Plan-, Quellen- und Vertragshashes gebunden. Ein technischer Wiederanlauf behält diese Freigabe bei. Er darf keine andere Geschichte oder ungeprüfte Skriptänderung unterschieben.

Vor dem Rechnen prüft der private Worker eine frisch abgerufene Git-Version der Auftragsbindung. Ein veralteter Branch-Download kann dadurch keine falsche Zuordnung bestätigen. Ein laufender Vorgänger wird nicht verdrängt. Beim ausdrücklichen Wechsel von einem bereits gestoppten Auftrag wird dessen bisheriger Pointer unter `run-status/suspended-requests/` gesichert.

## Qualitäts- und Ausweichwege

| Teil | Primärer Weg | Ausweichweg und Grenze |
|---|---|---|
| Fakten und Skript | Geprüfter Katalog mit mindestens zwei Quellenursprüngen und belegten Szenenaussagen | Ein unvollständiger Plan wird vor der Produktion abgelehnt. Neue Inhalte benötigen einen geprüften Plan. |
| Sprecherstimme | Lokales Chatterbox mit gebundener Referenz; höchstens zwei Versuche pro Szene | Bei ausgeschöpftem lokalen Weg wird die komplette Sprecherfassung konsistent mit der vorhandenen deutschen Edge-Stimme erzeugt und erneut geprüft. |
| Spracherkennung | Lokales, fest versioniertes Whisper-Medium-Modell erhält ausschließlich die Aufnahme | Ein zweites unabhängiges Turbo-Modell kann den Befund prüfen. Der erwartete Text wird keinem Erkenner als Prompt gegeben. Ein offener Konflikt blockiert die Freigabe. |
| Bildmaterial | Pexels-Suche anhand des Szenenmotivs; Prüfung von drei tatsächlich beschnittenen Frames | Bei fehlendem Schlüssel, Limit, Netzfehler oder ungeeignetem Motiv wird die im freigegebenen Plan vorgesehene eigene erklärende Animation verwendet. |
| Export | 1080 × 1920, H.264/AAC, zeitgebundene Untertitel | Bestandene, quellgebundene Sprach- und Szenenergebnisse können wiederverwendet werden. Veränderte Abhängigkeiten erhalten einen anderen Cache-Schlüssel. |
| Telegram | Direkter Upload der geprüften Datei, auch beim Ersetzen einer Statusnachricht | Kann die reservierte Nachricht nicht geändert werden, gilt der bestehende neue Uploadweg. Ein unklar bestätigter neuer Versand wird nicht blind dupliziert. |
| Technischer Wiederanlauf | Bis zu drei gebundene Controller-Versuche | Höchstens zwei weitere Fortsetzungen nur bei neu nachgewiesenem Szenenfortschritt oder Übergang zur finalen Prüfung. Derselbe stehende Zwischenstand erneuert das Budget nicht. |

Die aktuelle Szenenprüfung schützt insbesondere Zahlen, ausgeschriebene deutsche Jahreszahlen, Verneinungen, kritische Begriffe und die letzten vier Wörter. Zusätzlich gilt eine normalisierte Textähnlichkeit von mindestens 0,985. Diese Prüfung erfolgt zuerst an der Aufnahme und erneut an den aus der fertigen MP4-Datei entnommenen Szenen.

Pexels-Material wird vor und nach dem Szenenexport auf das vorgesehene Motiv geprüft. Die finale Prüfung kontrolliert außerdem beide vollständigen Dateien auf Decodierbarkeit, Format, Länge, schwarze Bildintervalle und längere stille Abschnitte. Ein Roh-Render oder eine erreichbare Review-Seite allein ist kein Qualitätsnachweis.

## Live-Stand und Wiederverwendung

Der lokale Produzent schreibt seine tatsächliche Phase nach `progress.json` im Cache des gebundenen Auftrags. Eine private Bridge überträgt Szene, Phase und Heartbeat in das bestehende Fortschrittsformat unter `run-status/live/<controller>-1.json`. Der bestehende öffentliche Controller übernimmt diese Belege für Control Center und Telegram.

Sprach- und Szenendateien bleiben unter einem aus Request-ID und Quellenhash abgeleiteten Cache-Verzeichnis erhalten. Ein neuer Controller kann diese Arbeit wiederverwenden, muss die endgültigen Exporte und ihre Sprache aber trotzdem bestätigen. Die externe Fortschrittsanzeige ist kein Ersatz für den abschließenden Qualitätsbeleg.

Der Controller weckt nach einem bestätigten privaten Stopp ausdrücklich den zuständigen Story-Watchdog. Ein zusätzliches Signal vor dem Abschluss wird nur für den genau benannten Controller kurz abgeglichen. Die gespeicherte Dispatch-Absicht verhindert einen zweiten Start nach einer unklaren Annahmebestätigung.

## Belege und Betrieb

- Profil und Implementierung: `config/tayvoriq-story-profile.json`.
- Geprüfte Episoden: `config/story-episodes/`.
- Auftragsbindung: `.github/state/tayvoriq-active-production-request.json` und `requests/`.
- Wiederanlaufentscheidung: `state/story-recovery/<request>.json`.
- Private Abschlussbestätigung: `.automation/contabo-workers/<controller>.json` im Studio-Repository.
- Review: `job.json`, `story-evidence.json`, `publication_quality_gate.json`, `preapproval_ai_audit.json` und beide Plattformdateien.
- Die Hashbindung des Review-Pakets und die tatsächliche Telegram-Bestätigung sind vor `REVIEW_READY` erforderlich.

Die Dauer des Films ist von der Rechenzeit zu unterscheiden. Der erste echte CPU-Lauf benötigte für seine ersten beiden geprüften Sprachszenen jeweils ungefähr vier Minuten. Ein zehnminütiges Produktionsziel ist mit diesem gemessenen lokalen Sprachweg derzeit nicht belegt. Weitere Laufzeitoptimierung muss an diesen Messdaten und an den unveränderten Sprachprüfungen gemessen werden.

## Regressionsprüfungen

```sh
python3 -m unittest discover -s tests -p 'test_story*.py'
python3 tools/tayvoriq_orchestration_contract.py self-test
node --test tests/telegram-story.test.mjs
```

Die Studio-Implementierung hat zusätzliche Negativtests für ein falsches Jahr innerhalb einer ansonsten fast gleichen Aufnahme, fehlende Verneinung, abgebrochenes Satzende und veränderte kritische Namen. Die bestehenden Review-, Telegram-, Portfolio- und Veröffentlichungsprüfungen bleiben Teil der gemeinsamen Strecke.
