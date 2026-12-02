import test from 'node:test';
import assert from 'node:assert/strict';
import {autopilotTelegram} from '../infra/telegram-autopilot.js';
test('operator receives verified state and no publication authority',async t=>{
  const env={TELEGRAM_WEBHOOK_SECRET:'secret',TELEGRAM_CHAT_ID:'42',TELEGRAM_BOT_TOKEN:'test'};
  const calls=[];
  t.mock.method(globalThis,'fetch',async(url,options={})=>{
    if(url.includes('api.telegram.org')){calls.push(JSON.parse(options.body));return Response.json({ok:true,result:{message_id:1}});}
    return Response.json({schema:'tayvoriq-editorial-autopilot-state-v1',state:'PREPARATION_REQUIRED',
      reason:'NO_VERIFIED_UNPUBLISHED_STORY_ROUTE',berlin_date:'2026-12-02',requests_today:1,publication_authorized:false,
      preparation_queue:[{title:'Folge 3',state:'PREPARATION_REQUIRED',source_research_state:'DRAFT_AVAILABLE'}]});
  });
  const req=(chat=42,secret='secret')=>new Request('https://worker.test/',{method:'POST',headers:{'X-Telegram-Bot-Api-Secret-Token':secret},
    body:JSON.stringify({message:{chat:{id:chat},text:'/autopilot'}})});
  assert.equal(await autopilotTelegram(req(42,'wrong'),env),null);
  await autopilotTelegram(req(7),env);assert.equal(calls.length,0);
  await autopilotTelegram(req(),env);assert.equal(calls.length,1);
  assert.match(calls[0].text,/Folge 3/);assert.match(calls[0].text,/Quellenentwurf vorhanden/);assert.match(calls[0].text,/erst das fertige/);
});
