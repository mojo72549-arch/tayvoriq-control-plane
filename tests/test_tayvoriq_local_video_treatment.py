import json
import os
import os
import subprocess
import sys
import unittest
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import tayvoriq_agent_hf_v2 as hf
from tayvoriq_orchestration_contract import create_from_telegram, validate


# Model replies are fixtures. The source packets and approval pipeline are the originals.
CASES = {
    '3888-trend-2': (
        'Der Stuttgarter Mietspiegel weist im Mittel 11,83 Euro pro Quadratmeter aus. '
        'Die Vergleichsmiete stieg binnen zwei Jahren um 6,1 Prozent. Für Baden-Württemberg nennt die Stadt '
        'dagegen 4,6 Prozent bei den Nettokaltmieten. Doch wie der Mietspiegel den Wohnwert erfasst, '
        'kritisieren Haus und Grund und Mitglieder des Gemeinderats.',
        'BEFORE_AFTER', 'DOCUMENTARY_REFERENCE', 'Stuttgarter Mietspiegel mit Vergleichsmiete pro Quadratmeter',
        'Die Vergleichsmiete stieg binnen zwei Jahren um 6,1 Prozent.'),
    '3751-trend-1': (
        'Bei Aldi und Lidl kostet ein Stück Butter jetzt weniger als einen Euro. '
        'Noch vor einem Jahr zahlten Verbraucher für 250 Gramm Butter 2,39 Euro. '
        'Die Händler verweisen auf gesunkene Einkaufspreise. Der Bauernverband kritisiert die Senkung '
        'aber als Ohrfeige für Milchbauern, während der Butterpreis im Regal fällt.',
        'MECHANISM', 'DOCUMENTARY_REFERENCE', 'Butter im Regal von Aldi oder Lidl',
        'Die Händler verweisen auf gesunkene Einkaufspreise.'),
    '3728-trend-1': (
        'Flixtrain und DB lassen sich bald gemeinsam buchen. Doch die gemeinsame Buchung bringt keine '
        'durchgehenden Fahrgastrechte mit sich. Für kombinierte Verbindungen entstehen zwei getrennte '
        'Fahrscheine und Beförderungsverträge. Wer den Anschluss verpasst, kann deshalb nicht automatisch '
        'mit jedem anderen Zug weiterfahren. Die Fahrgastrechte gelten für den jeweiligen Vertrag.',
        'CONSEQUENCE', 'DOCUMENTARY_REFERENCE', 'Flixtrain im DB Navigator auf dem Smartphone',
        'Die Fahrgastrechte gelten für den jeweiligen Vertrag.'),
    '3821-trend-1': (
        'SAP erwägt den Abbau von mehr als 10.000 Stellen. Der Softwarekonzern bereitet laut einem '
        'Medienbericht offenbar einen Plan für den weltweiten Stellenabbau vor. Die Ausrichtung auf KI '
        'spielt dabei eine Rolle. Doch ob die Zahl der Mitarbeiter nach dem möglichen Abbau wirklich '
        'kleiner sein wird, bleibt offen.',
        'EVIDENCE_CHECK', 'DOCUMENTARY_REFERENCE', 'Softwarekonzern SAP mit sichtbarem Firmenlogo',
        'SAP erwägt den Abbau von mehr als 10.000 Stellen.'),
}


def example(key):
    released = json.loads((ROOT / f'requests/telegram-{key}.json').read_text())
    context = released['source_context']
    candidate = {**context['retention_v5'], 'title': released['topic'], 'trend_scope': released['trend_scope'],
                 'criteria': dict.fromkeys(('aktualitaet', 'viralitaet', 'tayvoriq_passung', 'quellenqualitaet', 'visuell'), 90),
                 'sources': [{**s, 'source_id': f'S{i:03d}'} for i, s in enumerate(context['sources'][:2], 1)],
                 'content_angle': released['content_angle'], 'fallback_editorial_answers': context['fallback_editorial_answers'],
                 '_retrieved_regional_assessment': {'passed': True}}
    story, structure, visual, subject, answer = CASES[key]
    reply = {'story': story, 'brief': {'story_structure': structure, 'hook_answer': answer,
             'opening_visual': {'type': visual, 'subject': subject, 'purpose': answer}}}
    return released, candidate, reply


