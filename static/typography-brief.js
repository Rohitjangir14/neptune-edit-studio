/* A readable, source-bound request for the attached reviewer; never auto-sends media. */
(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const fields = {'delivery-treatment':'treatment','delivery-feeling':'desired_feeling',
    'creative-audience':'audience','brief':'scene_notes','creative-music':'music_notes','creative-wording':'wording_notes'};
  window.NeptuneTypographyBrief = {create({state,request,status,onChange = () => {}}) {
    let serial=0,packet=null;
    const motion=window.NeptuneTypographyMotionChoice?.create({request,state,onChange:()=>{bind();onChange();}});
    function bind() {
      serial++;packet=null;$('creative-request').value='';$('creative-request-panel').hidden=true;
      $('creative-copy').disabled=true;$('creative-request-status').textContent='Describe the moment, then prepare a scene review. An attached reviewer supplies the creative choices.';
      $('creative-taste-note').textContent=$('creative-use-taste').checked ? 'Your saved taste will be included; this scene brief takes precedence.' : 'This request will use only the scene brief.';
    }
    function read() {
      const result={};for(const [id,name] of Object.entries(fields))result[name]=$(id).value.trim();
      if(!result.desired_feeling || !result.audience || !result.scene_notes || !result.music_notes)
        throw Error('Describe the feeling, audience, scene and music direction first. Use “No music” when appropriate.');
      const preference=motion?.read();
      return {...result,use_saved_taste:$('creative-use-taste').checked,...(preference?{motion_preference:preference}:{})};
    }
    function show(result) {
      if(!/^[a-f0-9]{64}$/.test(result.brief_id)||result.status!=='awaiting_attached_review'||result.provider_invoked!==false)
        throw Error('The creative request could not be verified. Prepare it again.');
      packet=result;$('creative-request').value=result.review_request;$('creative-request-panel').hidden=false;
      $('creative-copy').disabled=false;$('creative-request-link').href=result.editor_url;
      $('creative-use-taste').checked=Boolean(result.taste);
      motion?.show(result.motion_preference,result.motion_rules);
      $('creative-taste-note').textContent=result.taste ? `${result.taste.name} included in this request. The scene brief takes precedence.` : 'No saved taste was included in this request.';
      $('creative-request-status').textContent='Ready for attached-agent review. Copy this request into the conversation; no words have been generated or added to the timeline.';
    }
    async function prepare(job,brief) {
      bind();const generation=serial,revision=state()?.revision;
      const {use_saved_taste,motion_preference,...direction}=brief;
      const result=await request('/api/typography/delivery/brief',{expected_revision:revision,job_id:job.job_id,brief:direction,use_saved_taste,...(motion_preference?{motion_preference}:{})});
      if(generation!==serial||state()?.revision!==revision)return;
      if(result.revision!==revision||result.job_id!==job.job_id)throw Error('The creative request belongs to a changed project.');
      show(result);status('Scene evidence and creative request ready. Ask the attached reviewer to prepare choices.');
    }
    async function load(job,id) {
      bind();const generation=serial,revision=state()?.revision;
      if(![job,id].every(value=>/^[a-f0-9]{64}$/.test(value)))throw Error('Invalid creative request identity.');
      const result=await request(`/api/typography/jobs/${job}/briefs/${id}`);
      if(generation!==serial||state()?.revision!==revision)return;
      if(result.revision!==revision||result.job_id!==job||result.brief_id!==id)throw Error('Refresh the changed creative request.');
      for(const [element,name] of Object.entries(fields))$(element).value=result.brief[name];
      show(result);
    }
    for(const id of [...Object.keys(fields),'start','end','language','creative-use-taste'])$(id).addEventListener('input',()=>{bind();onChange();});
    $('creative-motion-library')?.addEventListener('click',event=>{
      if(!motion)return;
      const values={fields:Object.fromEntries([...Object.keys(fields),'start','end','language'].map(id=>[id,$(id).value])),use_saved_taste:$('creative-use-taste').checked};
      if(!motion.saveDraft(values))event.preventDefault();
    });
    async function restoreMotionNavigation(){
      if(!motion)return;
      const result=await motion.restore();let changed=result.changed;
      if(result.draft&&result.draft.fields&&typeof result.draft.use_saved_taste==='boolean'){
        for(const id of [...Object.keys(fields),'start','end','language']){
          const value=result.draft.fields[id];if(typeof value==='string'&&value.length<=4000){changed=changed||$(id).value!==value;$(id).value=value;}
        }
        changed=changed||$('creative-use-taste').checked!==result.draft.use_saved_taste;$('creative-use-taste').checked=result.draft.use_saved_taste;
      }
      if(changed){bind();onChange();}
    }
    $('creative-copy').onclick=async()=>{
      const current=packet;if(!current||current.revision!==state()?.revision){bind();status('Prepare a current creative request first.');return;}
      try {await navigator.clipboard.writeText(current.review_request);if(packet===current)status('Review request copied. Paste it into the attached-agent conversation.');}
      catch {if(packet===current){$('creative-request').focus();$('creative-request').select();status('Select and copy the highlighted review request.');}}
    };
    bind();return {bind,read,prepare,load,restoreMotionNavigation,current:()=>packet};
  }};
})();
