import test from 'node:test';
import assert from 'node:assert/strict';
import {autonomyTelegram} from '../infra/telegram-autonomy.js';
test('operator receives truthful configured target and not a fake story launch',async t=>{
  const env={TELEGRAM_WEBHOOK_SECRET:'secret',TELEGRAM_CHAT_ID:'42',TELEGRAM_BOT_TOKEN:'test'};
  const calls=[];
  t.mock.method(globalThis,'fetch',async(url,options={})=>{
    if(url.includes('api.telegram.org')){calls.push(JSON.parse(options.body));return Response.json({ok:true,result:{message_id:1}});}
    return Response.json({schema:'tayvoriq-autonomous-editorial-status-v1',checked_at:'2026-12-02T18:00:00Z',daily_target:2,
      quality_reference_verified:true,reusable_narrator_verified:false,automatic_evergreen_route:'NOT_VERIFIED',
      public_performance_status:'NOT_AVAILABLE',active_production:false,
      next_story:[{episode_number:3,title:'Die erfundene Identität',plan_contract_valid:false}]});
  });
  const req=(chat=42,secret='secret')=>new Request('https://worker.test/',{method:'POST',headers:{'X-Telegram-Bot-Api-Secret-Token':secret},
    body:JSON.stringify({message:{chat:{id:chat},text:'/automatik'}})});
  assert.equal(await autonomyTelegram(req(42,'wrong'),env),null);
  await autonomyTelegram(req(7),env);assert.equal(calls.length,0);
  await autonomyTelegram(req(),env);assert.equal(calls.length,1);
  assert.match(calls[0].text,/2 Videos/);assert.match(calls[0].text,/deiner Videofreigabe/);
  assert.match(calls[0].text,/Automatikroute noch nicht verifiziert/);
});