class LocalVideoTreatmentTests(unittest.TestCase):
    def test_bound_fallback_evaluates_both_eligible_pairs_when_the_first_times_out(self):
        _, candidate, _ = example('3751-trend-1')
        first = [{'url': s['url'], 'domain': hf.domain(s['url']), 'title': s['publisher_headline'],
                  'context': s['supports'], 'seen_date': s['source_date']} for s in candidate['sources']]
        second = [{'url': f'https://{domain}.example/factory', 'domain': f'{domain}.example',
                   'title': 'Bosch investiert in ein Werk in Stuttgart', 'context': context,
                   'seen_date': 'Thu, 03 Dec 2026 10:00:00 GMT'} for domain, context in
                  [('regional', 'Der Betriebsrat spricht von zusätzlicher Fertigung.'),
                   ('business', 'Das Unternehmen hat die Investition in Stuttgart bestätigt.')]]
        pool = first + second
        hashes = [hf.local.source_pair_key(row['url'] for row in pair) for pair in (first, second)]
        titles = {hf.corroborated_headline(*pair) for pair in (first, second)}
        self.assertNotIn('', titles)

        budgets = []

        def score(lead, records, sources, form, seconds):
            budgets.append((lead['title'], seconds))
            raise TimeoutError('No complete scorecard for this pair')

        with patch.dict(os.environ, {'TAYVORIQ_RESEARCH_SELECTION_ID': '20261203-evening-agentv2',
                                     'TAYVORIQ_OPERATOR_RESUME_PAIRS': json.dumps(hashes)}), \
             patch.object(hf.rss, 'enrich_evidence', side_effect=lambda rows: rows), \
             patch.object(hf.local, 'remaining_research_seconds', return_value=360), \
             patch.object(hf, '_screen_local_pair', side_effect=score):
            with self.assertRaises(TimeoutError):
                hf.structure('test', '', pool, 'multi-publisher-rss', provider_kind='ollama', allow_single=True)

        self.assertEqual({title for title, _ in budgets}, titles)
        self.assertEqual(len(budgets), 2)
        self.assertLess(budgets[0][1], 150)

    def test_research_skips_the_timed_out_source_pair_before_calling_ollama(self):
        _, candidate, _ = example('3751-trend-1')
        pool = [{'url': s['url'], 'domain': hf.domain(s['url']), 'title': s['publisher_headline'],
                 'context': s['supports'], 'seen_date': s['source_date']} for s in candidate['sources']]
        skipped = hf.local.source_pair_key(record['url'] for record in pool)
        pool.extend({'url': f'https://example.org/archive/{i}', 'domain': 'example.org',
                     'title': f'Archivmeldung {i}', 'context': '', 'seen_date': ''} for i in range(6))
        with patch.dict(os.environ, {'TAYVORIQ_RESEARCH_SKIP_PAIRS': json.dumps([skipped])}), \
                patch.object(hf.local, 'complete') as complete:
            with self.assertRaises(hf.InsufficientFeedEvidence):
                hf.structure('test', '', pool, 'multi-publisher-rss', provider_kind='ollama', allow_single=True)
        complete.assert_not_called()

    def test_local_ranking_adds_treatment_only_after_the_sources_and_platforms_pass(self):
        released, candidate, treatment = example('3751-trend-1')
        pool = [{'url': s['url'], 'domain': hf.domain(s['url']), 'title': s['publisher_headline'],
                 'context': s['supports'], 'seen_date': s['source_date']} for s in candidate['sources']]
        assessment = released['source_context']['regional_assessment']
        wire = {hf.local.WIRE_KEYS.get(key, key): value for key, value in candidate.items()
                if key not in {'sources', 'title', '_retrieved_regional_assessment'}}
        phases = []
        stall_draft = True

        def complete(payload, *, time_limit, purpose='research'):
            pair, = payload['format']['required']
            if purpose == 'video_treatment':
                phases.append('video')
                row = treatment
            elif payload['format']['properties'][pair].get('required') == ['card']:
                phases.append('screen')
                evidence = payload['format']['properties'][pair]['properties']['card']['properties']['evidence']
                for sid, properties in evidence['properties'].items():
                    self.assertIn(sid + ':title', properties['enum'])
                    self.assertTrue(all(ref.startswith(sid + ':') for ref in properties['enum']))
                ratings = {k: dict(zip(('y', 't', 'why'), values)) for k, values in assessment['ratings'].items()}
                row = {'card': {'ratings': ratings, 'platform_fit': assessment['platform_fit'],
                       'evidence': {sid: sid + ':title' for sid in pair.split('+')}}}
            else:
                phases.append('draft')
                self.assertNotIn('card', payload['format']['properties'][pair]['anyOf'][0]['properties'])
                if stall_draft:
                    raise TimeoutError('draft stopped after the complete source-bound screen')
                row = {**wire, 'region': 'germany', 'card': {'ratings': 'untrusted replacement'}}
            return {'choices': [{'message': {'content': json.dumps({pair: row})}}]}

        def research():
            return hf.structure('test', '', pool, 'multi-publisher-rss', provider_kind='ollama', allow_single=True)

        with TemporaryDirectory() as tmp, patch.dict(os.environ, {
             'TAYVORIQ_RESEARCH_SELECTION_ID': 'test-screen', 'TAYVORIQ_RESEARCH_SLOT': 'evening',
             'TAYVORIQ_RESEARCH_CHECKPOINT_FILE': str(Path(tmp) / 'drafts.json')}), \
             patch.object(hf.rss, 'enrich_evidence', side_effect=lambda records: records), \
             patch.object(hf.local, 'complete', side_effect=complete):
            with self.assertRaises(TimeoutError):
                research()
            self.assertEqual(phases, ['screen', 'draft'])
            stall_draft = False
            phases.clear()
            data, chunks, _ = research()
            self.assertEqual(phases, ['draft', 'video'])
            phases.clear()
            pool[0]['context'] += ' Die Redaktion hat den Quelltext ergänzt.'
            for values in assessment['ratings'].values():
                values[1] = 1
            with self.assertRaises(hf.RejectedSourceHeadline):
                research()
            self.assertEqual(phases, ['screen'])
            phases.clear()
            with self.assertRaises(hf.RejectedSourceHeadline):
                research()
            self.assertEqual(phases, [])
        self.assertEqual({s['uri'] for s in chunks}, {s['url'] for s in candidate['sources']})
        chosen, = data['candidates']
        self.assertTrue(chosen['_retrieved_regional_assessment']['passed'])
        self.assertEqual(chosen.get('story_first_script_body'), treatment['story'])
        self.assertEqual(chosen.get('cinematic_brief'), treatment['brief'])

    def test_source_pair_through_local_response_normalization_and_approval(self):
        for key in CASES:
            with self.subTest(key=key), TemporaryDirectory() as directory:
                released, candidate, reply = example(key)

                def answer(payload, *, time_limit, purpose):
                    pair, = payload['format']['required']
                    self.assertEqual(pair, 'S001+S002')
                    self.assertEqual(set(payload['format']['properties'][pair]['required']), {'story', 'brief'})
                    original = json.loads(payload['messages'][1]['content'])
                    self.assertEqual([s['text'] for s in original['sources']], [
                        hf.base.clean(s['supports'], 600) for s in candidate['sources']])
                    self.assertEqual(original['viewer_question'], candidate['viewer_question'])
                    self.assertEqual(purpose, 'video_treatment')
                    self.assertLessEqual(time_limit, hf.local.MAXIMUM_VIDEO_TREATMENT_SECONDS)
                    return {'choices': [{'message': {'content': json.dumps({pair: reply})}}]}

                with patch.object(hf.local, 'complete', side_effect=answer) as model:
                    hf._add_local_video_treatment(candidate)
                    model.assert_called_once()
                trend = hf.base.normalized_candidate(candidate, released['source_context']['verified_at'])
                with self.subTest(stage='normalization'):
                    self.assertEqual(trend['source_context'].get('story_first_script_body'), reply['story'])
                    self.assertEqual(trend['source_context'].get('cinematic_brief'), reply['brief'])
                path = Path(directory) / 'selection.json'
                path.write_text(json.dumps({'selection_id': 'test-cross-topic', 'slot': 'evening', 'trends': [{**trend, 'id': '1'}]}))
                create_from_telegram(SimpleNamespace(trend_request=str(path), selection_id='test-cross-topic',
                    trend_id='1', message_id='5000', payload_topic=released['topic'], approved_at=released['approved_at'],
                    out_dir=directory))
                request = json.loads((path.parent / 'telegram-5000-trend-1.json').read_text())
                validate(request, require_claimable=True)
                self.assertEqual(request['source_context']['story_first_script_body'], reply['story'])
                self.assertEqual(request['source_context']['cinematic_brief'], reply['brief'])
                self.assertEqual([s['url'] for s in request['source_context']['sources']],
                                 [s['url'] for s in released['source_context']['sources'][:2]])
                implementation = os.environ.get('TAYVORIQ_VERIFY_IMPLEMENTATION_TOOLS')
                if implementation:
                    subprocess.run([sys.executable, str(ROOT / 'tests/check_tayvoriq_video_treatment_platforms.py'),
                                    str(path.parent / 'telegram-5000-trend-1.json'), implementation], check=True)

    def test_unsupported_script_and_visual_are_checked_independently(self):
        _, rent, reply = example('3888-trend-2')
        _, _, rail = example('3728-trend-1')
        for story in (rail['story'], reply['story'].replace('Der Stuttgarter', 'Der neue Stuttgarter'),
                      reply['story'].replace('6,1 Prozent', '6,1 Euro'),
                      reply['story'].replace('6,1 Prozent', '9,9 Prozent')):
            candidate = deepcopy(rent)
            with patch.object(hf.local, 'video_treatment', return_value={**reply, 'story': story}):
                hf._add_local_video_treatment(candidate)
            self.assertNotIn('story_first_script_body', candidate)
            self.assertEqual(candidate['cinematic_brief'], reply['brief'])
        with patch.object(hf.local, 'video_treatment', return_value={**reply, 'brief': rail['brief']}):
            hf._add_local_video_treatment(rent)
        self.assertNotIn('cinematic_brief', rent)
        self.assertEqual(rent['story_first_script_body'], reply['story'])
        unrenderable = deepcopy(reply)
        unrenderable['brief']['opening_visual']['type'] = 'MAP'
        with patch.object(hf.local, 'video_treatment', return_value=unrenderable):
            hf._add_local_video_treatment(rent)
        self.assertNotIn('cinematic_brief', rent)

    def test_discussed_job_cuts_cannot_be_announced_as_final(self):
        _, candidate, reply = example('3821-trend-1')
        announced = reply['story'].replace('erwägt', 'bestätigt')
        with patch.object(hf.local, 'video_treatment', return_value={**reply, 'story': announced}):
            hf._add_local_video_treatment(candidate)
        self.assertNotIn('story_first_script_body', candidate)

    def test_qualification_in_the_source_clauses_survives_a_neutral_headline(self):
        _, rail, reply = example('3728-trend-1')
        for before, after in (('keine durchgehenden Fahrgastrechte', 'jetzt durchgehende Fahrgastrechte'),
                              ('nicht automatisch', 'jetzt automatisch')):
            candidate = deepcopy(rail)
            with patch.object(hf.local, 'video_treatment', return_value={**reply, 'story': reply['story'].replace(before, after)}):
                hf._add_local_video_treatment(candidate)
            self.assertNotIn('story_first_script_body', candidate)

    def test_failed_optional_response_cannot_discard_the_source_bound_candidate(self):
        _, candidate, _ = example('3751-trend-1')
        original = deepcopy(candidate)
        for outcome in (TimeoutError(), ConnectionRefusedError(), RuntimeError('incomplete'),
                        {'choices': [{'message': {'content': 'invalid'}}]},
                        {'choices': [{'message': {'content': '{"S003+S004":{}}'}}]}):
            with self.subTest(outcome=type(outcome).__name__), patch.object(hf.local, 'complete',
                    side_effect=outcome if isinstance(outcome, Exception) else None, return_value=outcome):
                hf._add_local_video_treatment(candidate)
            self.assertEqual(candidate, original)

    def test_no_call_for_recovered_drafts_unqualified_sources_or_exhausted_budget(self):
        _, candidate, _ = example('3751-trend-1')
        with patch.object(hf.local, 'complete') as model:
            hf._add_local_video_treatment({**candidate, '_checkpoint_model': 'previous-model'})
            hf._add_local_video_treatment({**candidate, '_retrieved_regional_assessment': {'passed': False}})
            with patch.object(hf.local, 'remaining_research_seconds', return_value=30):
                hf._add_local_video_treatment(candidate)
            model.assert_not_called()
        with patch.object(hf.local, 'remaining_research_seconds', return_value=90):
            self.assertEqual(hf.local.video_treatment_budget(), 70)
