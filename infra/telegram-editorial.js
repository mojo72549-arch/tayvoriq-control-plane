import {projectCouncil} from './editorial-council-view.js';
const ROOT='https://raw.githubusercontent.com/mojo72549-arch/tayvoriq-control-plane/main/';
const statuses={ADVISORY_COMPLETE:'Vier Rollen haben ihre Empfehlungen übergeben.',PARTIAL:'Nur ein Teil der Rollen hat geantwortet.',
 UNAVAILABLE:'Modellantwort nicht bestätigt.',SKIPPED_BUDGET:'Zum Schutz des Produktionszeitbudgets ausgelassen.'};
export async function editorialTelegram(request,env){
  if(request.method!=='POST'||!env.TELEGRAM_WEBHOOK_SECRET||
      request.headers.get('X-Telegram-Bot-Api-Secret-Token')!==env.TELEGRAM_WEBHOOK_SECRET)return null;
  let update;try{update=await request.clone().json();}catch{return null;}
  if(!/^\/(redaktion|agenten)(?:@\w+)?$/.test(String(update.message?.text||'').trim()))return null;
  if(String(update.message?.chat?.id||'')!==String(env.TELEGRAM_CHAT_ID))return new Response('ignored');
  let text='TAYVORIQ · Redaktion\nFür den aktuellen Auftrag liegt noch kein gebundener Agentenbericht vor.';
  try{
    const read=async path=>{
      const response=await fetch(ROOT+path,{cache:'no-store'});
      if(!response.ok)throw Error('council_unavailable');
      return response.json();
    };
    const owner=await read('.github/state/tayvoriq-active-production-request.json');
    if(!/^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$/.test(owner.request_id||''))throw Error('no_current_request');
    const data=await read('requests/'+owner.request_id+'.json');
    const report=projectCouncil(data,owner);
    if(report){
      text='TAYVORIQ · Redaktion\n'+report.topic+'\n'+statuses[report.status]+'\n';
      for(const row of report.messages)text+='\n'+row.label+' · '+row.model+'\n'+
        row.recommendation.slice(0,420)+(row.open_issues.length?'\nOffen: '+row.open_issues.join('; ').slice(0,230):'')+'\n';
      text+='\nNur Empfehlungen; Qualitätsprüfungen und deine abschließende Videofreigabe bleiben verbindlich.';
    }
  }catch{}
  const response=await fetch('https://api.telegram.org/bot'+env.TELEGRAM_BOT_TOKEN+'/sendMessage',{
    method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({chat_id:env.TELEGRAM_CHAT_ID,text:text.slice(0,3900)})});
  const result=await response.json();
  if(!response.ok||!result.ok||!Number.isSafeInteger(result.result?.message_id)||result.result.message_id<=0)
    return new Response('editorial delivery unconfirmed',{status:502});
  return new Response('editorial delivered');
}
