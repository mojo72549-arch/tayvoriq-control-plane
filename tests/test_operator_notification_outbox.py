import base64
import io
import json
from datetime import datetime,timedelta,timezone
from pathlib import Path
import sys
from urllib.error import HTTPError,URLError

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"tools"))
from tayvoriq_notification_outbox import deliver


def test_lost_telegram_ack_recovers_by_edit_and_never_sends_the_alert_twice():
    files={}; calls=[]
    def repo(_,path,token,payload=None):
        if payload is None:
            if path not in files:
                raise HTTPError('example',404,'missing',{},None)
            return files[path]
        assert payload.get("sha")==files.get(path,{}).get("sha")
        files[path]={"sha":str(int(files.get(path,{}).get("sha","0"))+1),"content":payload["content"]}
        return {"content":files[path]}
    def transport(request,timeout):
        calls.append(request.full_url.rsplit("/",1)[1])
        if len(calls)==1:
            raise URLError("lost acknowledgement")
        assert json.loads(request.data)["message_id"]==3
        return io.BytesIO(b'{"ok":true,"result":{"message_id":3}}')
    now=datetime(2026,1,1,tzinfo=timezone.utc)
    packet=dict(request_id="r",controller_run_id=4,source_context_sha256="a"*64,id="b"*64,text="Test")
    def attempt(delta):
        return deliver(packet,3,"stub","bot","room",fetch=repo,http=transport,now=now+timedelta(seconds=delta))
    assert attempt(0)["status"]=="PENDING"
    assert attempt(10)["status"]=="PENDING"
    assert attempt(65)["status"]=="DELIVERED"
    assert attempt(300)["status"]=="DELIVERED"
    assert calls==["sendMessage","editMessageText"]
