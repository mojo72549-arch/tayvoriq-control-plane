import {projectStoryCatalog,seriesPilotAvailable} from './story-catalog-progress.js';
const REPO='mojo72549-arch/tayvoriq-control-plane';

async function telegram(env,method,body){
  const response=await fetch('https://api.telegram.org/bot'+env.TELEGRAM_BOT_TOKEN+'/'+method,
    {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
  const result=await response.json();
  if(!response.ok||!result.ok)throw Error('story_telegram_unconfirmed');
  return result.result;
}

export async function storyTelegram(request,env){
  if(request.method!=='POST'||!env.TELEGRAM_WEBHOOK_SECRET||
    request.headers.get('X-Telegram-Bot-Api-Secret-Token')!==env.TELEGRAM_WEBHOOK_SECRET)return null;
  let update;try{update=await request.clone().json();}catch{return null;}
  const callback=update.callback_query,message=update.message||callback?.message;
  const chat=String(message?.chat?.id||'');
  const command=/^\/(?:geschichte|story)(?:@\w+)?$/.test(String(update.message?.text||'').trim());
  const match=String(callback?.data||'').match(/^tayvoriq:story:([a-z0-9-]{3,40})$/);
  if(!command&&!match)return null;
  if(chat!==String(env.TELEGRAM_CHAT_ID))return new Response('ignored');
  const raw='https://raw.githubusercontent.com/'+REPO+'/main/';
  const get=async path=>{
    const response=await fetch(raw+path,{headers:{'Cache-Control':'no-cache'}});
    if(!response.ok)throw Error('story_catalog_unavailable');
    return response.json();
  };
  try{
    const profile=await get('config/tayvoriq-story-profile.json');
    const episodes=(await Promise.all(profile.episodes.map(id=>get('config/story-episodes/'+id+'.json'))))
      .map(episode=>({...episode,production_available:profile.enabled===true||seriesPilotAvailable(episode)}));
    const series=await Promise.all((profile.series||[]).filter(id=>/^[a-z0-9-]{3,60}$/.test(id))
      .map(id=>get('config/story-series/'+id+'.json')));
    const archive=series.length?await get('state/tayvoriq-video-archive.json').catch(()=>null):null;
    const catalog=projectStoryCatalog(episodes,series,archive);
    if(command){
      const available=catalog.episodes.filter(episode=>episode.production_available);
      for(const episode of available){
        const id=episode.episode_id;
        await telegram(env,'sendMessage',{chat_id:chat,text:(episode.is_next?'Nächste Folge · ':'')+episode.title+'\n\n'+episode.question+
          '\nGeplant etwa '+episode.target_duration+' Sekunden.\n\n'+(episode.sources||[]).map(s=>s.publisher+'\n'+s.url).join('\n\n'),
          reply_markup:{inline_keyboard:[[{text:episode.is_next?'Nächste Folge starten':'Thema freigeben und produzieren',callback_data:'tayvoriq:story:'+id}]]}});
      }
      const next=catalog.series.flatMap(s=>s.episodes).filter(e=>e.is_next&&!e.production_available);
      for(const episode of next)await telegram(env,'sendMessage',{chat_id:chat,text:'Nächste Folge '+episode.episode_number+' · '+episode.title+'\nVorbereitung erforderlich: Quellen, Sprechertext, Visuals und Produktionsroute sind noch nicht vollständig bestätigt. Noch kein Start möglich.'});
      if(series.length&&!catalog.archive_available)await telegram(env,'sendMessage',{chat_id:chat,text:'Veröffentlichungsarchiv derzeit nicht erreichbar. Serienstarts werden zum Schutz vor Doppelproduktion blockiert.'});
      if(!available.length&&!next.length&&(!series.length||catalog.archive_available))
        await telegram(env,'sendMessage',{chat_id:chat,text:'Zurzeit keine weitere startbereite Geschichte. Veröffentlichte Folgen findest du im Archiv.'});
      return new Response('story choices delivered');
    }
    const selected=catalog.episodes.find(episode=>episode.episode_id===match[1]);
    if(!selected?.production_available){
      await telegram(env,'answerCallbackQuery',{callback_query_id:callback.id,text:selected?.publication_state==='ARCHIVED'?'Diese Folge ist bereits veröffentlicht und archiviert.':'Diese Geschichte ist noch nicht startbereit. Bitte /geschichte erneut öffnen.',show_alert:true});
      return new Response('story unavailable');
    }
    const id='telegram-story-'+message.message_id;
    const path='state/story-intents/'+id+'.json';
    const payload={action_id:id,episode_id:match[1],requested_via:'telegram_callback',
      telegram_message_id:message.message_id,requested_at:new Date().toISOString()};
    const response=await fetch('https://api.github.com/repos/'+REPO+'/contents/'+path,
      {method:'PUT',headers:{Authorization:'Bearer '+env.GITHUB_TOKEN,Accept:'application/vnd.github+json','Content-Type':'application/json','User-Agent':'tayvoriq-story'},
       body:JSON.stringify({branch:'main',message:'Approve story from Telegram',content:btoa(JSON.stringify(payload))})});
    if(!response.ok){
      if(![409,422].includes(response.status))throw Error('story_queue_unavailable');
      const prior=await get(path);
      if(prior.action_id!==id||prior.episode_id!==match[1]||prior.telegram_message_id!==message.message_id)throw Error('story_action_changed');
    }
    await telegram(env,'answerCallbackQuery',{callback_query_id:callback.id,text:'Themenfreigabe gespeichert. Die Produktion bestätigt ihre Übernahme.'});
    return new Response('story accepted');
  }catch{
    if(callback?.id)await telegram(env,'answerCallbackQuery',{callback_query_id:callback.id,text:'Die Geschichte konnte noch nicht bestätigt werden. Bitte erneut prüfen.',show_alert:true});
    return new Response('story unavailable');
  }
}
