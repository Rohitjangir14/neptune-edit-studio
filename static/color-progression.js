/* Reviewed output-time controls for the existing native look, never audio-reactive. */
(()=>{'use strict';
function mount(parent,initial,options={}){
  const doc=parent.ownerDocument,root=doc.createElement('section');root.className='neptune-look-editor';parent.append(root);
  let value=initial?structuredClone(initial):null,disabled=false,musicContext;
  const el=(tag,text)=>{const n=doc.createElement(tag);if(text!==undefined)n.textContent=text;return n;};
  function validate(v){
    if(v===null)return null;
    if(v.version!=='reviewed-look-progression-1'||!Number.isFinite(v.strength)||v.strength<0||v.strength>1)throw Error('Progression strength must be 0–1.');
    if(v.intent.length<10||v.assessment.length<20||!v.reviewer.trim())throw Error('Describe the creative intent, reviewer and section assessment.');
    if(v.points.length<2||v.points.length>128||v.points[0].output_us!==0)throw Error('Use 2–128 points, starting at output time zero.');
    v.points.forEach((p,i)=>{if(!Number.isSafeInteger(p.output_us)||p.output_us<0||!Number.isFinite(p.participation)||p.participation<.75||p.participation>1||(i&&p.output_us-v.points[i-1].output_us<1e6))throw Error('Use ordered points at least one second apart and participation 0.75–1.');});return v;
  }
  function notify(){try{validate(value);status.textContent='';options.onChange?.();}catch(e){status.textContent=e.message;options.onChange?.();}}
  let status;
  function field(parent,label,raw,set,type='number',min,max){
    const wrap=el('label',label),input=el(type==='text'?'textarea':'input');input.setAttribute('aria-label',label);
    if(type!=='text'){input.type=type;if(min!==undefined)input.min=min;if(max!==undefined)input.max=max;input.step=label.includes('time')?'.1':'.01';}
    if(type==='checkbox')input.checked=raw;else input.value=raw??'';
    input.oninput=()=>{set(type==='checkbox'?input.checked:type==='text'?input.value:input.value.trim()===''?NaN:Number(input.value));notify();};
    wrap.append(input);parent.append(wrap);return input;
  }
  function setDisabled(flag){disabled=!!flag;root.querySelectorAll('input,button,textarea').forEach(n=>n.disabled=disabled||n.dataset.fixed==='true');}
  function render(){
    root.replaceChildren(el('h4','Music / story look progression'),el('p','Opt-in, smooth participation in one authored palette. Technical balance stays fixed. Animated colour currently uses the isolated CPU path.'));
    status=el('p');status.setAttribute('role','alert');root.append(status);
    if(value===null){
      const create=el('button','Create reviewed story progression');create.type='button';root.append(create);
      create.onclick=()=>{const duration=options.durationUs?.();if(!Number.isSafeInteger(duration)||duration<1e6){status.textContent='A known output interval of at least one second is required.';return;}
        value={version:'reviewed-look-progression-1',enabled:false,strength:1,intent:'Describe the intended shared colour progression.',reviewer:'Neptune user',assessment:'Explain the reviewed musical or narrative sections before enabling.',music:null,points:[{output_us:0,participation:.85},{output_us:duration,participation:1}]};render();notify();};
    }else{
      field(root,'Enable reviewed look progression',value.enabled,v=>value.enabled=v,'checkbox');
      field(root,'Music / story adaptation strength',value.strength,v=>value.strength=v,'number',0,1);
      field(root,'Progression creative intent',value.intent,v=>value.intent=v,'text');
      field(root,'Progression reviewer',value.reviewer,v=>value.reviewer=v,'text');
      field(root,'Progression section assessment',value.assessment,v=>value.assessment=v,'text');
      const remove=el('button','Remove progression');remove.type='button';remove.onclick=()=>{value=null;render();notify();};root.append(remove);
      value.points.forEach((p,i)=>{
        const row=el('div');root.append(row);const time=field(row,`Progression ${i+1} output time (seconds)`,p.output_us/1e6,v=>value.points[i].output_us=Math.round(v*1e6),'number',0);
        if(i===0)time.dataset.fixed='true';field(row,`Progression ${i+1} look participation`,p.participation,v=>value.points[i].participation=v,'number',.75,1);
        if(i&&i<value.points.length-1){const remove=el('button','Remove progression point');remove.type='button';remove.onclick=()=>{value.points.splice(i,1);render();notify();};row.append(remove);}
      });
      const add=el('button','Add progression point');add.type='button';add.dataset.fixed=String(value.points.length>=128);root.append(add);
      add.onclick=()=>{try{validate(value);let j=0;for(let i=1;i<value.points.length-1;i++)if(value.points[i+1].output_us-value.points[i].output_us>value.points[j+1].output_us-value.points[j].output_us)j=i;
        const a=value.points[j],b=value.points[j+1];if(b.output_us-a.output_us<2e6)throw Error('No interval admits another safely spaced point.');value.points.splice(j+1,0,{output_us:Math.round((a.output_us+b.output_us)/2),participation:(a.participation+b.participation)/2});render();notify();
      }catch(e){status.textContent=e.message;}};
      root.append(el('p',value.music?`Bound music: ${value.music.item_id}. Source or audio-graph changes require renewed review.`:'Story-only progression; no musical understanding claimed.'));
      if(options.musicContext){
        const inspect=el('button','Inspect current music sections');inspect.type='button';const evidence=el('p');root.append(inspect,evidence);
        inspect.onclick=async()=>{inspect.disabled=true;try{musicContext=await options.musicContext();evidence.textContent=musicContext.sections.map(s=>`${(s.start_us/1e6).toFixed(2)}–${(s.end_us/1e6).toFixed(2)}s: ${s.character}`).join(' · ')+'. Acoustic suggestions only; not emotion or chorus recognition.';
          bind.dataset.fixed=String(musicContext.silent);bind.disabled=disabled||musicContext.silent;status.textContent=musicContext.silent?'Silent music cannot establish musical colour intent.':'';
        }catch(e){status.textContent=e.message;musicContext=null;bind.disabled=true;}finally{inspect.disabled=disabled;}};
        const bind=el('button','Bind inspected music to these controls');bind.type='button';bind.dataset.fixed='true';bind.disabled=true;root.append(bind);
        bind.onclick=()=>{if(musicContext){value.music=structuredClone(musicContext.music);render();notify();}};
      }
    }
    setDisabled(disabled);
    // Binding is an explicit review action after evidence has been requested.
    const bind=[...root.querySelectorAll('button')].find(b=>b.textContent==='Bind inspected music to these controls');if(bind)bind.disabled=true;
  }
  render();return {getValue:()=>value===null?null:structuredClone(validate(value)),setValue:v=>{value=v?structuredClone(v):null;musicContext=null;render();},setDisabled,element:root};
}
window.NeptuneColorProgression={mount};
})();
