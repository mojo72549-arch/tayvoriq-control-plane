import test from 'node:test';
import assert from 'node:assert/strict';
import {storyTelegram} from '../infra/telegram-story.js';

test('story callback binds one authenticated message and preserves other callbacks',async t=>{
  const env={TELEGRAM_WEBHOOK_SECRET:'secret',TELEGRAM_CHAT_ID:'42',TELEGRAM_BOT_TOKEN:'test',GITHUB_TOKEN:'test'};
  const intents=new Map();let writes=0;
  t.mock.method(globalThis,'fetch',async(url,options={})=>{
    if(url.includes('api.telegram.org'))return Response.json({ok:true,result:{message_id:100}});
    if(url.includes('config/tayvoriq-story-profile.json'))return Response.json({enabled:true,episodes:['rail-time']});
    if(url.includes('config/story-episodes/rail-time.json'))return Response.json({episode_id:'rail-time',title:'Uhrzeit'});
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

test('published story callback is rejected and command exposes only the next planned episode',async t=>{
  const env={TELEGRAM_WEBHOOK_SECRET:'secret',TELEGRAM_CHAT_ID:'42',TELEGRAM_BOT_TOKEN:'test',GITHUB_TOKEN:'test'};
  const season={series_id:'history',season_id:'s1',name:'Wahre Geschichten',episodes:[1,2,3].map(n=>({episode_id:'episode-'+n,episode_number:n,title:'Folge '+n}))};
  const plans=season.episodes.slice(0,2).map(e=>({...e,series_id:'history',season_id:'s1'}));
  const records=plans.map((p,i)=>({review_id:String(i+1),request_id:'story-'+i,
    platforms:{youtube:{status:'PUBLISHED',url:'https://www.youtube.com/watch?v=ABCDEFGHIJK'},tiktok:{status:'MANUAL_UPLOAD_REQUIRED'}},source_context:{story_plan:p}}));
  const messages=[];let writes=0;
  t.mock.method(globalThis,'fetch',async(url,options={})=>{
    if(url.includes('api.telegram.org')){messages.push(JSON.parse(options.body));return Response.json({ok:true,result:{message_id:100}});}
    if(options.method==='PUT'){writes++;return Response.json({});}
    if(url.endsWith('tayvoriq-story-profile.json'))return Response.json({enabled:true,episodes:plans.map(p=>p.episode_id),series:['history']});
    if(url.includes('/story-series/'))return Response.json(season);
    if(url.endsWith('tayvoriq-video-archive.json'))return Response.json({schema:'tayvoriq-video-archive-v1',records});
    return Response.json(plans.find(p=>url.endsWith(p.episode_id+'.json')));
  });
  const req=body=>new Request('https://worker.test/',{method:'POST',headers:{'X-Telegram-Bot-Api-Secret-Token':'secret'},body:JSON.stringify(body)});
  await storyTelegram(req({callback_query:{id:'cb',data:'tayvoriq:story:episode-2',message:{message_id:80,chat:{id:42}}}}),env);
  assert.equal(writes,0);assert.match(messages[0].text,/bereits veröffentlicht/);
  messages.length=0;
  await storyTelegram(req({message:{message_id:81,chat:{id:42},text:'/geschichte'}}),env);
  assert.equal(messages.length,1);assert.match(messages[0].text,/Nächste Folge 3/);assert.equal(messages[0].reply_markup,undefined);
});

test('Telegram exposes the verified third episode when the second enters the archive',async t=>{
  const env={TELEGRAM_WEBHOOK_SECRET:'secret',TELEGRAM_CHAT_ID:'42',TELEGRAM_BOT_TOKEN:'test'};
  const season={series_id:'unglaublich-aber-passiert',season_id:'s1',name:'Unglaublich. Aber passiert.',
    episodes:['geisterarmee','garbo','mincemeat','taxable-glimmer'].map((episode_id,index)=>({episode_id,
      episode_number:index+1,title:'Folge '+(index+1)}))};
  const plans=season.episodes.map(episode=>({...episode,series_id:season.series_id,season_id:season.season_id,
    production_route:{schema:'tayvoriq-archival-pilot-route-v1',state:'ARCHIVAL_PIPELINE_VERIFIED',
      implementation_sha:'a'.repeat(40),verification_run_id:123,
      contract_tests_passed:true,ffmpeg_smoke_passed:true,additional_cost_budget_eur:0,
      verification_receipt:{state:'ARCHIVAL_PIPELINE_VERIFIED',tested_sha:'a'.repeat(40),run_id:123,
        quality_gates_weakened:false,episode_id:episode.episode_id,plan_sha256:'b'.repeat(64)}}}));
  const third=plans[2], manifest='c'.repeat(64);
  Object.assign(third,{narration_profile:'de-recorded-narrator-v1',recorded_narration:{manifest_sha256:manifest},
    scenes:Array.from({length:8},()=>({visual:'route',local_illustration:'coast'}))});
  third.production_route.schema='tayvoriq-local-illustration-route-v1';
  third.production_route.state='LOCAL_ILLUSTRATION_PIPELINE_VERIFIED';
  Object.assign(third.production_route.verification_receipt,{schema:'tayvoriq-local-illustration-verification-v1',
    state:third.production_route.state,recording_manifest_sha256:manifest,verified_visual_scenes:8});
  const receipt=plan=>({review_id:String(plan.episode_number),request_id:'story-'+plan.episode_id,
    platforms:{youtube:{status:'PUBLISHED',url:'https://www.youtube.com/watch?v=ABCDEFGHIJK'},
      tiktok:{status:'MANUAL_UPLOAD_REQUIRED'}},source_context:{story_plan:plan}});
  const records=[receipt(plans[0])];
  const messages=[];
  t.mock.method(globalThis,'fetch',async(url,options={})=>{
    if(url.includes('api.telegram.org')){messages.push(JSON.parse(options.body));return Response.json({ok:true,result:{message_id:100}});}
    if(url.endsWith('tayvoriq-story-profile.json'))return Response.json({enabled:false,episodes:plans.map(p=>p.episode_id),series:[season.series_id]});
    if(url.includes('/story-series/'))return Response.json(season);
    if(url.endsWith('tayvoriq-video-archive.json'))return Response.json({schema:'tayvoriq-video-archive-v1',records});
    return Response.json(plans.find(p=>url.endsWith(p.episode_id+'.json')));
  });
  const ask=()=>storyTelegram(new Request('https://worker.test/',{method:'POST',headers:{'X-Telegram-Bot-Api-Secret-Token':'secret'},
    body:JSON.stringify({message:{message_id:81,chat:{id:42},text:'/geschichte'}})}),env);
  const buttons=()=>messages.flatMap(m=>m.reply_markup?.inline_keyboard.flat().map(b=>b.callback_data)||[]);
  await ask();assert.deepEqual(buttons(),['tayvoriq:story:garbo']);
  records.push(receipt(plans[1]));messages.length=0;
  await ask();assert.deepEqual(buttons(),['tayvoriq:story:mincemeat']);
});
