import test from 'node:test';
import assert from 'node:assert/strict';
import {storyTelegram} from '../infra/telegram-story.js';

test('story callback binds one authenticated message and preserves other callbacks',async t=>{
  const env={TELEGRAM_WEBHOOK_SECRET:'secret',TELEGRAM_CHAT_ID:'42',TELEGRAM_BOT_TOKEN:'test',GITHUB_TOKEN:'test'};
  const intents=new Map();let writes=0;
  t.mock.method(globalThis,'fetch',async(url,options={})=>{
    if(url.includes('api.telegram.org'))return Response.json({ok:true,result:{message_id:100}});
    if(url.includes('config/tayvoriq-story-profile.json'))return Response.json({enabled:true,episodes:['rail-time']});
    const path=url.split('/contents/')[1]||url.split('/main/')[1];
    if(options.method==='PUT'){
      if(intents.has(path))return Response.json({},{status:409});
      writes++;intents.set(path,JSON.parse(Buffer.from(JSON.parse(options.body).content,'base64')));
      return Response.json({content:{sha:'saved'}});
    }
    return Response.json(intents.get(path));
  });
  const req=(chat=42,data='tayvoriq:story:rail-time',secret='secret')=>new Request('https://worker.test/',{
    method:'POST',headers:{'X-Telegram-Bot-Api-Secret-Token':secret},body:JSON.stringify({callback_query:{id:'cb',data,
      message:{message_id:80,chat:{id:chat,type:'private'}}}})});
  assert.equal(await storyTelegram(req(42,'approve_trend:old:1'),env),null);
  assert.equal(await storyTelegram(req(42,undefined,'wrong'),env),null);
  await storyTelegram(req(7),env);assert.equal(writes,0);
  await storyTelegram(req(),env);await storyTelegram(req(),env);assert.equal(writes,1);
  assert.equal([...intents.values()][0].telegram_message_id,80);
});
