/* Saved native video sections share the visible picture, caption and audio clock. */
(() => {
 'use strict';
 const terminal = phase => ['completed','failed','cancelled','interrupted'].includes(phase);
 const delay = ms => new Promise(resolve => setTimeout(resolve,ms));
 window.NeptuneNativePlayback = {create(host) {
  const movie=document.createElement('video'),note=document.createElement('p');
  movie.className='native-timeline-playback';movie.playsInline=true;movie.preload='metadata';movie.loop=false;
  movie.setAttribute('aria-label','Saved timeline playback');
  Object.assign(movie.style,{position:'absolute',inset:'0',width:'100%',height:'100%',objectFit:'contain',pointerEvents:'none',zIndex:'0',visibility:'hidden'});
  note.className='native-playback-status';note.setAttribute('role','status');note.hidden=true;
  Object.assign(note.style,{position:'absolute',bottom:'12px',left:'12px',right:'12px',padding:'8px',background:'#141c2e',color:'#fff',fontSize:'13px',zIndex:'20',pointerEvents:'none'});
  host.video.insertAdjacentElement('afterend',movie);host.video.parentElement.append(note);
  let dead=false,serial=0,active=null,preparing=false,intent=false,held=0,owner=null,cache=[],prefetch=null,guardBusy=false,guardAfter=0,checking=false,atEnd=false,totalFrames=null;
  const duration=()=>host.duration(),fps=()=>host.timeline.fps_num/host.timeline.fps_den;
  const frameTime=n=>Math.round(n*1000000/fps()),frameAt=seconds=>Math.max(0,Math.min(Math.round(seconds*fps()),totalFrames===null?Infinity:totalFrames-1));
  const audio=()=>host.playbackAudio?.()||{role:'mix',muted:false};
  const configuration=()=>({revision:host.projectRevision,captions_visible:host.monitorCaptions,overlays_visible:host.monitorOverlays,audio_role:audio().role});
  const key=c=>JSON.stringify(c),engaged=()=>!!active||preparing;
  const time=()=>atEnd?duration():active?Math.min(duration(),active.review.output_start_us/1e6+movie.currentTime):held;
  function message(text){note.textContent=text;note.hidden=!text;}
  async function request(url,body) {
   const response=await fetch(url,body===undefined?{cache:'no-store'}:{method:'POST',headers:{'Content-Type':'application/json','X-Neptune-Revision':String(host.projectRevision)},body:JSON.stringify(body)});
   const result=await response.json();if(!response.ok){const error=Error(typeof result.detail==='string'?result.detail:result.error||'Playback preparation failed');error.http=response.status;throw error;}return result;
  }
  function notify(){host.notifyTransport();host.video.dispatchEvent(new Event('timeupdate'));}
  function cancelOwner(){if(owner){const own=owner;own.cancelled=true;if(own.job&&!own.cancelSent){own.cancelSent=true;request(`/api/performance/jobs/${own.job}/cancel`,{}).catch(()=>{own.cancelSent=false;});}}}
  function restore(seconds){active=null;preparing=false;atEnd=false;held=seconds;movie.pause();movie.style.visibility='hidden';host.playing=false;host.seek(seconds);notify();}
  function validate(review,config) {
   if(!Number.isInteger(review.fps_num)||!Number.isInteger(review.fps_den)||review.fps_den<=0||review.fps_num/review.fps_den<1||review.fps_num/review.fps_den>60)throw Error('Invalid playback frame clock');
   if(!Number.isFinite(fps())){host.timeline.fps_num=review.fps_num;host.timeline.fps_den=review.fps_den;}
   if(review.policy!=='saved-native-playback-v1'||review.revision!==config.revision||review.fps_num!==host.timeline.fps_num||review.fps_den!==host.timeline.fps_den||
    !Number.isInteger(review.first_frame)||!Number.isInteger(review.stop_frame)||!Number.isInteger(review.total_frames)||review.stop_frame>review.total_frames||review.first_frame<0||review.stop_frame<=review.first_frame||review.stop_frame-review.first_frame>360||
    review.output_start_us!==frameTime(review.first_frame)||review.output_stop_us!==frameTime(review.stop_frame)||
    review.captions_visible!==config.captions_visible||review.overlays_visible!==config.overlays_visible||review.audio_role!==config.audio_role)throw Error('Playback review does not match this saved timeline');
   totalFrames=review.total_frames;
  }
  async function verify(entry){const response=await fetch(entry.url,{cache:'no-store',headers:{Range:'bytes=0-0'}});if(!response.ok)throw Error('Playback source or project changed; refresh before playing');await response.arrayBuffer();}
  async function windowAt(seconds,config,generation=serial) {
   if(dead||generation!==serial||!intent)throw Error('Playback preparation cancelled');
   const frame=frameAt(seconds),signature=key(config);
   const cached=cache.find(e=>e.signature===signature&&e.review.first_frame<=frame&&frame<e.review.stop_frame);
   if(cached){await verify(cached);return cached;}
   if(owner){const prior=owner;try{await prior.done;}catch(error){if(!prior.cancelled)throw error;}return windowAt(seconds,config,generation);}
   const own={job:null,cancelled:false,cancelSent:false,done:null,frame,signature};owner=own;
   own.done=(async()=>{
    const body={expected_revision:config.revision,request_key:crypto.randomUUID(),start_us:Number.isFinite(frame)?frameTime(frame):Math.round(seconds*1e6),captions_visible:config.captions_visible,overlays_visible:config.overlays_visible,audio_role:config.audio_role};
    let result;
    for(;;){try{result=await request('/api/performance/playback',body);break;}catch(error){if(error.http&&error.http<500)throw error;message('Checking playback preparation; its outcome is not known yet.');await delay(1000);}}
    validate(result.review,config);own.job=result.job.id;
    for(;;){
     if(own.cancelled&&!own.cancelSent){own.cancelSent=true;try{await request(`/api/performance/jobs/${own.job}/cancel`,{});}catch(error){own.cancelSent=false;message('Cancellation status unavailable; waiting for the same job.');}}
     let status;
     try{status=await request(`/api/performance/jobs/${own.job}`);}catch(error){if(error.http===404)throw error;message('Playback status unavailable; waiting for the same job.');await delay(1000);continue;}
     if(status.stale){own.cancelled=true;message('Project changed; waiting for playback preparation to stop.');}
     if(terminal(status.phase)){
      if(status.phase!=='completed'||own.cancelled)throw Error(own.cancelled?'Playback preparation cancelled':status.error||'Playback preparation failed');
      if(!status.files?.video)throw Error('Playback movie was not published');
      const entry={signature,review:result.review,id:own.job,url:`/api/performance/jobs/${own.job}/files/video`};
      cache.push(entry);if(cache.length>4)cache.shift();return entry;
     }
     if(status.phase==='recovery_required')message('Playback preparation needs recovery; another job cannot start yet.');
     await delay(status.phase==='recovery_required'?2000:250);
    }
   })();
   try{return await own.done;}finally{if(owner===own)owner=null;}
  }
  async function guardActive(){
   if(dead||!active||!intent||guardBusy||Date.now()<guardAfter)return;
   guardBusy=true;const entry=active,generation=serial;
   try{
    for(;;){
     if(dead||generation!==serial||active!==entry)return;
     let status;
     try{status=await request(`/api/performance/jobs/${entry.id}`);}
     catch(error){
      if(error.http===404)throw Error('Saved playback is unavailable; refresh Studio.');
      checking=true;movie.pause();message('Checking saved playback; waiting for the same review.');await delay(1000);continue;
     }
     if(dead||generation!==serial||active!==entry)return;
     if(status.stale||status.revision!==host.projectRevision)throw Error('Project changed. Refresh Studio before playing.');
     if(status.phase!=='completed')throw Error('Saved playback is no longer complete. Prepare it again.');
     break;
    }
    if(checking&&intent){await verify(entry);checking=false;message('');await movie.play();}
   }catch(error){if(!dead&&generation===serial){const at=time();serial++;intent=false;restore(at);message(error.message);}}
   finally{checking=false;guardBusy=false;guardAfter=Date.now()+500;}
  }
  function warmNext(){
   if(!active||!intent||prefetch||active.review.stop_frame>=active.review.total_frames)return;
   const target=active.review.output_stop_us/1e6,config=configuration(),generation=serial;
   prefetch=windowAt(target,config).catch(error=>{if(!dead&&generation===serial&&intent)message('Next section: '+error.message);}).finally(()=>{prefetch=null;});
  }
  async function load(entry,target,generation) {
   if(movie.src!==new URL(entry.url,location.href).href){
    await new Promise((resolve,reject)=>{
     const done=()=>{movie.removeEventListener('loadedmetadata',ready);movie.removeEventListener('error',failed);};
     const ready=()=>{done();resolve();},failed=()=>{done();reject(Error('Prepared playback could not load'));};
     movie.addEventListener('loadedmetadata',ready);movie.addEventListener('error',failed);movie.src=entry.url;movie.load();
    });
   }
   if(dead||generation!==serial)return;
   active=entry;preparing=false;atEnd=false;held=target;movie.playbackRate=1;movie.muted=!!audio().muted;
   movie.currentTime=Math.max(0,(frameTime(frameAt(target))-entry.review.output_start_us)/1e6);
   movie.dataset.outputStartUs=String(entry.review.output_start_us);movie.dataset.stopFrame=String(entry.review.stop_frame);movie.dataset.totalFrames=String(entry.review.total_frames);
   host.previewSeekVersion++;if(host.previewImage)host.previewImage.style.visibility='hidden';host.video.style.opacity='0';movie.style.visibility='';
   message('');await movie.play();if(dead||generation!==serial){movie.pause();return;}notify();warmNext();
  }
  async function playAt(seconds) {
   const target=seconds>=duration()?0:Math.max(0,seconds),generation=++serial;intent=true;atEnd=false;held=target;if(owner&&(owner.frame!==frameAt(target)||owner.signature!==key(configuration())))cancelOwner();
   host.stopGapClock();host.video.pause();host.playing=false;
   const existing=active&&active.signature===key(configuration())&&active.review.first_frame<=frameAt(target)&&frameAt(target)<active.review.stop_frame?active:null;
   if(!existing){active=null;movie.pause();movie.style.visibility='hidden';preparing=true;}
   notify();message(existing?'':'Preparing this section. Pause cancels.');
   try{const entry=existing?(await verify(existing),existing):await windowAt(target,configuration());if(dead||generation!==serial||!intent)return;await load(entry,target,generation);}
   catch(error){if(dead||generation!==serial)return;intent=false;restore(target);message(error.message);throw error;}
  }
  movie.addEventListener('timeupdate',()=>{if(active){host.video.dispatchEvent(new Event('timeupdate'));warmNext();guardActive();}});
  movie.addEventListener('pause',()=>{if(active&&!dead&&!movie.ended&&!preparing&&!checking){intent=false;notify();}});
  movie.addEventListener('ended',()=>{
   if(!active||!intent)return;const more=active.review.stop_frame<active.review.total_frames,target=active.review.output_stop_us/1e6;
   if(more||host.video.loop)playAt(more?target:0).catch(()=>{});
   else{intent=false;atEnd=true;held=duration();notify();}
  });
  movie.addEventListener('error',()=>{if(active&&!dead){const at=time();intent=false;serial++;restore(at);message('Prepared playback is unavailable. Refresh before playing.');}});
  return {
   get engaged(){return engaged();},get active(){return !!active;},get preparing(){return preparing;},get video(){return movie;},
   isPlaying:()=>intent,outputTime:time,
   play:()=>playAt(engaged()?time():host.sourceOutputTime()),
   pause(){const at=engaged()?time():host.sourceOutputTime();serial++;intent=false;cancelOwner();movie.pause();if(preparing)restore(at);else notify();message('');},
   seek(seconds){const resume=intent&&seconds<duration();serial++;intent=false;cancelOwner();movie.pause();held=seconds;atEnd=seconds>=duration();
    if(active&&active.signature===key(configuration())&&active.review.first_frame<=frameAt(seconds)&&frameAt(seconds)<active.review.stop_frame){movie.currentTime=Math.max(0,(frameTime(frameAt(seconds))-active.review.output_start_us)/1e6);notify();if(resume)playAt(seconds).catch(()=>{});}
    else{restore(seconds);if(resume)playAt(seconds).catch(()=>{});}
   },
   invalidate(){const at=engaged()?time():host.sourceOutputTime(),resume=intent;serial++;intent=false;cancelOwner();cache=[];restore(at);if(resume)playAt(at).catch(()=>{});},
   audioChanged(){if(!engaged())return;if(active?.signature===key(configuration()))movie.muted=!!audio().muted;else this.invalidate();},
   destroy(){dead=true;serial++;intent=false;cancelOwner();movie.pause();movie.removeAttribute('src');movie.load();movie.remove();note.remove();cache=[];active=null;preparing=false;}
  };
 }};
})();
