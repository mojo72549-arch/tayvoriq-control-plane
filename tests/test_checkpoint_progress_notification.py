import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / 'tools'))
import tayvoriq_telegram_progress_v1 as progress


def request(tmp_path, monkeypatch):
    repair = dict(request_id='telegram-4060-trend-1', controller_run_id=123,
        source_context_sha256='a'*64, checkpoint_content_sha256='b'*64,
        planned_attempts=1, quality_gates_weakened=False, visual_score_contract_recovery_verified=True)
    data = dict(request_id=repair['request_id'], golden_path_run_id=123,
        source_context_sha256='a'*64, recovery_generation=0, quality_recovery=repair)
    (tmp_path/'requests').mkdir()
    path=tmp_path/'requests'/f"{repair['request_id']}.json"
    path.write_text(json.dumps(data))
    monkeypatch.setenv('GITHUB_WORKSPACE',str(tmp_path))
    monkeypatch.setenv('SOURCE_REQUEST_ID_PIN',repair['request_id'])
    monkeypatch.setenv('TAYVORIQ_PRODUCTION_RUN_ID','123')
    monkeypatch.setenv('GITHUB_RUN_ID','456')
    return path,data


def test_private_generation_zero_checkpoint_does_not_reannounce_45_percent(tmp_path, monkeypatch):
    request(tmp_path,monkeypatch)
    assert progress.bound_checkpoint_repair()
    monkeypatch.setattr(sys,'argv',['progress','--stage','production_active'])
    monkeypatch.setattr(progress,'telegram_send',lambda *a: (_ for _ in ()).throw(AssertionError('stale progress sent')))
    assert progress.main() == 0


def test_stale_or_different_source_does_not_claim_checkpoint(tmp_path,monkeypatch):
    path,data=request(tmp_path,monkeypatch)
    data['golden_path_run_id']=122;path.write_text(json.dumps(data))
    assert not progress.bound_checkpoint_repair()
    data['golden_path_run_id']=123;data['source_context_sha256']='c'*64
    path.write_text(json.dumps(data))
    assert not progress.bound_checkpoint_repair()


def test_audit_only_notification_describes_preserved_files_and_real_next_step(tmp_path,monkeypatch):
    request(tmp_path,monkeypatch)
    text=progress.build_payload('checkpoint_repair','E-Autos','123','chat',
        checkpoint_repair=progress.bound_checkpoint_repair())['text']
    assert '75 %' in text and 'erneute Qualitätsprüfung' in text
    assert 'widersprüchlich' in text and 'Qualitätsgrenze bleibt unverändert' in text
    assert 'werden erstellt' not in text
