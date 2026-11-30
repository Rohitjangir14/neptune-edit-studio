/* Evidence-led style choices on the existing finishing review. No project writer. */
(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  let host, getProposal, catalogue, loading = false, initialized = '', receipt = '', selected = '', dirty = false;
  const busyPhases = new Set(['analyzing','designing','drafting','exporting','reviewing_sources','preparing_edit','preflighting','local_preview','cancel_requested']);
  function el(tag, text) { const n = document.createElement(tag); if (text !== undefined) n.textContent = text; return n; }
  function field(parent, title, name, value = '', choices = null) {
    const label = el('label', title), n = el(choices ? 'select' : 'textarea'); n.dataset.styleField = name;
    if (choices) for (const [key, text] of choices) {const o = el('option', text); o.value = key; n.append(o);}
    n.value = value; label.append(n); parent.append(label); return n;
  }
  const value = (row, name) => row.querySelector(`[data-style-field="${name}"]`).value.trim();
  function check(parent, title, name, checked = false) {const label=el('label'); label.className='reel-check';const n=el('input');n.type='checkbox';n.dataset.styleField=name;n.checked=checked;label.append(n,el('span',title));parent.append(label);return n;}
  function familyOptions(family = '') {
    const select=$('styleFamily'); select.replaceChildren();const empty=el('option','Choose a creative family');empty.value='';select.append(empty);
    for(const f of new Set(catalogue.styles.map(s=>s.family))) {const o=el('option',f.replaceAll('_',' '));o.value=f;select.append(o);}
    select.value=family; directionOptions();
  }
  function directionOptions(ids = []) {
    const n=$('styleDirections');n.replaceChildren();
    for(const s of catalogue.styles.filter(s=>s.family===$('styleFamily').value)) {const o=el('option',s.name);o.value=s.style_id;o.selected=ids.includes(s.style_id);n.append(o);}
  }
  function connect(owner, proposal) {
    host=owner;getProposal=proposal;
    $('finishStylesMount').innerHTML=`<section class="reel-section" id="stylePanel">
      <h3>Choose a creative direction</h3>
      <p class="reel-note">Compare explained directions with the unchanged edit. Style names do not apply a LUT. Your observations and the editable controls below determine the actual proposal.</p>
      <div id="styleInputs"><label>Intent<textarea id="styleIntent" placeholder="Describe the purpose, mood, references and what must remain unchanged."></textarea></label>
      <div class="reel-row"><label>Style family<select id="styleFamily"><option value="">Loading library…</option></select></label><label>Preferred directions · optionally choose up to three<select id="styleDirections" multiple size="3"></select></label></div>
      <div class="reel-row"><label>Planning pace<select id="stylePace"><option value="preserve">Preserve current timing</option><option value="gentle">Gentle · guidance for reviewed edits</option><option value="balanced">Balanced · guidance for reviewed edits</option><option value="energetic">Energetic · guidance for reviewed edits</option></select></label><label>Text preference<select id="styleText"><option value="preserve">Preserve / review existing text</option><option value="none">No additional text</option><option value="sparse">Sparse</option><option value="reviewed_titles">Reviewed titles</option></select></label></div>
      <p class="reel-note">Current finishing preserves shot timing, transitions and the existing soundtrack. Pace and transition language guide deliberate specialist edits; they are not action or phrase recognition.</p>
      <label class="reel-check"><input id="styleColourCritical" type="checkbox"><span>Colour-critical product or outfit: preserve every current grade.</span></label>
      <label>Essential effect, if any<select id="styleEssential"><option value="">No essential special effect</option><option value="video_through_text">Video through text</option><option value="text_mask_zoom_through">Text-mask zoom through</option><option value="optical_flow_morph">Optical-flow morph</option><option value="calibrated_film_emulation">Calibrated film-stock emulation</option><option value="grain">Qualified film grain</option><option value="high_depth_hdr">High-depth HDR</option></select></label>
      <div id="styleObservations"></div>
      <label class="reel-check"><input id="styleSamplesReviewed" type="checkbox"><span>I inspected the cited samples. These are stills, not continuous motion or audio review.</span></label></div>
      <button id="styleRecommend">Explain suitable directions</button><p class="reel-note" id="styleStatus" role="status"></p><div id="styleCards"></div>
      <label class="reel-check"><input id="styleOmissions" type="checkbox"><span>I accept the disclosed omitted or unqualified effects.</span></label>
      <label class="reel-check"><input id="styleControlsReviewed" type="checkbox"><span>I reviewed the exact per-shot colour, framing, title and sound controls below.</span></label>
      <button id="stylePrepare" class="reel-primary">Prepare selected style with reviewed controls</button>
      <details><summary>My preference for this review</summary><p class="reel-note">Saved locally in this review only. It does not train a model or become a preference for other projects.</p><p id="styleSavedPreference"></p><label>Why I prefer this direction<textarea id="stylePreferenceReason"></textarea></label><label class="reel-check"><input id="styleRemember" type="checkbox"><span>Remember this choice for this review.</span></label><button id="styleSavePreference">Save preference</button><button id="styleResetPreference">Forget saved preference</button></details>
    </section>`;
    $('styleFamily').addEventListener('change',()=>{if(catalogue)directionOptions();});
    $('styleInputs').addEventListener('input',()=>{dirty=true;controls();});
    $('styleInputs').addEventListener('change',()=>{dirty=true;controls();});
    for(const id of ['styleOmissions','styleControlsReviewed','styleRemember'])$(id).addEventListener('change',controls);
    $('finishEditing').addEventListener('input',event=>{if(!event.target.closest('#stylePanel')){$('styleControlsReviewed').checked=false;controls();}});
    $('styleRecommend').addEventListener('click',host.action(recommend));
    $('stylePrepare').addEventListener('click',host.action(async()=>host.updateRun(await propose(getProposal()))));
    $('styleSavePreference').addEventListener('click',host.action(async()=>{
      const run=host.getRun();if(!selected || dirty)throw Error('Choose a current direction first.');
      host.updateRun(await host.request(`/api/creative-director/reels/${run.id}/styles/preference`,{expected_revision:host.currentRevision(),
        recommendation_receipt:receipt,style_id:selected,actor:host.actor(),reason:$('stylePreferenceReason').value.trim(),permission:$('styleRemember').checked}));
    }));
    $('styleResetPreference').addEventListener('click',host.action(async()=>{
      const run=host.getRun();host.updateRun(await host.request(`/api/creative-director/reels/${run.id}/styles/reset-preference`,{expected_revision:host.currentRevision()}));
    }));
  }
  async function loadCatalogue() {
    if(catalogue || loading)return;loading=true;
    try {catalogue=await host.request('/api/creative-director/reels/styles/catalogue');initialized='';render(host.getRun());}
    catch(error){$('styleStatus').textContent='Style library unavailable: '+error.message;}
    finally{loading=false;controls();}
  }
  function observationRow(shot,run,index,saved) {
    const card=el('fieldset');card.className='reel-section';card.dataset.clipId=shot.clip_id || shot.item_id;
    card.append(el('legend',shot.name || card.dataset.clipId));
    const images=el('div');images.className='reel-evidence';
    for(const iid of shot.image_ids || []) {
      const image=run.images[iid];if(!image?.url)continue;
      const url=new URL(image.url,location.origin);if(url.origin!==location.origin || !url.pathname.startsWith('/api/creative-director/reels/'))continue;
      const a=el('a');a.href=url.href;a.target='_blank';a.rel='noopener';const img=el('img');img.src=url.href;img.loading='lazy';img.alt=`${card.dataset.clipId} at ${(image.output_us/1e6).toFixed(3)} seconds`;a.append(img);images.append(a);
    }
    card.append(images);
    const group=field(card,'Lighting group · use separate groups when illumination differs','group_id',saved?.group_id || `shot_${index+1}`);group.maxLength=60;
    field(card,'Observed lighting intent','lighting',saved?.lighting || 'unknown',[
      ['unknown','Uncertain / preserve'],['daylight','Daylight'],['shade','Shade'],['sunset','Sunset'],['night','Night'],['intentionally_coloured','Intentional coloured / stage light']]);
    check(card,'This is the reviewed hero for its lighting group','hero',saved?.hero ?? true);
    field(card,'What I actually observed, including protected details','observation',saved?.observation || '');
    check(card,'I verified a technical exposure or white-balance error against reference evidence','technical_correction_verified',saved?.technical_correction_verified || false);
    field(card,'Reference evidence for that technical correction · otherwise leave empty','technical_evidence',saved?.technical_evidence || '');
    return card;
  }
  async function recommend() {
    const run=host.getRun();const ids=[...$('styleDirections').selectedOptions].map(o=>o.value);
    if(ids.length>3)throw Error('Choose no more than three preferred directions.');
    if(!$('styleFamily').value)throw Error('Choose the creative family from your intent.');
    const request={expected_revision:host.currentRevision(),actor:host.actor(),intent:$('styleIntent').value.trim(),family:$('styleFamily').value,
      preferred_style_ids:ids,samples_reviewed:$('styleSamplesReviewed').checked,colour_critical:$('styleColourCritical').checked,
      essential_effects:$('styleEssential').value?[$('styleEssential').value]:[],pace:$('stylePace').value,text_preference:$('styleText').value,
      observations:[...$('styleObservations').children].map(card=>({clip_id:card.dataset.clipId,
        image_ids:(run.shots.find(s=>(s.clip_id || s.item_id)===card.dataset.clipId).image_ids || []),
        group_id:value(card,'group_id'),lighting:value(card,'lighting'),hero:card.querySelector('[data-style-field="hero"]').checked,
        observation:value(card,'observation'),technical_correction_verified:card.querySelector('[data-style-field="technical_correction_verified"]').checked,
        technical_evidence:value(card,'technical_evidence')}))};
    const result=await host.request(`/api/creative-director/reels/${run.id}/styles/recommend`,request);
    dirty=false;host.updateRun(result);
  }
  function renderCards(review) {
    $('styleCards').replaceChildren();$('styleOmissions').checked=false;$('styleControlsReviewed').checked=false;
    for(const card of review.recommendations) {
      const section=el('section');section.className='reel-section';section.append(el('h4',card.name),el('p',card.why));
      if(!card.eligible)section.append(el('p','Unavailable essential effects: '+card.blocked_essential_effects.join(', ')));
      const d=card.dimensions;
      for(const [title,key] of [['Colour','visual_characteristics'],['Lighting','white_balance_strategy'],['Motion','motion_language'],['Transitions','transitions'],['Type','typography_characteristics'],['Music','music_pacing']])section.append(el('p',title+': '+d[key]));
      section.append(el('p',card.execution),el('p',card.cost));
      const details=el('details');details.append(el('summary','All style dimensions and limitations'));
      for(const [key,text] of Object.entries(d))details.append(el('p',key.replaceAll('_',' ')+': '+(Array.isArray(text)?text.join(', '):text)));
      details.append(el('p','Omitted / unqualified: '+card.omitted_unqualified_effects.join(', ')));section.append(details);
      const choose=el('button',selected===card.style_id?'Selected direction':'Choose this direction');choose.type='button';choose.disabled=!card.eligible;
      choose.dataset.eligible=String(card.eligible);
      choose.addEventListener('click',()=>{selected=card.style_id;renderCards(review);controls();});section.append(choose);$('styleCards').append(section);
    }
  }
  function render(run) {
    if(!host)return;
    const ready=run?.kind==='finishing' && (run.shots || []).length>0;
    $('stylePanel').hidden=!ready;if(!ready)return;
    if(!catalogue){loadCatalogue();return;}
    if(initialized!==run.id) {
      initialized=run.id;receipt='';selected='';dirty=false;
      $('styleCards').replaceChildren();$('styleOmissions').checked=false;$('styleControlsReviewed').checked=false;
      $('stylePreferenceReason').value='';$('styleRemember').checked=false;
      const req=run.style_review?.request;
      $('styleIntent').value=req?.intent || run.request?.brief || '';
      familyOptions(req?.family || '');directionOptions(req?.preferred_style_ids || []);
      $('stylePace').value=req?.pace || 'preserve';$('styleText').value=req?.text_preference || 'preserve';$('styleColourCritical').checked=!!req?.colour_critical;
      $('styleEssential').value=req?.essential_effects?.[0] || '';$('styleSamplesReviewed').checked=false;
      $('styleObservations').replaceChildren(...run.shots.map((s,i)=>observationRow(s,run,i,req?.observations.find(o=>o.clip_id===(s.clip_id || s.item_id)))));
    }
    const review=run.style_review;
    if(review && receipt!==review.receipt_sha256){
      receipt=review.receipt_sha256;dirty=false;
      selected=run.style_context?.recommendation_receipt===receipt ? run.style_context.style_id : run.style_preference?.receipt===receipt ? run.style_preference.style_id : '';
      renderCards(review);
    }
    $('styleStatus').textContent=dirty?'Source observations or direction changed. Explain directions again before preparing a style.':review?[...review.warnings,review.coverage].join(' '):'Inspect the source samples and record your observations to compare directions.';
    $('styleSavedPreference').textContent=run.style_preference?`${run.style_preference.style_id}: ${run.style_preference.reason}`:'No saved preference for this review.';
    controls();
  }
  function controls() {
    if(!host || !$('stylePanel'))return;
    const run=host.getRun(),active=host.isBusy() || busyPhases.has(run?.phase),eligible=run?.kind==='finishing' && !run.stale && ['evidence_ready','design_ready','draft_ready'].includes(run.phase);
    for(const n of $('styleInputs').querySelectorAll('input,select,textarea'))n.disabled=active || !eligible;
    $('styleRecommend').disabled=active || !eligible || !catalogue;
    $('stylePrepare').disabled=active || !eligible || !selected || dirty || !$('styleControlsReviewed').checked || !$('styleOmissions').checked;
    $('styleSavePreference').disabled=active || !eligible || !selected || dirty || !$('styleRemember').checked;
    $('styleResetPreference').disabled=active || !run?.style_preference;
    for(const b of $('styleCards').querySelectorAll('button'))b.disabled=active || !eligible || b.dataset.eligible==='false';
  }
  async function propose(payload) {
    const run=host.getRun();
    if(!selected)return host.request(`/api/creative-director/reels/${run.id}/finish-propose`,payload);
    if(dirty)throw Error('The source observations changed. Explain directions again.');
    return host.request(`/api/creative-director/reels/${run.id}/styles/propose`,{expected_revision:host.currentRevision(),recommendation_receipt:receipt,
      style_id:selected,controls_reviewed:$('styleControlsReviewed').checked,omitted_effects_acknowledged:$('styleOmissions').checked,proposal:payload});
  }
  window.NeptuneReelStyles={connect,render,controls,propose};
})();
