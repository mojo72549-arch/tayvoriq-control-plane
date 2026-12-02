import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
from tayvoriq_editorial_council import packet,run_council,validate_report,annotate,ROLES
from unittest.mock import patch

SELECTION={'selection_id':'20261202-evening-agentv2','trends':[{'id':'1','title':'Belegtes Thema',
    'source_context':{'independent_news_count':2,'duplicate_check':{'state':'PASSED'},
      'regional_assessment':{'passed':True},
      'sources':[{'publisher':'A','url':'https://example.com/a','supports':'Fakt A'},
                 {'publisher':'B','url':'https://example.org/b','supports':'Fakt B'}]}}]}
def good(role,instruction,facts,prior,seconds):
    return {'verdict':'PROPOSAL','recommendation':'Empfehlung für '+role,
            'source_ids':['S1','S2'],'open_issues':[]},'local-fixture'
class CouncilTests(unittest.TestCase):
    def test_four_roles_read_previous_agent_messages_and_chain_evidence(self):
        received=[]
        def invoke(role,instruction,facts,prior,seconds):
            received.append((role,[m['role'] for m in prior],seconds))
            return good(role,instruction,facts,prior,seconds)
        result=run_council(packet(SELECTION),120,invoke=invoke,clock=lambda:0)
        self.assertEqual(result['status'],'ADVISORY_COMPLETE')
        self.assertEqual(received[-1][1],[r[0] for r in ROLES[:-1]])
        self.assertTrue(validate_report(result,SELECTION))
        self.assertFalse(result['quality_verified'])
        self.assertFalse(result['can_publish'])
        self.assertFalse(result['independent_model_verification'])
    def test_timeout_and_unknown_source_fail_closed_for_advice_only(self):
        def bad(role,instruction,facts,prior,seconds):
            if prior: raise TimeoutError()
            return good(role,instruction,facts,prior,seconds)
        result=run_council(packet(SELECTION),120,invoke=bad,clock=lambda:0)
        self.assertEqual(result['status'],'PARTIAL')
        self.assertEqual(len(result['messages']),1)
        self.assertTrue(validate_report(result,SELECTION))
        def unknown(*args):
            value,model=good(*args);value['source_ids']=['S9'];return value,model
        result=run_council(packet(SELECTION),120,invoke=unknown,clock=lambda:0)
        self.assertEqual(result['status'],'UNAVAILABLE')
        self.assertEqual(result['messages'],[])
        self.assertEqual(run_council(packet(SELECTION),20,invoke=unknown)['status'],'SKIPPED_BUDGET')
    def test_no_changed_source_or_forged_authority_or_tampered_message(self):
        result=run_council(packet(SELECTION),120,invoke=good,clock=lambda:0)
        changed=copy.deepcopy(SELECTION);changed['trends'][0]['source_context']['sources'][0]['supports']='changed'
        self.assertFalse(validate_report(result,changed))
        self.assertFalse(validate_report({**result,'can_publish':True},SELECTION))
        result['messages'][1]['recommendation']='changed'
        self.assertFalse(validate_report(result,SELECTION))
    def test_audit_annotation_leaves_selection_unchanged(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);selection=root/'selection.json';audit=root/'audit.json'
            selection.write_text(json.dumps(SELECTION));original=selection.read_bytes()
            audit.write_text(json.dumps({'quality_gates_weakened':False,'provider':'ollama_rss'}))
            report=run_council(packet(SELECTION),120,invoke=good,clock=lambda:0)
            with patch('tayvoriq_editorial_council.run_council',return_value=report):
                annotate(selection,audit,120)
            self.assertEqual(selection.read_bytes(),original)
            data=json.loads(audit.read_text())
            self.assertEqual(data['provider'],'ollama_rss')
            self.assertEqual(data['editorial_council']['status'],'ADVISORY_COMPLETE')
