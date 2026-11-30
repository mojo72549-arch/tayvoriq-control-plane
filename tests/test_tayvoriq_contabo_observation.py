import base64
import json
import io
from datetime import datetime,timezone
from urllib.error import HTTPError

from tools import tayvoriq_contabo_observation as observer

def test_ordinary_progress_is_edited_and_milestones_send_a_new_notification(monkeypatch):
    for key,value in [('TELEGRAM_BOT_TOKEN','test'),('TELEGRAM_CHAT_ID','42')]:monkeypatch.setenv(key,value)
    saved={};calls=[]
    def api(repo,path,token,body=None):
        if path not in saved:raise HTTPError('fixture',404,'missing',{},None)
        return {'content':base64.b64encode(json.dumps(saved[path]).encode()).decode()}
    def mirror(path,data,token):saved[path]=data
    class Response:
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def read(self):return b'{"ok":true,"result":{"message_id":12}}'
    def send(request,timeout):
        calls.append((request.full_url,json.loads(request.data)))
        return Response()
    monkeypatch.setattr(observer,'api',api);monkeypatch.setattr(observer,'mirror',mirror);monkeypatch.setattr(observer,'urlopen',send)
    receipt=dict(status='RUNNING',request_id='original',controller_run_id=100,source_context_sha256='a'*64)
    progress=dict(observed_at=datetime.now(timezone.utc).isoformat(),current=dict(phase='repair',target='visuals',at='time1',status='started'))
    observer.notify(progress,receipt,'test')
    observer.notify(progress,receipt,'test')
    assert len(calls)==1 and calls[0][0].endswith('/sendMessage')
    progress['current'].update(target='voice',at='time2')
    observer.notify(progress,receipt,'test')
    assert len(calls)==2 and calls[1][0].endswith('/editMessageText')
    assert calls[1][1]['message_id']==12 and 'Sprecheraufnahme' in calls[1][1]['text']
    receipt['status']='SUCCEEDED';progress['current']['at']='time3'
    observer.notify(progress,receipt,'test')
    assert len(calls)==2

    receipt.update(status='FAILED', failure_reason='Stille am Ende des YouTube-Exports.')
    observer.notify({}, receipt, 'test')
    observer.notify({}, receipt, 'test')
    assert len(calls) == 3 and calls[-1][0].endswith('/sendMessage')
    assert 'message_id' not in calls[-1][1]
    assert 'Produktion gestoppt' in calls[-1][1]['text']
    assert 'Stille am Ende des YouTube-Exports.' in calls[-1][1]['text']

    receipt['status'] = 'RUNNING'
    observer.notify(progress, receipt, 'test')
    assert len(calls) == 3

    receipt.update(controller_run_id=101,status='RUNNING')
    progress['current'].update(phase='script',at='first')
    observer.notify(progress,receipt,'test')
    progress['current'].update(phase='repair',target='visuals',at='repair')
    observer.notify(progress,receipt,'test')
    observer.notify(progress,receipt,'test')
    assert len(calls)==5 and calls[-1][0].endswith('/sendMessage')
    assert saved['run-status/contabo/notifications/101.json']['repair_alerted'] is True


def test_already_applied_scene_edit_is_an_acknowledgement_not_a_new_message(monkeypatch):
    monkeypatch.setenv('TELEGRAM_BOT_TOKEN','test')
    monkeypatch.setenv('TELEGRAM_CHAT_ID','42')
    receipt=dict(status='RUNNING',request_id='story-case',controller_run_id=10,source_context_sha256='a'*64)
    previous={**receipt,'phase_key':'previous','telegram_message_id':12}
    saved=[]
    monkeypatch.setattr(observer,'api',lambda *args:{'content':base64.b64encode(json.dumps(previous).encode()).decode()})
    monkeypatch.setattr(observer,'mirror',lambda path,row,token:saved.append(row))
    def send(request,timeout):
        assert request.full_url.endswith('/editMessageText')
        body=json.loads(request.data)
        assert body['message_id']==12 and 'Szene 3 von 11' in body['text']
        raise HTTPError('fixture',400,'unchanged',{},io.BytesIO(b'{"description":"Bad Request: message is not modified"}'))
    monkeypatch.setattr(observer,'urlopen',send)
    progress=dict(observed_at=datetime.now(timezone.utc).isoformat(),
                  current=dict(phase='voice',at='scene3',status='started',scene=3,total=11))
    assert observer.notify(progress,receipt,'test') is True
    assert saved[0]['telegram_message_id']==12 and saved[0]['phase_key']=='scene3:voice'
