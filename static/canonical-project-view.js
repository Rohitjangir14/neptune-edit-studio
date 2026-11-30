/* Projection of the current project only. Selection never owns editable data. */
(() => {
  'use strict';
  const seconds = us => `${(Number(us || 0) / 1e6).toFixed(6)} s`;
  const label = (item, timeline) => item.text || timeline.media?.[item.media_id]?.original_name ||
    timeline.media?.[item.media_id]?.resolver_uri?.split(/[\\/]/).pop() || item.item_id;
  function objects(state) {
    const timeline = state?.canonical_timeline;
    if (!timeline) return [];
    return [...(timeline.tracks || []).flatMap(track => (track.items || []).map(item => ({
      ref: {kind:'item', id:item.item_id, track_id:track.track_id}, node:item, track,
      type:item.item_type || track.kind, label:label(item,timeline),
      start:item.timeline_start_us, end:item.timeline_end_us, locked:!!(track.locked || item.locked)
    }))), ...(timeline.composition?.layers || []).map(layer => ({
      ref:{kind:'layer',id:layer.layer_id}, node:layer,
      type:layer.layer_type, label:layer.content?.typography_v1?.text || layer.content?.text ||
        layer.content?.shape || layer.layer_id,
      start:layer.timeline_start_us,end:layer.timeline_end_us,locked:!!layer.locked
    }))];
  }
  function find(state, ref) {
    if (!ref) return null;
    return objects(state).find(row => row.ref.kind === ref.kind && row.ref.id === ref.id &&
      (!ref.track_id || row.ref.track_id === ref.track_id)) || null;
  }
  function rows(state) {
    const timeline = state?.canonical_timeline;
    if (!timeline) return [];
    const all = objects(state);
    return [...(timeline.tracks || []).map(track => ({id:track.track_id, title:track.name || track.track_id,
      kind:track.kind, locked:!!track.locked, objects:all.filter(o=>o.ref.kind==='item' && o.ref.track_id===track.track_id)})),
      ...all.filter(o=>o.ref.kind==='layer').map(object=>({id:object.ref.id,title:object.label,
        kind:'composition layer',layer_id:object.ref.id,objects:[object]}))];
  }
  function editors(row) {
    if (row.ref.kind === 'layer') return row.node.content?.typography_v1 ? [{label:'Edit in Typography',path:'/static/typography.html'}] : [];
    if (row.type === 'audio' && row.track?.kind === 'audio') return [{label:'Edit in Soundtrack',path:'/static/audio-intelligence.html'}];
    if (row.type === 'video') return [{label:'Edit color',path:'/static/sequence-color.html'}];
    return [];
  }
  function transcriptionTarget(state) {
    const timeline=state?.canonical_timeline;
    if(!timeline)return {allowed:true,clip_id:null,label:state?.video?.original_name || state?.video?.source_file?.split(/[\\/]/).pop() || 'No source video',note:'Legacy single-source transcription. Words crossing a trim boundary require alignment.'};
    const clips=(timeline.tracks || []).filter(track=>track.kind==='video' && !track.muted)
      .flatMap(track=>(track.items || []).filter(item=>item.enabled!==false));
    if(clips.length!==1)return {allowed:false,reason:'Transcription requires one enabled source clip. Multi-source or reordered edits require source alignment.',label:`${clips.length} enabled source clips`};
    const clip=clips[0],asset=timeline.media?.[clip.media_id] || {},label=asset.original_name || asset.resolver_uri || clip.media_id;
    const primaryVideo=(timeline.tracks || []).find(track=>track.kind==='video');
    if(!(primaryVideo?.items || []).some(item=>item.item_id===clip.item_id))return {allowed:false,reason:'Transcription supports the first video track. Other video tracks require timeline preview and export integration.',label};
    const captions=(timeline.tracks || []).filter(track=>track.kind==='caption');
    if(captions.length!==1 || captions[0].muted)return {allowed:false,reason:'Transcription requires one unmuted caption track. Additional caption tracks need preview and export integration.',label};
    if(captions.some(track=>track.locked || (track.items || []).some(item=>item.locked)))return {allowed:false,reason:'Unlock caption items and tracks before regenerating transcription.',label};
    if(captions.some(track=>(track.items || []).some(item=>{
      const corrections=item.metadata?.caption_corrections_v1;
      return Array.isArray(corrections)?corrections.length>0:!!corrections && Object.keys(corrections).length>0;
    })))return {allowed:false,reason:'Corrected caption words are protected. Keep the existing captions or explicitly remove them before regenerating.',label};
    return {allowed:true,clip_id:clip.item_id,label,
      note:`Source ${seconds(clip.source_in_us)}–${seconds(clip.source_out_us)} · output ${seconds(clip.timeline_start_us)}–${seconds(clip.timeline_end_us)} · speed ${clip.speed_num || 1}/${clip.speed_den || 1}. Words crossing a trim boundary require alignment and will be rejected.`};
  }
  function element(tag, text, className) {
    const node = document.createElement(tag);
    if (text !== undefined) node.textContent = String(text);
    if (className) node.className = className;
    return node;
  }
  function render({state,selection,duration,headers,lanes,select}) {
    headers.replaceChildren();lanes.replaceChildren();
    for (const row of rows(state)) {
      const header = element('div',`${row.locked ? '🔒 ' : ''}${row.title} · ${row.kind}`,'canonical-track-header');
      header.title = row.id;if(row.layer_id)header.dataset.layerId=row.id;else header.dataset.trackId=row.id;headers.append(header);
      const lane = element('div',undefined,'canonical-track-lane');if(row.layer_id)lane.dataset.layerId=row.id;else lane.dataset.trackId=row.id;
      if (!row.objects.length) lane.append(element('span','Empty track','canonical-empty'));
      for (const object of row.objects) {
        const button=element('button',`${object.locked?'🔒 ':''}${object.label}`,'canonical-object-block');
        button.type='button';button.dataset.kind=object.ref.kind;button.dataset.objectId=object.ref.id;
        if(object.ref.track_id)button.dataset.trackId=object.ref.track_id;
        button.style.left=`${100*object.start/duration}%`;
        button.style.width=`${100*(object.end-object.start)/duration}%`;
        button.classList.toggle('canonical-selected',selection?.kind===object.ref.kind && selection?.id===object.ref.id);
        button.classList.toggle('canonical-bypassed',object.node.enabled===false);
        button.setAttribute('aria-pressed',String(selection?.kind===object.ref.kind && selection?.id===object.ref.id));
        button.setAttribute('aria-label',`Select ${object.type}: ${object.label}; ${object.ref.id}`);
        button.title=`${object.type} · ${object.ref.id}\nOutput ${seconds(object.start)}–${seconds(object.end)}`;
        button.addEventListener('click',event=>{
          event.stopPropagation();
          let time=object.start;
          if(object.type==='video'){
            const bounds=button.getBoundingClientRect();
            const fraction=event.detail===0?.5:Math.max(0,Math.min(1,(event.clientX-bounds.left)/Math.max(1,bounds.width)));
            const frame=1e6*state.canonical_timeline.fps_den/state.canonical_timeline.fps_num;
            time=Math.min(object.end-Math.min(frame,(object.end-object.start)/2),object.start+fraction*(object.end-object.start));
          }
          select(object.ref,time);
        });
        lane.append(button);
      }
      lanes.append(lane);
    }
  }
  function inspector({state,selection,root,pending,edit,open}) {
    root.replaceChildren();
    delete root.dataset.captionId;delete root.dataset.captionTrackId;
    const row=find(state,selection);
    if (!row) { root.append(element('p',selection?'The selected object no longer exists in this project.':'Select a real timeline object to inspect or edit it.'));return; }
    root.append(element('h3',String(row.label),'canonical-object-title'));
    const details=element('dl');
    const add=(name,value)=>{details.append(element('dt',name),element('dd',value));};
    add('Object',`${row.type} · ${row.ref.id}`);
    if(row.track)add('Track',`${row.track.kind} · ${row.track.track_id}`);
    add('Revision',state.revision);add('Output interval',`${seconds(row.start)}–${seconds(row.end)}`);
    add('Enabled',row.node.enabled===false?'No':'Yes');add('Locked',row.locked?'Yes':'No');
    if(row.ref.kind==='item' && row.node.media_id) {
      const asset=state.canonical_timeline.media?.[row.node.media_id] || {};
      add('Media',row.node.media_id);
      if(Number.isSafeInteger(row.node.source_in_us) && Number.isSafeInteger(row.node.source_out_us)){
        add('Source interval',`${seconds(row.node.source_in_us)}–${seconds(row.node.source_out_us)}`);
        add('Speed',`${row.node.speed_num ?? 1}/${row.node.speed_den ?? 1}`);
      }
      if(asset.fingerprint)add('Source identity',asset.fingerprint);
    }
    if(row.type==='audio' && row.track?.kind==='audio' && row.node.audio){
      add('Audio role',row.node.audio.role);add('Source envelope',`${row.node.audio.envelope?.length || 0} source-time points`);
      const rights=row.node.properties?.rights || row.node.audio.rights || state.canonical_timeline.media?.[row.node.media_id]?.audio_rights;
      if(rights)add('Rights',typeof rights==='object'?rights.status||JSON.stringify(rights):rights);
      const lab=element('label','Gain (dB)');const input=element('input');input.type='number';input.step='any';input.min='-96';input.max='24';input.value=row.node.audio.gain_db;
      input.disabled=row.locked || pending;input.id='canonicalGain';lab.append(input);root.append(lab);
      const save=element('button','Save gain');save.type='button';save.id='canonicalSaveGain';save.disabled=row.locked || pending;
      save.onclick=()=>{const gain=Number(input.value);if(String(input.value).trim() && Number.isFinite(gain) && gain>=-96 && gain<=24)edit(row.ref,'gain',gain);};root.append(save);
    }
    if(row.type==='caption'){
      root.dataset.captionId=row.ref.id;root.dataset.captionTrackId=row.ref.track_id;
      const words=row.node.words || [],binding=row.node.metadata?.caption_source_v1;
      const supported=state.canonical_timeline.tracks?.find(track=>track.kind==='caption')?.track_id===row.ref.track_id;
      add('Words',`${words.length} · output timeline clock`);
      add('Caption source',binding?'Recorded source binding · checked on Save':'Output-timed legacy caption · source unverified');
      if(binding){
        add('Source clip',binding.clip_id);add('Source media',binding.media_id);
        add('Recorded source SHA-256',binding.source_sha256);
        add('Source phrase interval',`${seconds(binding.source_phrase_start_us)}–${seconds(binding.source_phrase_end_us)}`);
      }
      const editor=element('div',undefined,'canonical-caption-editor');
      const inputs=[];
      words.forEach((word,index)=>{
        const lab=element('label',`Word ${index+1}`,'canonical-caption-word');
        const input=element('input');input.type='text';input.value=word.word || '';input.id=`canonicalCaptionWord${index}`;
        input.setAttribute('aria-label',`Caption word ${index+1}`);input.disabled=row.locked || pending || !supported;input.readOnly=!supported;inputs.push(input);lab.append(input);
        lab.append(element('span',`Output ${word.start_us}–${word.end_us} µs`,'canonical-caption-clock'));
        const source=binding?.source_words?.[index];
        if(source)lab.append(element('span',`Recorded source ${source.start_us}–${source.end_us} µs`,'canonical-caption-clock'));
        editor.append(lab);
      });
      const note=element('p',!supported?'This caption track is retained read-only. Existing caption preview and export use the first caption track; correction here is not supported.':words.length?'Correct one existing token per word. Save derives the phrase; timing and style stay unchanged. Inserting, deleting, splitting or merging words requires alignment. Longer text may exceed the existing caption layout.':'This caption has no timed words. Word correction requires explicit alignment; existing phrase-only controls remain available.');
      editor.append(note);
      if(words.length){
        const feedback=element('p');feedback.id='canonicalCaptionFeedback';feedback.setAttribute('role','status');
        const save=element('button','Save caption');save.type='button';save.id='canonicalSaveCaption';save.disabled=row.locked || pending || !supported;
        save.onclick=()=>{
          const replacements=inputs.map((input,index)=>String(input.value)===words[index].word?String(input.value):String(input.value).trim());
          if(replacements.some((word,index)=>!word.trim() || (word!==words[index].word && word.split(/\s+/u).length!==1))){
            feedback.textContent='Each timed word needs one nonempty token. Timing changes are not supported here.';return;
          }
          feedback.textContent='';
          Promise.resolve(edit(row.ref,'captionWords',replacements)).then(result=>{
            if(result?.success===false && root.dataset.captionId===row.ref.id && root.dataset.captionTrackId===row.ref.track_id){
              replacements.forEach((word,index)=>{
                const current=root.querySelector?.(`#canonicalCaptionWord${index}`);if(current)current.value=word;
              });
              const currentFeedback=root.querySelector?.('#canonicalCaptionFeedback');
              if(currentFeedback)currentFeedback.textContent='The correction was not confirmed. Your entered words are kept.';
            }
          });
        };
        editor.append(save,feedback);
      }
      root.append(editor);
    }
    if(row.ref.kind==='layer') {
      add('Composition order',row.node.z_order);add('Opacity',row.node.opacity ?? 1);
      if(row.node.parent_id)add('Parent layer',row.node.parent_id);
      const animations=Object.entries(row.node.animations || {});
      add('Animation',animations.length?animations.map(([name,value])=>`${name}: ${value.keyframes?.length || 0} output-time keys`).join(', '):'No global keyframes');
      if(row.node.content?.typography_v1){
        const spec=row.node.content.typography_v1;add('Typography motion',spec.motion?.kind||'still');
        add('Typography timing','Paragraph phases and word cues are layer-relative');
        if(spec.word_cues?.length)add('Lyric cues',`${spec.word_cues.length} · verified source alignment retained`);
      } else root.append(element('p','This layer is editable in the canonical core. Full design controls are not connected here; existing geometry and animation are retained.'));
      if(row.node.source_item_id)add('Source item reference',row.node.source_item_id);
      if(row.node.source_media_id)add('Source media reference',row.node.source_media_id);
    }
    if(row.type==='audio' && row.track?.kind==='audio' && !row.node.audio){
      add('Audio role',row.node.properties?.role || 'Unspecified');
      root.append(element('p','Audio is a separate layer. Bypass mutes this layer in preview and export; it does not mute the picture. Gain and automation controls require a typed audio layer.'));
    }
    if((row.type==='audio' && row.track?.kind==='audio') || row.ref.kind==='layer'){
      const toggle=element('button',row.node.enabled===false?'Enable object':'Bypass object');toggle.type='button';toggle.id='canonicalToggleEnabled';toggle.disabled=row.locked || pending;
      toggle.onclick=()=>edit(row.ref,'enabled',row.node.enabled===false);root.append(toggle);
    }
    for(const editor of editors(row)){
      const link=element('a',editor.label);link.href=editor.path;link.className='canonical-editor-link';link.onclick=event=>{event.preventDefault();open(row.ref,editor.path);};root.append(link);
    }
    root.append(details);
  }
  window.NeptuneCanonicalView={objects,find,rows,editors,transcriptionTarget,render,inspector};
})();
