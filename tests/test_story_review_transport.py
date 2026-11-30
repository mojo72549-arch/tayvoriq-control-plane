from pathlib import Path
import sys
import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
from tayvoriq_lifecycle_controller_v1 import review_transport_route

@pytest.mark.parametrize('reason',['STORY_PROFILE_RECOVERY_OWNER','CONTABO_OWNER_OR_TERMINAL_EVIDENCE_UNCONFIRMED'])
def test_only_the_bound_quality_passed_story_uses_delivery_recovery(reason):
    request={'request_id':'story-checked-transport','source_context_sha256':'a'*64,'production_profile':'story_explainer_v1'}
    pointer={**request,'state':'ACTIVE','execution_backend':'contabo_private_runner','golden_path_run_id':10,'execution_run_id':11}
    worker={**request,'schema':'tayvoriq-contabo-worker-v1','status':'SUCCEEDED','controller_run_id':10,'worker_run_id':11,'result_release':'contabo-result-10'}
    controller={'id':10,'status':'completed','conclusion':'failure'}
    jobs=[{'steps':[{'name':'Assert immutable result and final quality proof','conclusion':'success'},
                    {'name':'Verify both final platform masters locally','conclusion':'success'},
                    {'name':'Send Telegram review','conclusion':'failure'}]}]
    result={'reason':reason}
    assert review_transport_route(result,pointer,request,controller,worker,jobs)['action']=='CONTABO_REVIEW_DELIVERY'
    assert review_transport_route(result,pointer,request,controller,{**worker,'status':'FAILED'},jobs) is None
    assert review_transport_route(result,pointer,request,controller,{**worker,'source_context_sha256':'b'*64},jobs) is None
    assert review_transport_route(result,pointer,request,controller,worker,[]) is None
    assert review_transport_route({'reason':'UNRELATED'},pointer,request,controller,worker,jobs) is None
