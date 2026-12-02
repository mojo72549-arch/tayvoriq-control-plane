// Read-only reporting of verified automation readiness.
const ROOT='https://raw.githubusercontent.com/mojo72549-arch/tayvoriq-control-plane/main/';
export async function autonomyTelegram(request,env){
  if(request.method!=='POST'||!env.TELEGRAM_WEBHOOK_SECRET||
      request.headers.get('X-Telegram-Bot-Api-Secret-Token')!==env.TELEGRAM_WEBHOOK_SECRET)return null;
  let update;try{update=await request.clone().json();}catch{return null;}
  if(!/^\/(automatik|automation)(?:@\w+)?$/.test(String(update.message?.text||'').trim()))return null;
  if(String(update.message?.chat?.id||'')!==String(env.TELEGRAM_CHAT_ID))return new Response('ignored');
  let text='TAYVORIQ · Automatik\nNoch kein bestätigter Automatikstatus.';
  try{
    const response=await fetch(ROOT+'state/tayvoriq-autonomous-editorial.json',{cache:'no-store'});
    if(!response.ok)throw Error('AUTONOMY_STATUS_UNAVAILABLE');
    const data=await response.json();
    if(data.schema!=='tayvoriq-autonomous-editorial-status-v1')throw Error('AUTONOMY_STATUS_INVALID');
    text='TAYVORIQ · Automatik\nStand: '+data.checked_at+
      '\nTagesziel: '+data.daily_target+' Videos zur Freigabe. Ausbauziel 3–4 nach bestätigter Kapazität.'+
      '\nVeröffentlichung: ausschließlich nach deiner Videofreigabe.'+
      '\nQualitätsreferenz GARBO: '+(data.quality_reference_verified?'verifiziert':'noch nicht bestätigt')+
      '\nAktuelle Trends: bestehender Morgen-/Abend-Scheduler konfiguriert.'+
      '\nNeue Geschichten: '+(data.automatic_evergreen_route==='NOT_VERIFIED'?'Automatikroute noch nicht verifiziert':'Status prüfen')+
      '\nWiederverwendbare Erzählerstimme: '+(data.reusable_narrator_verified?'verifiziert':'neuer Text muss noch verifiziert werden')+
      '\nPerformance: '+data.public_performance_status+
      '\nAktiver Produktionsauftrag: '+(data.active_production?'ja':'nein');
    for(const story of data.next_story||[])text+='\nNächste Folge: '+story.episode_number+' · '+story.title+' — '+(story.plan_contract_valid?'Produktionsroute prüfen':'Quellen und Produktionsplan vorbereiten');
    text+='\nKeine neuen kostenpflichtigen Dienste oder automatischen Veröffentlichungen.';
  }catch{}
  const response=await fetch('https://api.telegram.org/bot'+env.TELEGRAM_BOT_TOKEN+'/sendMessage',{
    method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({chat_id:env.TELEGRAM_CHAT_ID,text:text.slice(0,3900)})});
  const body=await response.json();
  if(!response.ok||!body.ok)return new Response('autonomy delivery unconfirmed',{status:502});
  return new Response('autonomy delivered');
}
