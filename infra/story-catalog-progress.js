// Pure catalogue projection. The immutable publication archive is the authority.
export function publishedEpisode(record, series, episode) {
  const yt=record?.platforms?.youtube, plan=record?.source_context?.story_plan;
  const id=String(yt?.url||'').match(/^https:\/\/www\.youtube\.com\/(?:shorts\/|watch\?v=)([\w-]{11})$/);
  return Boolean(record?.kind!=='rejected_version' && record?.request_id && yt?.status==='PUBLISHED'
    && id && (!yt.video_id || yt.video_id===id[1]) && plan
    && plan.series_id===series.series_id && plan.season_id===series.season_id
    && plan.episode_id===episode.episode_id && plan.episode_number===episode.episode_number);
}
export function projectStoryCatalog(episodes, series, archive) {
  const archiveAvailable=archive?.schema==='tayvoriq-video-archive-v1' && Array.isArray(archive.records);
  const completed=[], projected=[], known=new Map();
  for(const season of series){
    let nextFound=false;
    const rows=[...season.episodes].sort((a,b)=>a.episode_number-b.episode_number).map(item=>{
      const plan=episodes.find(e=>e.episode_id===item.episode_id && e.series_id===season.series_id
        && e.season_id===season.season_id && e.episode_number===item.episode_number);
      const record=archiveAvailable?archive.records.find(r=>publishedEpisode(r,season,item)):null;
      const isNext=archiveAvailable&&!record&&!nextFound;
      if(!record)nextFound=true;
      const row={...item,...plan,series_id:season.series_id,season_id:season.season_id,
        series_name:season.name,season_name:season.season_name,
        production_available:Boolean(isNext&&plan?.production_available),
        publication_state:record?'ARCHIVED':!archiveAvailable?'ARCHIVE_UNAVAILABLE':isNext?
          (plan?.production_available?'NEXT_READY':'NEXT_PREPARATION_REQUIRED'):'WAITING',
        is_next:isNext};
      known.set(item.episode_id,row);
      if(record)completed.push({episode_id:item.episode_id,series_id:season.series_id,
        episode_number:item.episode_number,review_id:record.review_id,tiktok_status:record.platforms?.tiktok?.status||'UNVERIFIED'});
      return row;
    });
    projected.push({...season,episodes:rows});
  }
  return {archive_available:archiveAvailable,series:projected,completed,
    episodes:episodes.map(episode=>known.get(episode.episode_id)||{...episode,
      production_available:episode.series_id?false:episode.production_available})};
}

export function seriesPilotAvailable(episode){
  const route=episode?.production_route,proof=route?.verification_receipt;
  const ghostArmy=episode?.episode_id==='geisterarmee'&&episode.episode_number===1;
  const followUp=Number.isSafeInteger(episode?.episode_number)&&episode.episode_number>1
    &&/^[a-z0-9-]{3,40}$/.test(episode.episode_id||'')
    &&proof?.episode_id===episode.episode_id&&/^[a-f0-9]{64}$/.test(proof.plan_sha256||'');
  const archival=route?.schema==='tayvoriq-archival-pilot-route-v1'
    &&route.state==='ARCHIVAL_PIPELINE_VERIFIED';
  const manifest=episode?.recorded_narration?.manifest_sha256;
  const illustrated=followUp&&route?.schema==='tayvoriq-local-illustration-route-v1'
    &&route.state==='LOCAL_ILLUSTRATION_PIPELINE_VERIFIED'
    &&proof?.schema==='tayvoriq-local-illustration-verification-v1'
    &&episode.narration_profile==='de-recorded-narrator-v1'&&/^[a-f0-9]{64}$/.test(manifest||'')
    &&proof.recording_manifest_sha256===manifest&&Array.isArray(episode.scenes)&&episode.scenes.length>=8
    &&proof.verified_visual_scenes===episode.scenes.length
    &&episode.scenes.every(scene=>scene.local_illustration&&scene.visual!=='archive'&&!scene.pexels_queries?.length);
  return episode?.series_id==='unglaublich-aber-passiert'&&(ghostArmy||followUp)
    &&(archival||illustrated)&&route.contract_tests_passed===true
    &&route.ffmpeg_smoke_passed===true&&route.additional_cost_budget_eur===0
    &&/^[a-f0-9]{40}$/.test(route.implementation_sha||'')
    &&Number.isSafeInteger(route.verification_run_id)&&route.verification_run_id>0
    &&proof?.state===route.state&&proof.tested_sha===route.implementation_sha
    &&proof.run_id===route.verification_run_id&&proof.quality_gates_weakened===false;
}

