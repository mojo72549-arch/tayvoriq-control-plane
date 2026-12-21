from copy import deepcopy
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
import tayvoriq_preproduction as stock


class PreproductionTest(unittest.TestCase):
    def test_a_status_write_conflict_reloads_a_new_repair_binding(self):
        row=dict(episode_id='story-one',request_id='story-one-today',run_id=10,state='QUEUED')
        initial=dict(sha='old',data=dict(schema='tayvoriq-preproduction-v1',items=[row]))
        replacement=deepcopy(initial);replacement['sha']='new';replacement['data']['items'][0]['run_id']=11
        seen=[]
        def finish(item,allow_admission):
            seen.append(item['run_id']);item['state']='STOCKED'
        conflict=stock.urllib.error.HTTPError('url',409,'changed',{},None)
        with patch.object(stock,'read',side_effect=[initial,{'data':{'batches':[]}},replacement,{'data':{'batches':[]}}]),patch.object(stock,'advance',side_effect=finish),\
                patch.object(stock,'api',side_effect=[conflict,{}]) as api,patch.object(stock.time,'sleep'):
            stock.main()
        self.assertEqual(seen,[10,11])
        self.assertEqual(api.call_count,2)

    def setUp(self):
        self.row=dict(episode_id='story-one',action_id='story-one-today',request_id='story-story-one-today',
            run_id=10,head_sha='a'*40,brief_sha256='b'*64,state='QUEUED')
        self.addCleanup(patch.stopall)
        patch.dict(os.environ,GITHUB_TOKEN='test',STUDIO_TOKEN='test').start()

    def test_completed_review_is_parked_without_publication_approval(self):
        def read(repo,path,token):
            if path.startswith('requests/'):
                return dict(data=dict(production_completion=dict(state='REVIEW_READY',quality_gates_weakened=False,golden_path_run_id=20)))
            if 'artifact-decisions/' in path:
                return dict(data=dict(state='PENDING',request_id=self.row['request_id'],review_id='20'))
            return dict(data=dict(videos=[]))
        with patch.object(stock,'read',side_effect=read),patch.object(stock,'dispatch') as dispatch:
            stock.advance(self.row)
        command=dispatch.call_args.args[0]
        self.assertEqual(command['operation'],'park')
        self.assertFalse(command.get('content_approved',False))
        self.assertNotIn('approve',command.values())
        self.assertEqual(self.row['state'],'PARK_REQUESTED')

    def test_quality_ready_without_a_bound_decision_waits_before_parking(self):
        def read(repo,path,token):
            if path.startswith('requests/'):
                return dict(data=dict(production_completion=dict(state='REVIEW_READY',quality_gates_weakened=False,golden_path_run_id=20)))
            return None
        with patch.object(stock,'read',side_effect=read),patch.object(stock,'dispatch') as dispatch:
            stock.advance(self.row)
        dispatch.assert_not_called()
        self.assertEqual(self.row['state'],'PRODUCTION_RUNNING')

    def test_an_unconfirmed_old_park_is_reconciled_after_binding(self):
        self.row['state']='PARK_REQUESTED'
        def read(repo,path,token):
            if path.startswith('requests/'):
                return dict(data=dict(production_completion=dict(state='REVIEW_READY',quality_gates_weakened=False,golden_path_run_id=20)))
            if 'artifact-decisions/' in path:
                return dict(data=dict(state='PENDING',request_id=self.row['request_id'],review_id='20'))
            return None
        with patch.object(stock,'read',side_effect=read),patch.object(stock,'dispatch') as dispatch:
            stock.advance(self.row)
        self.assertEqual(dispatch.call_count,1)
        self.assertEqual(self.row['park_attempts'],1)

    def test_stock_is_confirmed_only_from_the_bound_inventory(self):
        def read(repo,path,token):
            if path.startswith('requests/'):
                return dict(data=dict(production_completion=dict(state='REVIEW_READY',quality_gates_weakened=False,golden_path_run_id=20)))
            return dict(data=dict(videos=[dict(run_id=20,request_id=self.row['request_id'],publish_allowed=False)]))
        with patch.object(stock,'read',side_effect=read),patch.object(stock,'dispatch') as dispatch:
            stock.advance(self.row)
        self.assertEqual(self.row['state'],'STOCKED');dispatch.assert_not_called()

    def test_a_worker_for_another_brief_is_not_admitted(self):
        def read(repo,path,token):
            if 'documentary-preparation/' in path:
                return dict(data=dict(run_id=10,head_sha='a'*40,brief_sha256='c'*64,state='MASTER_VERIFIED',detail='done'))
            return None
        with patch.object(stock,'read',side_effect=read),patch.object(stock,'admit') as admit:
            with self.assertRaisesRegex(AssertionError,'BRIEF_CHANGED'):stock.advance(self.row)
        admit.assert_not_called()

    def test_an_old_phase_receipt_does_not_stop_a_bound_repair(self):
        def read(repo,path,token):
            return dict(data=dict(run_id=9,head_sha='c'*40,brief_sha256='b'*64,state='STOPPED')) if 'documentary-preparation/' in path else None
        with patch.object(stock,'read',side_effect=read),patch.object(stock,'admit') as admit:
            stock.advance(self.row)
        self.assertEqual(self.row['state'],'QUEUED');admit.assert_not_called()

    def test_another_ready_master_waits_for_the_current_admission(self):
        def read(repo,path,token):return dict(data={}) if 'short-ready/' in path else None
        with patch.object(stock,'read',side_effect=read),patch.object(stock,'admit') as admit:
            stock.advance(self.row,False)
        self.assertEqual(self.row['state'],'WAITING_FOR_CURRENT');admit.assert_not_called()


if __name__=='__main__':unittest.main()
