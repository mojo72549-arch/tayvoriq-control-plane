import test from 'node:test';
import assert from 'node:assert/strict';
import {performanceTelegram} from '../infra/telegram-performance.js';
test('operator only, actual public count and unavailable retention',async t=>{
  const env={TELEGRAM_WEBHOOK_SECRET:'secret',TELEGRAM_CHAT_ID:'42',TELEGRAM_BOT_TOKEN:'test'};
  const calls=[];
  t.mock.method(globalThis,'fetch',async(url,options={})=>{
    if(url.includes('api.telegram.org')){calls.push(JSON.parse(options.body));return Response.json({ok:true,result:{message_id:1}});}
    return Response.json({schema:'tayvoriq-public-performance-v1',status:'READY',checked_at:'2026-12-02T10:00:00Z',
      records:{a:{title:'Folge 1',latest:{published_at:'2026-12-01T10:00:00Z',observed_at:'2026-12-02T10:00:00Z',age_hours:24,metrics:{views:64}}}},
      matched_windows:{24:{story:{median_views:64,n:1}}}});
  });
  const req=(chat=42,secret='secret')=>new Request('https://worker.test/',{method:'POST',headers:{'X-Telegram-Bot-Api-Secret-Token':secret},
    body:JSON.stringify({message:{chat:{id:chat},text:'/performance'}})});
  assert.equal(await performanceTelegram(req(42,'wrong'),env),null);
  await performanceTelegram(req(7),env);assert.equal(calls.length,0);
  await performanceTelegram(req(),env);assert.equal(calls.length,1);
  assert.match(calls[0].text,/64 Aufrufe/);assert.match(calls[0].text,/noch nicht gemessen/);
});
