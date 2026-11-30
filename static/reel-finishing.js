/* Finishing controls for the existing Director Reel review/state/poller. */
(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  let host, initializedRun = '', designKey = '', titleSerial = 0, cueSerial = 0;
  const cueAssets = new Map();
  let savedSharedLook = null, sharedLookEditor, progressionEditor;
  const running = new Set(['analyzing', 'designing', 'drafting', 'exporting']);
  const copy = value => value == null ? value : JSON.parse(JSON.stringify(value));
  const input = (root, name) => root.querySelector(`[data-control="${name}"]`);
  const number = (root, name) => {
    const raw=input(root,name).value;
    const value = raw.trim()===''?NaN:Number(raw);
    if (!Number.isFinite(value)) throw Error(`Enter a finite ${name} value.`);
    return value;
  };
  const text = (root, name) => input(root, name).value.trim();
  const us = value => Math.round(value * 1e6);
  function control(label, name, value = '', options = {}) {
    const labelNode = document.createElement('label'); labelNode.append(document.createTextNode(label));
    const node = document.createElement(options.area ? 'textarea' : options.choices ? 'select' : 'input');
    node.dataset.control = name;
    if (options.choices) options.choices.forEach(([v, name]) => { const option = document.createElement('option'); option.value = v; option.textContent = name; node.append(option); });
    else if (!options.area) node.type = options.type || (typeof value === 'number' ? 'number' : 'text');
    for (const key of ['min', 'max', 'step', 'placeholder', 'accept']) if (options[key] !== undefined) node[key] = options[key];
    if (options.type === 'checkbox') { labelNode.className = 'reel-check'; node.checked = !!value; labelNode.prepend(node); }
    else { node.value = value; labelNode.append(node); }
    return labelNode;
  }
  function row(parent, fields) { const node = document.createElement('div'); node.className = 'reel-row'; fields.forEach(field => node.append(field)); parent.append(node); return node; }
  function paragraph(parent, value, cls = 'reel-note') { const p = document.createElement('p'); p.className = cls; p.textContent = value; parent.append(p); }
  function button(parent, label, fn) { const node = document.createElement('button'); node.type = 'button'; node.textContent = label; node.addEventListener('click', fn); parent.append(node); return node; }
  function safeUrl(value) {
    if (typeof value !== 'string' || !value.startsWith('/') || value.startsWith('//')) return null;
    const url = new URL(value, location.origin);
    return url.origin === location.origin && ['/api/', '/uploads/', '/output_videos/'].some(prefix => url.pathname.startsWith(prefix)) ? url.href : null;
  }
  function shots(run) { return run?.shots || []; }
  function clipId(shot) { return shot.clip_id || shot.item_id; }
  function start(shot) { return shot.start_us ?? shot.timeline_start_us ?? 0; }
  function end(shot) { return shot.end_us ?? shot.timeline_end_us ?? 0; }
  function imageIds(run, ids) {
    return Object.entries(run.images || {}).filter(([, image]) => ids.includes(image.clip_id || image.item_id)).map(([id]) => id);
  }
  function section(title, id) { const node = document.createElement('section'); node.className = 'reel-section'; node.id = id; const h = document.createElement('h3'); h.textContent = title; node.append(h); return node; }

  function connect(owner) {
    host = owner;
    const mount = $('reelFinishingMount');
    mount.innerHTML = `<section class="reel-section" id="finishLaunch">
      <h3>Finish the current editable Reel</h3>
      <p class="reel-note">Keep the current sources, timing and soundtrack. Review one coordinated color, title and sound direction before applying it.</p>
      <label>Finishing brief<textarea id="finishBrief" placeholder="Describe the visual identity, what to preserve, title purpose and sound accents."></textarea></label>
      <div class="reel-row"><button id="reelFinishCurrent" class="reel-primary">Finish current Reel · inspect evidence</button><button id="finishCreateInstead">Create a new Reel instead</button></div>
      <div class="reel-row"><label>Resume saved review<input id="finishResumeId" placeholder="Saved review ID" maxlength="32"></label><button id="finishResume">Resume review</button></div>
    </section>
    <div id="finishEditing" hidden>
      <div id="finishStylesMount"></div>
      <section class="reel-section"><h3>Coherent color direction</h3>
        <p class="reel-note">An authored starting point, adapted per shot. Preserved shots keep their current grade. The result still requires visual review.</p>
        <label class="reel-check"><input id="finishIdentityEnabled" type="checkbox" checked><span>Use one explicit colour identity for the whole sequence</span></label>
        <div id="finishIdentityFields">
          <label>Look name<input id="finishIdentityName" maxlength="100" placeholder="For example: clear retail with restrained blue accents"></label>
          <label>Palette<textarea id="finishIdentityPalette" placeholder="Describe the shared colours, neutrals and colours that must stay recognisable."></textarea></label>
          <label>Contrast and brightness<textarea id="finishIdentityContrast" placeholder="Describe shadow detail, midtones and highlight character."></textarea></label>
          <label>Faces and products<textarea id="finishIdentitySubjects" placeholder="Describe what to preserve and where creative colour can participate."></textarea></label>
          <label>Representative source image<select id="finishIdentityHero"></select></label>
          <img id="finishIdentityHeroImage" alt="Selected source image for the colour brief" style="max-width:240px;max-height:240px" hidden>
          <label class="reel-check"><input id="finishIdentityReviewed" type="checkbox"><span>I reviewed this source image and the shared direction. The rendered result still needs review.</span></label>
        </div>
        <label>Common look<select id="finishSharedMode"><option value="none">No common look</option>${window.NeptuneLookEditor.startingPoints().map(row=>`<option value="${row.id}">${row.label}</option>`).join('')}<option value="saved" hidden>Custom / saved editable look</option></select></label>
        <div id="finishSharedEditor" hidden></div>
        <div id="finishProgression"></div><div id="finishShots"></div>
      </section>
      <section class="reel-section"><h3>Purposeful editable typography</h3><p class="reel-note">Author two different concepts for each title window. Actual rendered samples and a no-text alternative are compared before rendering the draft.</p><div id="finishTitles"></div><button id="finishAddTitle">Add a title window</button></section>
      <section class="reel-section"><h3>Editable transition sound</h3><p class="reel-note">Import cleared audio and choose the exact source range and picture cut. The existing soundtrack is retained. Each cue needs a specific reason.</p><div id="finishCues"></div><button id="finishAddCue">Add a sound cue</button></section>
      <section class="reel-section"><h3>Review the coordinated direction</h3><label>Sequence rationale<textarea id="finishRationale" placeholder="Explain how palette, hierarchy, title timing and sound belong to one creative idea."></textarea></label><label>Uncertainties<textarea id="finishUncertainties" placeholder="State what source, motion or audio evidence does not establish."></textarea></label><label>Focused revision reason<textarea id="finishRevisionReason" placeholder="When revising, cite the actual rendered weakness and the change that addresses it."></textarea></label><button id="finishPropose" class="reel-primary">Prepare the finishing design</button></section>
    </div>
    <section id="finishDesignReview" class="reel-section" hidden><h3>Inspect the rendered colour and title alternatives</h3><div id="finishColorDiagnostics" class="reel-evidence"></div><label class="reel-check"><input id="finishColorSamplesReviewed" type="checkbox"><span>I compared every displayed colour/framing sample with the current picture across the sequence.</span></label><p class="reel-note">Compare entry, hold and exit pixels for every title concept and the no-text alternative. Rank the available concepts and record specific visible criticism.</p><div id="finishTypeDiagnostics"></div><div id="finishTypeCriticism"></div><div id="finishTypePreferences"></div><label>Design assessment<textarea id="finishDesignAssessment" placeholder="Explain the visible strengths, rejected alternatives, colour/subject relationship and uncertainties."></textarea></label><label class="reel-check"><input id="finishTypeSamplesReviewed" type="checkbox"><span>I inspected every displayed diagnostic sample, including no text.</span></label><label class="reel-check"><input id="finishSemanticReviewed" type="checkbox"><span>I reviewed the source content throughout these title windows.</span></label><button id="finishSelect" class="reel-primary">Use reviewed design and render draft</button></section>`;
    $('reelFinishCurrent').addEventListener('click', host.action(async () => {
      const brief = $('finishBrief').value.trim(); if (brief.length < 10) throw Error('Describe the finishing direction in at least ten characters.');
      initializedRun = designKey = '';
      host.updateRun(await host.request('/api/creative-director/reels/finish', {expected_revision:await host.projectRevision(), brief}));
    }));
    $('finishCreateInstead').addEventListener('click', () => { host.clearRun(); render(null); });
    $('finishResume').addEventListener('click', host.action(async () => {
      const id = $('finishResumeId').value.trim();
      if (!/^[a-f0-9]{32}$/.test(id)) throw Error('Enter the saved 32-character review ID.');
      await host.projectRevision(); initializedRun = designKey = '';
      host.updateRun(await host.request(`/api/creative-director/reels/${id}`));
    }));
    $('finishAddTitle').addEventListener('click', () => addTitle());
    $('finishAddCue').addEventListener('click', () => addCue());
    $('finishPropose').addEventListener('click', host.action(propose));
    $('finishSelect').addEventListener('click', host.action(selectDesign));
    progressionEditor=window.NeptuneColorProgression.mount($('finishProgression'),null,{durationUs:()=>Math.max(0,...shots(host.getRun()).map(end)),musicContext:async()=>host.request('/api/color-vnext/music-context',{expected_revision:await host.projectRevision()}),onChange:()=>{$('finishIdentityReviewed').checked=false;}});
    sharedLookEditor=window.NeptuneLookEditor.mount($('finishSharedEditor'),window.NeptuneLookEditor.neutral(),{startingPoints:false,onChange:change=>{
      if(change.valid)savedSharedLook=change.value;
      $('finishSharedMode').querySelector('[value="saved"]').hidden=false;$('finishSharedMode').value='saved';
      $('finishIdentityReviewed').checked=false;controls();
    }});
    $('finishSharedMode').addEventListener('change',()=>{
      const mode=$('finishSharedMode').value;
      if(mode!=='none')sharedLookEditor.setValue(mode==='saved'?savedSharedLook:window.NeptuneLookEditor.startingPoint(mode));
      $('finishIdentityReviewed').checked=false;controls();
    });
    $('finishIdentityEnabled').addEventListener('change', controls);
    $('finishIdentityHero').addEventListener('change', () => {
      $('finishIdentityReviewed').checked=false; renderHero(host.getRun());
    });
    for (const id of ['finishIdentityName','finishIdentityPalette','finishIdentityContrast','finishIdentitySubjects','finishRationale']) {
      $(id).addEventListener('input', () => { $('finishIdentityReviewed').checked=false; controls(); });
    }
    window.NeptuneReelStyles?.connect(host,proposalPayload);
    render(null);
  }

  function renderShot(shot, run) {
    const card = document.createElement('fieldset'); card.className = 'reel-section'; card.dataset.clipId = clipId(shot);
    const legend = document.createElement('legend'); legend.textContent = `${shot.original_name || shot.name || clipId(shot)} · ${(start(shot)/1e6).toFixed(2)}–${(end(shot)/1e6).toFixed(2)}s`; card.append(legend);
    const current = shot.current_grade || shot.grade || shot.properties?.sequence_color || null;
    const decision = run.proposal?.shots?.find(value => value.clip_id === clipId(shot));
    card._protected = !!shot.locked || !!current?.manual || !!current?.vnext?.locals?.length;
    card._color = copy(decision?.color || current?.vnext || null);
    const t = card._color?.technical || {}, c = card._color?.creative || {}, development = card._color?.development;
    row(card, [control('Preserve current color', 'preserve', decision ? decision.color == null : true, {type:'checkbox'})]);
    row(card, [control('I verified this unspecified input is SDR · never a substitute for HDR normalization', 'assumed_sdr', !!card._color?.assumed_sdr || t.interpretation === 'reviewed_sdr_assumption', {type:'checkbox'})]);
    row(card, [control('Use only the shared creative look · keep this shot’s technical balance', 'inherit_shared', decision?.inherit_shared ?? !decision, {type:'checkbox'})]);
    row(card, [control('Exposure EV', 'exposure', t.exposure_ev || 0, {min:-1,max:1,step:.05}), control('Common look participation', 'shared_amount', decision?.shared_amount ?? 1, {min:0,max:1,step:.05}), control('Contrast', 'contrast', c.contrast || 0, {min:0,max:.65,step:.01}), control('Chroma', 'chroma', c.chroma || 0, {min:-.25,max:1.2,step:.01})]);
    row(card, [control('Red white-balance gain', 'red_gain', t.red_gain ?? 1, {min:.8,max:1.25,step:.005}),control('Blue white-balance gain', 'blue_gain', t.blue_gain ?? 1, {min:.8,max:1.25,step:.005}),control('Input black point', 'black_point', t.black_point ?? 0, {min:0,max:.18,step:.005}),control('Input white point', 'white_point', t.white_point ?? 1, {min:.82,max:1,step:.005})]);
    row(card, [control('Tonal density', 'density', c.density || 0, {min:-.1,max:.1,step:.005}), control('Warmth', 'warmth', c.warmth || 0, {min:-.035,max:.035,step:.001}), control('Highlight softness', 'softness', c.highlight_softness || 0, {min:0,max:1,step:.05})]);
    const details=document.createElement('details'),summary=document.createElement('summary'),lookMount=document.createElement('div');summary.textContent='Shot tone / palette exception';details.append(summary);
    details.append(control('Use this shot’s own tone / palette adaptation','use_development',!!development,{type:'checkbox'}),lookMount);card.append(details);
    card._lookEditor=window.NeptuneLookEditor.mount(lookMount,development || window.NeptuneLookEditor.neutral(),{onChange:()=>{$('finishIdentityReviewed').checked=false;}});
    row(card, [control('Change source framing', 'reframe', !!decision?.transform, {type:'checkbox'})]);
    const transform=decision?.transform || shot.transform || {}, crop=transform.crop || {};
    row(card, [control('Uniform image scale', 'scale', transform.scale ?? 1, {min:.1,max:8,step:.05}),control('Horizontal pan', 'pan_x', transform.x ?? 0, {min:-1,max:1,step:.01}),control('Vertical pan', 'pan_y', transform.y ?? 0, {min:-1,max:1,step:.01})]);
    row(card, [control('Crop left margin', 'crop_left', crop.left || 0, {min:0,max:.95,step:.01}),control('Crop right margin', 'crop_right', crop.right || 0, {min:0,max:.95,step:.01}),control('Crop top margin', 'crop_top', crop.top || 0, {min:0,max:.95,step:.01}),control('Crop bottom margin', 'crop_bottom', crop.bottom || 0, {min:0,max:.95,step:.01})]);
    card.append(control('Observed shot decision', 'reason', decision?.reason || current?.vnext?.provenance?.reason || '', {area:true,placeholder:'Describe the visible issue, intended improvement and what remains protected.'}));
    card.append(control('Explicit colour exception', 'color_exception', decision?.color_exception || '', {area:true,placeholder:'Required when preserving a shot, reducing shared participation, overriding the shared curve or adding shot-specific creative colour. Explain why it still belongs.'}));
    if (card._protected) paragraph(card,'Locked, manually authored or selective-mask appearance is protected. Preserve it and explain its place in the shared identity.');
    paragraph(card, `${(shot.image_ids || imageIds(run,[clipId(shot)])).length} source-bound image citations. Color qualifiers select pixel hues; they are not tracked face or foliage masks.`);
    input(card,'preserve').addEventListener('change', () => controls());
    input(card,'reframe').addEventListener('change', () => controls());
    input(card,'inherit_shared').addEventListener('change',()=>controls());
    input(card,'use_development').addEventListener('change',()=>controls());
    return card;
  }

  function commonLook() {
    if ($('finishSharedMode').value === 'none') return null;
    return sharedLookEditor.getValue();
  }
  function shotProposal(card, shot, run) {
    const reason = text(card,'reason'); if (reason.length < 20) throw Error('Give every shot a specific decision of at least twenty characters, including preserved shots.');
    let color = null;
    if (!input(card,'preserve').checked) {
      const base = copy(card._color) || {}; delete base.version; delete base.provenance; delete base.locals;
      color = {...base, assumed_sdr:input(card,'assumed_sdr').checked, technical:{...(base.technical || {}),exposure_ev:number(card,'exposure'),red_gain:number(card,'red_gain'),blue_gain:number(card,'blue_gain'),black_point:number(card,'black_point'),white_point:number(card,'white_point')},
        creative:{...(base.creative || {}),contrast:number(card,'contrast'),chroma:number(card,'chroma'),density:number(card,'density'),warmth:number(card,'warmth'),highlight_softness:number(card,'softness')}};
      if(input(card,'inherit_shared').checked){
        if(!commonLook())throw Error('Choose a shared look or disable shared-look inheritance for this shot.');
        color.creative={};color.development=null;color.finishing={};
      }else color.development=input(card,'use_development').checked?card._lookEditor.getValue():null;
    }
    const transform=input(card,'reframe').checked ? {scale:number(card,'scale'),x:number(card,'pan_x'),y:number(card,'pan_y'),crop:{left:number(card,'crop_left'),right:number(card,'crop_right'),top:number(card,'crop_top'),bottom:number(card,'crop_bottom')},interpolation:'hold'} : null;
    return {clip_id:clipId(shot), image_ids:shot.image_ids || imageIds(run,[clipId(shot)]), reason, color, shared_amount:number(card,'shared_amount'), transform, color_exception:text(card,'color_exception'),inherit_shared:input(card,'inherit_shared').checked};
  }

  function renderHero(run) {
    const image=run?.images?.[$('finishIdentityHero').value], node=$('finishIdentityHeroImage'), url=safeUrl(image?.url);
    node.hidden=!url;
    if (url) node.src=url; else node.removeAttribute('src');
  }
  function colorIdentity() {
    if (!$('finishIdentityEnabled').checked) return null;
    if (!commonLook()) throw Error('Choose a shared look for this sequence identity.');
    if (!$('finishIdentityReviewed').checked) throw Error('Review the representative source image and shared colour direction first.');
    return {version:'sequence-color-identity-1',name:$('finishIdentityName').value.trim(),
      palette:$('finishIdentityPalette').value.trim(),contrast:$('finishIdentityContrast').value.trim(),
      subject_policy:$('finishIdentitySubjects').value.trim(),hero_image_id:$('finishIdentityHero').value,reviewed:true};
  }

  function addTitle() {
    const run = host.getRun(); if (!run || run.kind !== 'finishing') return;
    if ($('finishTitles').children.length >= 4) throw Error('Use at most four purposeful title windows in this review.');
    const serial = ++titleSerial, first = shots(run)[0], card = document.createElement('fieldset'); card.className = 'reel-section'; card.dataset.titleSerial = serial;
    const legend = document.createElement('legend'); legend.textContent = `Title window ${serial}`; card.append(legend);
    row(card, [control('Title starts at seconds', 'start', start(first)/1e6+.6, {min:0,step:.1}),control('Title ends at seconds', 'end', Math.min(end(first)/1e6-.2,start(first)/1e6+4), {min:.1,step:.1})]);
    for (const [suffix, label] of [['a','First concept'],['b','Different concept']]) {
      const idea = document.createElement('fieldset'); idea.dataset.concept = suffix; const l = document.createElement('legend'); l.textContent = label; idea.append(l);
      idea.append(control('Authored nonfactual text', 'text', '', {area:true,placeholder:suffix==='a'?'Enter purposeful title copy. A newline creates a subordinate line.':'Enter a genuinely different idea to compare, not only a font swap.'}));
      row(idea,[control('Title font','font',suffix==='a'?'playfair':'inter',{choices:[['playfair','Playfair serif'],['inter','Inter sans']]}),control('Title size · canvas fraction','size',suffix==='a'?.07:.055,{min:.025,max:.13,step:.005}),control('Title alignment','align',suffix==='a'?'left':'center',{choices:[['left','Left'],['center','Center'],['right','Right']]})]);
      row(idea,[control('Left safe position','x',.08,{min:0,max:.9,step:.01}),control('Top safe position','y',suffix==='a'?.1:.62,{min:0,max:.9,step:.01}),control('Text box width','width',suffix==='a'?.42:.6,{min:.1,max:.9,step:.01}),control('Text box height','height',.27,{min:.1,max:.8,step:.01})]);
      row(idea,[control('Text color','color','#f7eddb',{type:'color'}),control('Paragraph arrival motion','animate',true,{type:'checkbox'})]);
      idea.append(control('Editorial purpose and copy grounding','editorial','',{area:true,placeholder:'Why these words belong to the actual footage; why title rather than no text.'}));
      idea.append(control('Visual hierarchy and placement','visual','',{area:true,placeholder:'Describe font hierarchy, source relationship, contrast and protected subjects.'}));
      idea.append(control('Timing and motion reasoning','timing','',{area:true,placeholder:'Why this interval, reading hold, motion amount and exit fit the image and music.'}));
      idea.append(control('Alternative tradeoff','tradeoff','',{area:true,placeholder:'What this concept adds and what it sacrifices compared with the other concept.'}));
      card.append(idea);
    }
    button(card,'Remove this title window',()=>card.remove()); $('finishTitles').append(card); controls();
  }
  function typographyProposal(card, run) {
    const startUs = us(number(card,'start')), endUs = us(number(card,'end'));
    const sourceIds = shots(run).filter(s=>start(s)<endUs && end(s)>startUs).map(clipId);
    if (!sourceIds.length || endUs <= startUs) throw Error('The title window must overlap the current source edit.');
    const alternatives = [...card.querySelectorAll('[data-concept]')].map(idea => {
      const editorial=text(idea,'editorial'), visual=text(idea,'visual'), timing=text(idea,'timing'), tradeoff=text(idea,'tradeoff'), words=text(idea,'text');
      if ([editorial,visual,timing,tradeoff].some(v=>v.length<20) || !words) throw Error('Both title concepts need authored text and specific purpose, visual, timing and tradeoff reasons.');
      const hex=text(idea,'color'), rgb=[1,3,5].map(i=>parseInt(hex.slice(i,i+2),16)), paragraphs=words.split('\n');
      const design={text:words,purpose:'context',language:'en',font:text(idea,'font'),size:number(idea,'size'),weight:550,tracking:0,
        align:text(idea,'align'),box:{x:number(idea,'x'),y:number(idea,'y'),width:number(idea,'width'),height:number(idea,'height')},color:rgb,
        motion:{kind:'still',reason:timing},paragraph_styles:paragraphs.map((_,index)=>({paragraph:index,font:index?'inter':text(idea,'font'),size:index?Math.max(.025,number(idea,'size')*.48):number(idea,'size'),weight:index?500:550,tracking:index?.025:0})),
        choreography:input(idea,'animate').checked ? paragraphs.map((_,index)=>({paragraph:index,phase:{begin:index*.04,arrive:.17+index*.04,depart:.88,finish:1,easing:'EASE_IN_OUT'},from_y_em:.22,from_scale:1,exit_y_em:-.1,reveal:'none'})) : [],graphics:[]};
      return {alternative_id:`title_${card.dataset.titleSerial}_${idea.dataset.concept}`,start_us:startUs,end_us:endUs,source_item_ids:sourceIds,design,
        copy_kind:'editorial_nonfactual',reasoning:editorial,grounding:editorial,benefit:.75,
        decision_basis:{why_text:editorial,why_words:editorial,why_hierarchy:visual,why_placement:visual,why_style:visual,
          why_motion:timing,why_now:timing,why_duration:timing,why_not_alternative:tradeoff,why_not_no_text:editorial,
          why_amount:timing,why_footage_audio:timing,why_exit:timing}};
    });
    alternatives.push({alternative_id:`title_${card.dataset.titleSerial}_omit`,start_us:startUs,end_us:endUs,
      source_item_ids:sourceIds,design:null,copy_kind:'omit',benefit:0,
      reasoning:'Preserve the source image without an added reading task; compare its subject priority and atmosphere with both authored title concepts.',
      grounding:'No factual, branded or lyrical text is justified by omission.'});
    return alternatives;
  }

  function addCue() {
    const run=host.getRun(); if (!run || run.kind !== 'finishing') return;
    if ($('finishCues').children.length >= 8) throw Error('Use at most eight justified sound cues.');
    const card=document.createElement('fieldset'); card.className='reel-section'; const serial=++cueSerial; card.dataset.cueSerial=serial;
    const legend=document.createElement('legend'); legend.textContent=`Sound cue ${serial}`; card.append(legend);
    card.append(control('Import cleared sound audio','file','',{type:'file',accept:'audio/*'}));
    paragraph(card,'No audio imported.'); const assetNote=card.lastChild; const preview=document.createElement('audio'); preview.controls=true; preview.hidden=true; card.append(preview);
    const ordered=shots(run).slice().sort((a,b)=>start(a)-start(b)); const boundaries=ordered.slice(1).map((after,index)=>[String(index),`${(start(after)/1e6).toFixed(2)}s · ${ordered[index].original_name || clipId(ordered[index])} → ${after.original_name || clipId(after)}`]);
    row(card,[control('Picture cut','boundary',boundaries[0]?.[0] || '',{choices:boundaries}),control('Audio role','role','sfx',{choices:[['sfx','Sound accent'],['ambience','Environmental bridge']]})]);
    const cut=ordered[1] ? start(ordered[1])/1e6 : 0;
    row(card,[control('Output start seconds','start',Math.max(0,cut-.25),{min:0,step:.05}),control('Cue duration seconds','duration',.8,{min:.02,max:60,step:.05}),control('Audio source in seconds','source_in',0,{min:0,step:.05})]);
    row(card,[control('Cue gain dB','gain',-18,{min:-60,max:12,step:.5}),control('Fade in seconds','fade_in',.1,{min:0,step:.01}),control('Fade out seconds','fade_out',.25,{min:0,step:.01}),control('Stereo pan','pan',0,{min:-1,max:1,step:.05})]);
    row(card,[control('High-pass Hz','highpass',0,{min:0,max:1000,step:10}),control('Low-pass Hz','lowpass',0,{min:0,max:20000,step:100}),control('Audio permission','rights','licensed',{choices:[['licensed','Licensed'],['owned','Owned'],['user_supplied','Authorized user-supplied']]})]);
    card.append(control('License / provenance','license','',{area:true,placeholder:'Name the asset, author, permission or license and attribution requirements.'}));
    card.append(control('Specific cue purpose','reason','',{area:true,placeholder:'Explain the visible cut or reveal, sonic character, musical relationship and intended restraint.'}));
    input(card,'file').addEventListener('change',host.action(async()=>{
      const file=input(card,'file').files[0]; if (!file) return;
      const form=new FormData(); form.append('file',file); form.append('kind','music'); form.append('expected_revision',await host.projectRevision());
      const result=await host.request('/api/creative-director/reels/import',form,true), asset=result.asset || result.media;
      if (!asset?.fingerprint || !result.source_uri) throw Error('The sound import did not return verified asset identity.');
      cueAssets.set(serial,{...asset,uri:result.source_uri}); assetNote.textContent=`${asset.original_name || file.name} · ${(asset.duration_us/1e6).toFixed(3)}s · verified bytes`;
      const url=safeUrl('/'+result.source_uri); if (url) {preview.src=url;preview.hidden=false;}
      input(card,'file').value='';
    }));
    button(card,'Remove this sound cue',()=>{cueAssets.delete(serial);card.remove();}); $('finishCues').append(card); controls();
  }
  function cueProposal(card,run) {
    const asset=cueAssets.get(Number(card.dataset.cueSerial)); if (!asset) throw Error('Import an actual cleared sound for each cue.');
    const ordered=shots(run).slice().sort((a,b)=>start(a)-start(b)), index=number(card,'boundary'), before=ordered[index], after=ordered[index+1];
    if (!before || !after) throw Error('Select an actual adjacent picture cut.');
    const output=us(number(card,'start')), duration=us(number(card,'duration')), sourceIn=us(number(card,'source_in'));
    return {uri:asset.uri,source_sha256:asset.fingerprint,start_us:output,end_us:output+duration,source_in_us:sourceIn,source_out_us:sourceIn+duration,
      role:text(card,'role'),gain_db:number(card,'gain'),fade_in_us:us(number(card,'fade_in')),fade_out_us:us(number(card,'fade_out')),pan:number(card,'pan'),
      highpass_hz:number(card,'highpass'),lowpass_hz:number(card,'lowpass'),rights:{status:text(card,'rights'),source:text(card,'license')},reason:text(card,'reason'),
      image_ids:imageIds(run,[clipId(before),clipId(after)]),boundary:{before_clip_id:clipId(before),after_clip_id:clipId(after),cut_us:start(after)}};
  }
  function proposalPayload() {
    const run=host.getRun(); if (run?.kind !== 'finishing') throw Error('Prepare current Reel evidence first.');
    const cards=[...$('finishShots').children], current=shots(run);
    const payload={expected_revision:host.currentRevision(),actor:host.actor(),rationale:$('finishRationale').value.trim(),shared_look:commonLook(),color_identity:colorIdentity(),progression:progressionEditor.getValue(),
      shots:cards.map(card=>shotProposal(card,current.find(shot=>clipId(shot)===card.dataset.clipId),run)),
      typography:[...$('finishTitles').children].flatMap(card=>typographyProposal(card,run)),cues:[...$('finishCues').children].map(card=>cueProposal(card,run)),
      uncertainties:$('finishUncertainties').value.split('\n').map(s=>s.trim()).filter(Boolean),revision_reason:$('finishRevisionReason').value.trim()};
    return payload;
  }
  async function propose() {
    const payload=proposalPayload(),run=host.getRun();
    host.updateRun(await (window.NeptuneReelStyles ? window.NeptuneReelStyles.propose(payload) : host.request(`/api/creative-director/reels/${run.id}/finish-propose`,payload)));
  }

  function renderDesign(run) {
    const type=run.design?.typography; $('finishDesignReview').hidden=run.phase !== 'design_ready';
    if (run.phase !== 'design_ready') return;
    const key=run.id+':'+(type?.exploration?.exploration_id || 'no_type')+':'+(run.color_identity?.identity_sha256 || '')+':'+Object.values(run.design?.images || {}).map(row=>row.sha256).join(':'); if (key===designKey) return; designKey=key;
    $('finishColorDiagnostics').replaceChildren();$('finishColorSamplesReviewed').checked=false;
    $('finishColorSamplesReviewed').parentElement.hidden=!run.color_identity;
    for(const image of Object.values(run.design?.images || {})) {
      const before=Object.values(run.images || {}).find(row=>row.clip_id===image.clip_id && row.output_us===image.output_us);
      const pair=document.createElement('div');pair.className='reel-row';
      for(const [label,row] of [['Current picture',before],['Proposed colour / framing',image]]) {
        const url=safeUrl(row?.url);if(!url)continue;
        const figure=document.createElement('figure'),link=document.createElement('a'),img=document.createElement('img'),caption=document.createElement('figcaption');
        img.src=url;img.alt=`${label} · ${image.clip_id} · ${(image.output_us/1e6).toFixed(2)}s`;img.loading='lazy';
        link.href=url;link.target='_blank';link.rel='noopener';link.append(img);caption.textContent=img.alt;
        figure.append(link,caption);pair.append(figure);
      }
      $('finishColorDiagnostics').append(pair);
    }
    $('finishTypeDiagnostics').replaceChildren();$('finishTypeCriticism').replaceChildren();$('finishTypePreferences').replaceChildren();
    $('finishTypeSamplesReviewed').checked=false;$('finishSemanticReviewed').checked=false;
    const diagnostics=document.createElement('div'); diagnostics.className='reel-evidence';$('finishTypeDiagnostics').append(diagnostics);
    for (const image of type?.images || []) {
      const url=safeUrl(image.url); if (!url) continue;
      const figure=document.createElement('figure'),a=document.createElement('a'),img=document.createElement('img'),cap=document.createElement('figcaption');
      a.href=url;a.target='_blank';a.rel='noopener';img.src=url;img.alt=`${image.alternative_id || 'source'} · ${image.phase || image.kind}`;cap.textContent=img.alt;
      a.append(img);figure.append(a,cap);diagnostics.append(figure);
    }
    const alternatives=type?.alternatives || [];
    for (const alternative of alternatives.filter(a=>a.design)) {
      const label=control(`Visible critique: ${alternative.design.text}`,'criticism','',{area:true,placeholder:'Specific visual strengths and weaknesses after inspecting entry, hold and exit pixels.'});
      label.dataset.alternativeId=alternative.alternative_id;$('finishTypeCriticism').append(label);
    }
    const windows=new Map();for (const alt of alternatives) {const key=`${alt.start_us}:${alt.end_us}`;if(!windows.has(key))windows.set(key,[]);windows.get(key).push(alt);}
    for (const group of windows.values()) {
      const card=document.createElement('fieldset');card.className='reel-section';card._alternatives=group;const legend=document.createElement('legend');legend.textContent=`Design order · ${(group[0].start_us/1e6).toFixed(2)}–${(group[0].end_us/1e6).toFixed(2)}s`;card.append(legend);
      const choices=group.map(alt=>[alt.alternative_id,alt.design?.text || 'No text']);
      row(card,choices.map(([value],index)=>control(`Preference ${index+1}`,`preference_${index}`,value,{choices})));
      card.append(control('Why this order, including no text','assessment','',{area:true,placeholder:'Explain the design preference and its tradeoffs against the simpler/no-text alternatives.'}));$('finishTypePreferences').append(card);
    }
    paragraph($('finishTypeDiagnostics'),type?'Displayed pixels are genuine typography diagnostics; final sequence motion and audio still require review.':'No title design was requested. The draft can preserve the no-text decision.');
    $('finishTypeSamplesReviewed').parentElement.hidden=!type;$('finishSemanticReviewed').parentElement.hidden=!type;
  }
  async function selectDesign() {
    const run=host.getRun(), type=run.design?.typography;
    const assessment=$('finishDesignAssessment').value.trim();if(assessment.length<30)throw Error('Record a specific design assessment of at least thirty characters.');
    if(run.color_identity && !$('finishColorSamplesReviewed').checked)throw Error('Review every displayed colour/framing sample before motion rendering.');
    const color_review=run.color_identity ? {identity_sha256:run.color_identity.identity_sha256,rendered_hashes:Object.fromEntries(Object.entries(run.design.images).map(([id,row])=>[id,row.sha256])),assessment} : null;
    if (!type) {
      host.updateRun(await host.request(`/api/creative-director/reels/${run.id}/finish-render`,{expected_revision:host.currentRevision(),actor:host.actor(),assessment,typography_review:null,color_review})); return;
    }
    if (!$('finishTypeSamplesReviewed').checked || !$('finishSemanticReviewed').checked) throw Error('Explicitly review the displayed diagnostic samples and source title intervals before selecting.');
    const criticism={};for(const label of $('finishTypeCriticism').children){const value=text(label,'criticism');if(value.length<30)throw Error('Each text concept needs specific visible criticism of at least thirty characters.');criticism[label.dataset.alternativeId]=value;}
    const preferences=[...$('finishTypePreferences').children].map(card=>{
      const group=card._alternatives, preference=group.map((_,index)=>text(card,`preference_${index}`)), observation=text(card,'assessment');
      if(new Set(preference).size!==group.length || observation.length<30)throw Error('Rank every alternative once and explain the order, including no text.');
      return {start_us:group[0].start_us,end_us:group[0].end_us,preference,assessment:observation};
    });
    const diagnosticIds=(type.images || []).filter(image=>image.kind==='typography_diagnostic').map(image=>image.id);
    host.updateRun(await host.request(`/api/creative-director/reels/${run.id}/finish-select`,{expected_revision:host.currentRevision(),actor:host.actor(),assessment,
      inspected_samples:diagnosticIds,concept_criticism:criticism,preferences,semantic_interval_reviewed:true,regions:[],color_review}));
  }

  function render(run) {
    if (!host) return;
    const finishing=run?.kind==='finishing';$('finishEditing').hidden=!finishing;$('finishCreateInstead').hidden=!finishing;
    $('reelCreationGrid').hidden=finishing;$('reelOperatorProposal').hidden=finishing;$('reelMeasuredRow').hidden=finishing;$('reelMeasuredNote').hidden=finishing;
    $('reelTitle').textContent=finishing?'Finish the current Reel':'Create an editable Reel';
    if (finishing && run.id!==initializedRun && shots(run).length) {
      initializedRun=run.id;designKey='';titleSerial=cueSerial=0;cueAssets.clear();
      $('finishShots').replaceChildren(...shots(run).map(shot=>renderShot(shot,run)));$('finishTitles').replaceChildren();$('finishCues').replaceChildren();
      $('finishBrief').value=run.request?.brief || $('finishBrief').value;
      const p=run.proposal || {}, identity=p.color_identity;
      $('finishRationale').value=p.rationale || '';
      $('finishUncertainties').value=(p.uncertainties || []).join('\n');
      $('finishRevisionReason').value=p.revision_reason || '';
      savedSharedLook=copy(p.shared_look || null);
      progressionEditor.setValue(p.progression || null);
      $('finishSharedMode').value=savedSharedLook?'saved':'none';
      $('finishSharedMode').querySelector('[value="saved"]').hidden=!savedSharedLook;
      sharedLookEditor.setValue(savedSharedLook || window.NeptuneLookEditor.neutral());
      $('finishIdentityEnabled').checked=run.proposal ? !!identity : true;
      $('finishIdentityName').value=identity?.name || '';
      $('finishIdentityPalette').value=identity?.palette || '';
      $('finishIdentityContrast').value=identity?.contrast || '';
      $('finishIdentitySubjects').value=identity?.subject_policy || '';
      $('finishIdentityReviewed').checked=!!identity?.reviewed;
      $('finishIdentityHero').replaceChildren(...Object.entries(run.images || {}).filter(([,image])=>image.clip_id).map(([id,image])=>{
        const option=document.createElement('option');option.value=id;option.textContent=`${image.clip_id} · ${((image.output_us || 0)/1e6).toFixed(2)}s`;return option;
      }));
      if(identity?.hero_image_id) $('finishIdentityHero').value=identity.hero_image_id;
      renderHero(run);
    }
    window.NeptuneReelStyles?.render(run);renderDesign(run || {});controls();
  }
  function controls() {
    if (!host) return;
    const run=host.getRun(), active=host.isBusy() || running.has(run?.phase), finishing=run?.kind==='finishing';
    $('reelFinishCurrent').disabled=active;$('finishCreateInstead').disabled=active;$('finishResume').disabled=active;
    $('finishAddTitle').disabled=active || !finishing || run.stale || $('finishTitles').children.length>=4;
    $('finishAddCue').disabled=active || !finishing || run.stale || $('finishCues').children.length>=8;
    $('finishPropose').disabled=active || !finishing || run.stale || !['evidence_ready','design_ready','draft_ready'].includes(run.phase);
    $('finishSelect').disabled=active || !finishing || run.stale || run.phase!=='design_ready';
    $('finishColorSamplesReviewed').disabled=active || !finishing || !!run?.stale || run?.phase!=='design_ready';
    $('finishIdentityFields').hidden=!$('finishIdentityEnabled').checked;
    for (const id of ['finishIdentityEnabled','finishIdentityName','finishIdentityPalette','finishIdentityContrast','finishIdentitySubjects','finishIdentityHero','finishIdentityReviewed','finishSharedMode']) {
      $(id).disabled=active || !finishing || !!run?.stale;
    }
    $('finishSharedEditor').hidden=$('finishSharedMode').value==='none';
    sharedLookEditor?.setDisabled(active || !finishing || !!run?.stale || $('finishSharedMode').value==='none');
    progressionEditor?.setDisabled(active || !finishing || !!run?.stale);
    for(const card of $('finishShots').children) {
      const preserve=input(card,'preserve').checked;
      const framing=new Set(['scale','pan_x','pan_y','crop_left','crop_right','crop_top','crop_bottom']), reframe=input(card,'reframe').checked;
      const inherit=input(card,'inherit_shared').checked;
      for(const node of card.querySelectorAll('input,select,textarea')){
        const name=node.dataset.control;
        node.disabled=active || !!run?.stale || (card._protected && !['reason','color_exception'].includes(name)) || (inherit && ['contrast','chroma','density','warmth','softness','use_development'].includes(name)) || (framing.has(name) ? !reframe : preserve && !['preserve','reframe','reason','color_exception'].includes(name));
      }
      card._lookEditor?.setDisabled(active || !!run?.stale || card._protected || preserve || inherit || !input(card,'use_development').checked);
    }
    for(const container of [$('finishTitles'),$('finishCues')])for(const node of container.querySelectorAll('input,select,textarea,button'))node.disabled=active;
    window.NeptuneReelStyles?.controls();
  }
  window.NeptuneReelFinishing={connect,render,controls};
})();
