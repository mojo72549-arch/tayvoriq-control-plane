"""Reserve operator alerts before sending. Recover uncertain sends through the known status message."""
import base64
from datetime import datetime, timedelta, timezone
import json
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from tayvoriq_contabo_observation import CONTROL, api


def read(path, token, fetch):
    try:
        value = fetch(CONTROL,path,token)
        return json.loads(base64.b64decode(value["content"])),value["sha"]
    except HTTPError as error:
        if error.code != 404:
            raise
        return {}, None


def deliver(event, parent, token, bot, chat, *, fetch=api, http=urlopen, now=None):
    now=now or datetime.now(timezone.utc)
    path="run-status/contabo/notification-outbox/"+event["id"]+".json"
    bound={k:event[k] for k in ("request_id","controller_run_id","source_context_sha256","id")}
    row,version=read(path,token,fetch)
    if row and any(row.get(k)!=v for k,v in bound.items()):
        raise ValueError("ALERT_BINDING_CHANGED")
    if row.get("status")=="DELIVERED":
        return row
    if row.get("retry_at") and now<datetime.fromisoformat(row["retry_at"]):
        return row

    def write(data):
        nonlocal version
        payload=dict(branch="main",message="Record operator notification receipt",
                     content=base64.b64encode(json.dumps(data,ensure_ascii=False).encode()).decode())
        if version:
            payload["sha"]=version
        reply=fetch(CONTROL,path,token,payload)
        version=reply["content"]["sha"]

    method="sendMessage" if not row or row.get("retry_send_confirmed_safe") is True else "editMessageText"
    if not row:
        row={**bound,"status":"RESERVED","reserved_at":now.isoformat(),"attempts":0}
        try:
            write(row)
        except HTTPError as error:
            if error.code not in (409,422):
                raise
            return read(path,token,fetch)[0]
    payload={"chat_id":chat,"text":event["text"],"disable_web_page_preview":True}
    if method=="sendMessage":
        payload["disable_notification"]=False
    if method=="editMessageText":
        if not parent:
            row.update(status="BLOCKED",reason="CONFIRMED_STATUS_MESSAGE_REQUIRED")
            write(row)
            return row
        payload["message_id"]=parent
    if row["attempts"]>=3:
        if row["status"]!="BLOCKED":
            row.update(status="BLOCKED",reason="NOTIFICATION_ROUTE_LIMIT")
            write(row)
        return row
    row.pop("retry_send_confirmed_safe",None)
    row.update(attempts=row["attempts"]+1,status="SENDING")
    write(row)
    request=Request(f"https://api.telegram.org/bot{bot}/"+method,data=json.dumps(payload).encode(),
                    headers={"Content-Type":"application/json"})
    try:
        with http(request, timeout=12) as response:
            result=json.load(response)
        msg=result.get("result") or {}
        if not result.get("ok") or type(msg.get("message_id")) is not int or msg["message_id"]<=0 or (
                method=="editMessageText" and msg["message_id"]!=parent):
            raise ValueError("ALERT_RESPONSE_UNCONFIRMED")
        row.update(status="DELIVERED",message_id=msg["message_id"],confirmed_at=now.isoformat(),transport=method)
    except HTTPError as error:
        try:
            detail=json.load(error)
        except (ValueError,OSError):
            detail={}
        if method=="editMessageText" and error.code==400 and "message is not modified" in detail.get("description",""):
            row.update(status="DELIVERED",message_id=parent,confirmed_at=now.isoformat(),transport=method)
        else:
            delay=(detail.get("parameters") or {}).get("retry_after",60)
            row.update(status="PENDING",reason=f"TELEGRAM_HTTP_{error.code}",
                       retry_at=(now+timedelta(seconds=max(1,int(delay)))).isoformat())
            if method=="sendMessage" and error.code==429 and detail.get("error_code")==429:
                row["retry_send_confirmed_safe"]=True
    except (OSError,URLError,ValueError):
        row.update(status="PENDING",reason="TELEGRAM_ACK_UNCONFIRMED",retry_at=(now+timedelta(seconds=60)).isoformat())
    write(row)
    return row
