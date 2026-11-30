/* Brief navigation only. Drafts never contain approvals or timeline edits. */
(() => {
 'use strict';
 const handoff=['motion_rule','motion_library','motion_draft'];
 function returnURL(raw,origin){try{const u=new URL(raw,origin);return u.origin===origin&&u.pathname==='/static/typography.html'&&!u.username&&!u.password?u:null;}catch{return null;}}
 function contextKey(url){const u=new URL(url);for(const key of [...handoff,'delivery_id'])u.searchParams.delete(key);u.searchParams.sort();return u.pathname+u.search;}
 window.NeptuneTypographyMotionChoice={returnURL,contextKey,create({request,state,onChange=()=>{}}){
  const select=document.getElementById('creative-motion-direction'),note=document.getElementById('creative-motion-note'),link=document.getElementById('creative-motion-library');
  let catalogue=null,selectedHash=null,pendingSaved=null,restored=false;
  function setContextLink(){
   const current=returnURL(window.location.href,window.location.origin);if(!current)return;
   for(const key of handoff)current.searchParams.delete(key);
   link.href='/static/motion-library.html?return_to='+encodeURIComponent(current.pathname+current.search);
  }
  setContextLink();
  select.disabled=true;
  const ready=(async()=>{try{
   const data=await request('/api/typography/motion-rules');
   if(!/^[a-f0-9]{64}$/.test(data.fingerprint)||!Array.isArray(data.rules))throw Error('Motion directions could not be verified.');
   catalogue=data;select.replaceChildren(new Option('Let the reviewer propose',''));
   for(const rule of data.rules)select.add(new Option(rule.name,rule.id));select.disabled=false;
   if(pendingSaved)show(...pendingSaved);else note.textContent='Guide the next review; the timeline changes only after preview and approval.';
   return true;
  }catch(error){note.textContent=error.message;return false;}})();
  function read(){
   if(!catalogue){if(pendingSaved?.[0])throw Error('Wait for motion directions before preparing a new brief.');return null;}
   if(!select.value)return null;
   if(!catalogue.rules.some(r=>r.id===select.value)||selectedHash!==catalogue.fingerprint)throw Error('Choose a current motion direction again.');
   return {rule_id:select.value,library_sha256:selectedHash};
  }
  function show(preference,snapshot){
   pendingSaved=[preference,snapshot];
   if(!catalogue)return;
   select.value='';selectedHash=null;
   if(!preference){note.textContent='The reviewer can propose the direction for this brief.';return;}
   const old=snapshot?.data?.directions?.rules?.find(r=>r.id===preference.rule_id);
   if(preference.library_sha256!==catalogue.fingerprint||!catalogue.rules.some(r=>r.id===preference.rule_id)){
    note.textContent=`The saved brief used ${old?.name||preference.rule_id} from an earlier library. Select a direction again for a new review.`;return;
   }
   select.value=preference.rule_id;selectedHash=preference.library_sha256;
   note.textContent='Saved preference for this brief. Preview and approve the resulting design before applying.';
  }
  select.addEventListener('input',()=>{pendingSaved=null;selectedHash=select.value?catalogue?.fingerprint:null;note.textContent='Motion preference changed. Prepare a fresh review request.';onChange();});
  function saveDraft(values){
   try{
    const origin=window.location.origin,current=returnURL(window.location.href,origin),revision=state()?.revision;
    if(!current||!Number.isInteger(revision))throw Error('Wait for the current project before browsing.');
    const token=window.crypto.randomUUID(),draft={policy:'type-motion-draft-v1',revision,context:contextKey(current),values:{...values,motion_preference:read()}};
    const payload=JSON.stringify(draft);if(payload.length>16000)throw Error('The brief draft is too large to keep while browsing.');
    window.sessionStorage.setItem('neptune.motion-draft.'+token,payload);
    current.searchParams.set('motion_draft',token);
    link.href='/static/motion-library.html?return_to='+encodeURIComponent(current.pathname+current.search);
    return true;
   }catch(error){note.textContent='Could not keep this draft: '+error.message;return false;}
  }
  async function restore(){
   if(restored)return {draft:null,changed:false};restored=true;await ready;
   const url=new URL(window.location.href),token=url.searchParams.get('motion_draft');let draft=null,draftRejected=false;
   if(token&&/^[a-f0-9-]{36}$/.test(token)){
    try{
     const raw=window.sessionStorage.getItem('neptune.motion-draft.'+token);if(raw&&raw.length<=16000){const saved=JSON.parse(raw);
      if(saved.policy==='type-motion-draft-v1'&&saved.revision===state()?.revision&&saved.context===contextKey(url)){
       draft=saved.values;window.sessionStorage.removeItem('neptune.motion-draft.'+token);
      }else{draftRejected=true;note.textContent='The project or edit context changed. The earlier brief draft has been kept in this tab.';}
     }
    }catch(error){note.textContent='The earlier brief draft is unavailable: '+error.message;}
   }
   const requested=url.searchParams.get('motion_rule'),hasRequested=url.searchParams.has('motion_rule');let changed=hasRequested;
   if(!hasRequested&&draft&&Object.prototype.hasOwnProperty.call(draft,'motion_preference')){
    const previous=read();show(draft.motion_preference,null);changed=JSON.stringify(previous)!==JSON.stringify(read());
   }
   if(hasRequested){
    select.value='';selectedHash=null;
    if(!draftRejected&&catalogue&&url.searchParams.get('motion_library')===catalogue.fingerprint&&catalogue.rules.some(r=>r.id===requested)){
     select.value=requested;selectedHash=catalogue.fingerprint;note.textContent='Direction selected for a fresh review. Existing text and motion are unchanged.';
    }else if(!draftRejected)note.textContent='The requested direction or library changed. Choose a current direction before preparing a review.';
    url.searchParams.delete('delivery_id');
   }
   for(const key of handoff)url.searchParams.delete(key);
   window.history?.replaceState(null,'',url.pathname+url.search+url.hash);
   setContextLink();
   return {draft,changed};
  }
  return {ready,read,show,saveDraft,restore};
 }};
})();
