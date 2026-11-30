/* Visual authoring of the existing SDR LookDevelopment contract. No image math. */
((root, factory) => {
  const api=factory();
  if(typeof module==='object' && module.exports)module.exports=api;
  else root.NeptuneLookEditor=api;
})(typeof window==='undefined'?globalThis:window, () => {
  'use strict';
  const copy=value=>structuredClone(value);
  const zone=()=>({a:0,b:0,chroma:0,density:0});
  const neutral=()=>({version:'sdr-look-development-1',amount:1,
    curve:{knots:[[0,0],[.25,.25],[.5,.5],[.75,.75],[1,1]]},
    shadows:zone(),midtones:zone(),highlights:zone(),hue_relations:[],rationale:''});
  const relation=()=>({source_purpose:'manual',target_hue:null,center:140,width:45,shift:0,chroma:0,lightness:0,
    chroma_floor:.02,rationale:'Reviewed hue range; inspect unrelated objects sharing this colour.'});
  const points={
    neutral:{label:'Neutral · technical balance only',look:{}},
    clear_retail:{label:'Clear retail · neutral and readable',look:{curve:{knots:[[0,0],[.25,.245],[.5,.51],[.75,.775],[1,1]]},highlights:{chroma:-.03}}},
    warm_editorial:{label:'Warm editorial · cool shadows, cream highlights',look:{amount:.8,curve:{knots:[[0,0],[.25,.22],[.5,.49],[.75,.77],[1,1]]},shadows:{b:-.007,chroma:-.06,density:.004},midtones:{density:.004},highlights:{b:.008,chroma:-.08}}},
    warm_film:{label:'Warm muted film · authored starting point',look:{amount:.8,curve:{knots:[[0,0],[.25,.225],[.5,.505],[.75,.78],[1,1]]},shadows:{b:-.008,chroma:-.12},midtones:{b:.008,chroma:-.05},highlights:{b:.025,chroma:-.18}}},
    cool_contemporary:{label:'Cool contemporary · authored starting point',look:{amount:.8,curve:{knots:[[0,0],[.25,.20],[.5,.48],[.75,.79],[1,1]]},shadows:{a:-.006,b:-.018,chroma:.05,density:.004},midtones:{b:-.006},highlights:{b:-.003,chroma:-.06}}}
  };
  function normalize(value={}) {
    const result={...neutral(),...copy(value)};
    for(const key of ['shadows','midtones','highlights'])result[key]={...zone(),...result[key]};
    result.hue_relations=(result.hue_relations || []).map(row=>({...relation(),...row}));
    return result;
  }
  function bounded(value,lo,hi,label,open=false) {
    if(!Number.isFinite(value) || value<lo || (open?value>=hi:value>hi))throw Error(`${label} must be ${lo} to ${hi}${open?' (exclusive)':''}.`);
  }
  function validate(value) {
    if(value.version!=='sdr-look-development-1')throw Error('Unsupported look version.');
    bounded(value.amount,0,1,'Look strength');
    const knots=value.curve?.knots;
    if(!Array.isArray(knots)||knots.length<3||knots.length>9)throw Error('Use 3 to 9 tone knots.');
    if(knots.some(point=>!Array.isArray(point)||point.length!==2))throw Error('Each knot needs input and output.');
    if(knots[0][0]!==0||knots[0][1]!==0||knots.at(-1)[0]!==1||knots.at(-1)[1]!==1)throw Error('Black and white endpoints stay fixed.');
    knots.forEach((point,i)=>{
      if(!Array.isArray(point)||point.length!==2)throw Error('Each knot needs input and output.');
      point.forEach(v=>bounded(v,0,1,'Tone coordinate'));
      if(i){const dx=point[0]-knots[i-1][0],dy=point[1]-knots[i-1][1],slope=dy/dx;
        if(dx<.03||dy<.005||slope<.08||slope>5)throw Error('Keep knots ordered, spaced and monotonic (slope .08–5).');}
    });
    for(const name of ['shadows','midtones','highlights'])for(const axis of ['a','b','chroma','density']) {
      const bound=axis==='chroma'?.35:.035;bounded(value[name]?.[axis],-bound,bound,`${name} ${axis}`);
    }
    if(!Array.isArray(value.hue_relations)||value.hue_relations.length>12)throw Error('Use at most 12 hue relationships.');
    for(const row of value.hue_relations){
      if(!['manual','foliage','sky','skin','product'].includes(row.source_purpose))throw Error('Unknown hue purpose.');
      for(const [key,lo,hi] of [['center',0,360],['width',10,100],['shift',-35,35],['chroma',-.5,.5],['lightness',-.045,.045],['chroma_floor',.01,.08]])bounded(row[key],lo,hi,key,key==='center');
      if(row.target_hue!==null)bounded(row.target_hue,0,360,'Fitted target hue',true);
      if(typeof row.rationale!=='string'||row.rationale.length<15||row.rationale.length>1500)throw Error('Each hue relationship needs a reason of 15–1500 characters.');
    }
    if(typeof value.rationale!=='string'||value.rationale.length>3000)throw Error('Look rationale is limited to 3000 characters.');
    return value;
  }
  function startingPoint(id){
    if(!points[id])throw Error('Unknown authored starting point.');
    return validate(normalize({...points[id].look,rationale:'Authored starting direction; inspect the actual footage before acceptance.'}));
  }
  let templateRequest;
  async function loadTemplates(fetcher=globalThis.fetch){
    if(!templateRequest)templateRequest=(async()=>{
      const response=await fetcher('/api/color-vnext/template-library',{cache:'no-store'});
      if(!response.ok)throw Error('Colour template library unavailable.');
      const data=await response.json();
      if(data.version!=='neptune-creative-template-library-1'||!Array.isArray(data.templates)||!/^[a-f0-9]{64}$/.test(data.fingerprint))throw Error('Invalid colour template catalogue.');
      const rows=data.templates.filter(row=>row.kind==='colour');
      for(const row of rows)validate(normalize(row.recipe));
      return {rows,fingerprint:data.fingerprint};
    })().catch(error=>{templateRequest=null;throw error;});
    return copy(await templateRequest);
  }
  function curveSample(knots,x) {
    const n=knots.length,h=[],d=[],m=new Array(n).fill(0),clip=(v,lo,hi)=>Math.min(hi,Math.max(lo,v));
    for(let i=0;i<n-1;i++){h.push(knots[i+1][0]-knots[i][0]);d.push((knots[i+1][1]-knots[i][1])/h[i]);}
    for(let i=1;i<n-1;i++){const w1=2*h[i]+h[i-1],w2=h[i]+2*h[i-1];m[i]=(w1+w2)/(w1/d[i-1]+w2/d[i]);}
    m[0]=clip(((2*h[0]+h[1])*d[0]-h[0]*d[1])/(h[0]+h[1]),0,3*d[0]);
    m[n-1]=clip(((2*h[n-2]+h[n-3])*d[n-2]-h[n-2]*d[n-3])/(h[n-2]+h[n-3]),0,3*d[n-2]);
    let j=0;while(j<n-2 && x>=knots[j+1][0])j++;
    const t=clip((x-knots[j][0])/h[j],0,1),t2=t*t,t3=t2*t;
    return (2*t3-3*t2+1)*knots[j][1]+(t3-2*t2+t)*h[j]*m[j]+(-2*t3+3*t2)*knots[j+1][1]+(t3-t2)*h[j]*m[j+1];
  }
  function mount(parent,initial,options={}) {
    let state=validate(normalize(initial)),disabled=false,drag=null,editVersion=0,destroyed=false;
    const doc=parent.ownerDocument;
    const el=(tag,text)=>{const node=doc.createElement(tag);if(text!==undefined)node.textContent=text;return node;};
    const box=el('section');box.className='neptune-look-editor';parent.append(box);
    const note=el('p','Editable SDR starting directions. Inspect faces and product colours; a name does not establish a film era or reference match.');box.append(note);
    const preset=el('select');preset.setAttribute('aria-label','Authored starting point');
    for(const [key,row] of Object.entries(points)){const item=el('option',row.label);item.value=key;preset.append(item);}
    const choose=el('button','Replace look with starting point');choose.type='button';
    if(options.startingPoints!==false)box.append(preset,choose);
    const libraryNote=el('p');libraryNote.setAttribute('role','status');
    const libraryLink=el('a','Browse colour templates and references');libraryLink.href='/static/creative-library.html?kind=colour';
    if(options.startingPoints!==false)box.append(libraryLink,libraryNote);
    let templates=new Map(),libraryFingerprint='';
    const status=el('p');status.setAttribute('role','alert');box.append(status);
    const fields=el('div'),knotsBox=el('div'),zonesBox=el('div'),huesBox=el('div');
    const svg=doc.createElementNS('http://www.w3.org/2000/svg','svg');svg.setAttribute('viewBox','0 0 320 240');
    svg.setAttribute('role','img');svg.setAttribute('aria-label','Authored smooth Oklab tone curve');svg.style.cssText='display:block;width:100%;max-width:480px;touch-action:none;background:#111923;border:1px solid #56667a';
    box.append(fields,svg,el('p','Tone curve: Oklab input lightness → output lightness. Strength blends the full look; the graph shows the authored curve.'),knotsBox,zonesBox,huesBox);
    function notify(redraw=false){
      editVersion++;
      let valid=true;try{validate(state);status.textContent='';}catch(error){status.textContent=error.message;valid=false;}
      if(valid)draw();
      if(redraw)render();
      options.onChange?.({valid,value:valid?copy(state):null});
    }
    function field(parent,label,value,set,min,max,step,extra={}){
      const wrap=el('label',label+' '),input=el(extra.text?'textarea':'input');
      if(!extra.text){input.type='number';input.min=min;input.max=max;input.step=step;input.style.width='8ch';}
      input.value=value??'';if(extra.fixed)input.dataset.fixed='true';
      input.setAttribute('aria-label',label);input.oninput=()=>{set(extra.text?input.value:input.value===''?(extra.optional?null:NaN):Number(input.value));notify();};
      wrap.append(input);parent.append(wrap);return input;
    }
    function draw(){
      svg.replaceChildren();
      const shape=(tag,attrs)=>{const n=doc.createElementNS(svg.namespaceURI,tag);Object.entries(attrs).forEach(([k,v])=>n.setAttribute(k,String(v)));svg.append(n);return n;};
      for(const f of [0,.25,.5,.75,1]){
        shape('line',{x1:20+280*f,y1:20,x2:20+280*f,y2:220,stroke:'#304154'});
        shape('line',{x1:20,y1:220-200*f,x2:300,y2:220-200*f,stroke:'#304154'});
      }
      shape('line',{x1:20,y1:220,x2:300,y2:20,stroke:'#66778a','stroke-dasharray':'4 4'});
      const coordinates=Array.from({length:257},(_,i)=>{const x=i/256;return `${20+280*x},${220-200*curveSample(state.curve.knots,x)}`;});
      shape('polyline',{points:coordinates.join(' '),fill:'none',stroke:'#a9cfff','stroke-width':2});
      state.curve.knots.forEach(([x,y],i)=>shape('circle',{cx:20+280*x,cy:220-200*y,r:5,fill:i===0||i===state.curve.knots.length-1?'#66778a':'#f2c886'}));
    }
    function setDisabled(value){disabled=!!value;box.querySelectorAll('input,select,button,textarea').forEach(n=>n.disabled=disabled||n.dataset.fixed==='true');svg.style.opacity=disabled?'.55':'1';}
    function render(){
      fields.replaceChildren();knotsBox.replaceChildren();zonesBox.replaceChildren();huesBox.replaceChildren();
      field(fields,'Look strength',state.amount,v=>state.amount=v,0,1,.01);
      field(fields,'Look rationale',state.rationale,v=>state.rationale=v,0,0,0,{text:true});
      state.curve.knots.forEach((point,i)=>{
        const row=el('div');row.className='look-knot';knotsBox.append(row);const fixed=i===0||i===state.curve.knots.length-1;
        field(row,`Knot ${i+1} input`,point[0],v=>state.curve.knots[i][0]=v,0,1,.005,{fixed});
        field(row,`Knot ${i+1} output`,point[1],v=>state.curve.knots[i][1]=v,0,1,.005,{fixed});
        if(!fixed&&state.curve.knots.length>3){const remove=el('button','Remove knot');remove.type='button';remove.onclick=()=>{state.curve.knots.splice(i,1);notify(true);};row.append(remove);}
      });
      const add=el('button','Add tone knot');add.type='button';add.dataset.fixed=String(state.curve.knots.length>=9);
      add.onclick=()=>{try{validate(state);}catch(e){status.textContent=e.message;return;}
        let j=0;for(let i=1;i<state.curve.knots.length-1;i++)if(state.curve.knots[i+1][0]-state.curve.knots[i][0]>state.curve.knots[j+1][0]-state.curve.knots[j][0])j=i;
        const x=(state.curve.knots[j][0]+state.curve.knots[j+1][0])/2,y=curveSample(state.curve.knots,x),trial=copy(state);trial.curve.knots.splice(j+1,0,[x,y]);
        try{validate(trial);}catch(error){status.textContent='This curve cannot admit another knot at the widest interval: '+error.message;return;}
        state=trial;notify(true);};knotsBox.append(add);
      for(const name of ['shadows','midtones','highlights']){
        const group=el('fieldset');group.append(el('legend',name));zonesBox.append(group);
        for(const [axis,label,bound,step] of [['a','Green ↔ magenta',.035,.001],['b','Blue ↔ yellow',.035,.001],['chroma','Colour richness',.35,.01],['density','Tonal density',.035,.001]])field(group,`${name} · ${label}`,state[name][axis],v=>state[name][axis]=v,-bound,bound,step);
      }
      state.hue_relations.forEach((hue,i)=>{
        const group=el('fieldset');group.append(el('legend',`Hue relationship ${i+1} · pixel hue qualifier`));huesBox.append(group);
        for(const [key,label,lo,hi,step] of [['center','Source hue · Oklab degrees',0,359.99,.1],['width','Range width',10,100,1],['shift','Hue rotation',-35,35,.5],['chroma','Range richness',-.5,.5,.01],['lightness','Range lightness',-.045,.045,.001],['chroma_floor','Minimum chroma',.01,.08,.001]])field(group,`${i+1} · ${label}`,hue[key],v=>state.hue_relations[i][key]=v,lo,hi,step);
        field(group,`${i+1} · Fitting target hue (optional metadata)`,hue.target_hue,v=>state.hue_relations[i].target_hue=v,0,359.99,.1,{optional:true});
        const purpose=el('select');purpose.setAttribute('aria-label',`${i+1} · Hue purpose`);
        for(const name of ['manual','foliage','sky','skin','product']){const option=el('option',name);option.value=name;purpose.append(option);}purpose.value=hue.source_purpose;
        purpose.onchange=()=>{state.hue_relations[i].source_purpose=purpose.value;notify();};group.append(purpose);
        field(group,`${i+1} · Hue rationale`,hue.rationale,v=>state.hue_relations[i].rationale=v,0,0,0,{text:true});
        const remove=el('button','Remove hue relationship');remove.type='button';remove.onclick=()=>{state.hue_relations.splice(i,1);notify(true);};group.append(remove);
      });
      const addHue=el('button','Add hue relationship');addHue.type='button';addHue.dataset.fixed=String(state.hue_relations.length>=12);
      addHue.onclick=()=>{state.hue_relations.push(relation());notify(true);};huesBox.append(addHue);
      try{validate(state);draw();}catch(error){status.textContent=error.message;svg.replaceChildren();}setDisabled(disabled);
    }
    function useTemplate(row){
      state=validate(normalize({...row.recipe,rationale:row.recipe.rationale+` [Neptune template ${row.id}; library ${libraryFingerprint}]`}));render();notify();
      libraryNote.textContent=`${row.name}: ${row.use_when}. Check: ${row.avoid_when}`;
      options.onTemplate?.(copy({...row,libraryFingerprint}));
    }
    choose.onclick=()=>{if(disabled)return;const row=templates.get(preset.value);if(row)useTemplate(row);else{state=startingPoint(preset.value);render();notify();}};
    svg.onpointerdown=event=>{
      if(disabled)return;try{validate(state);}catch{return;}
      const rect=svg.getBoundingClientRect(),x=(event.clientX-rect.left)/rect.width*320,y=(event.clientY-rect.top)/rect.height*240;
      let best=14;drag=null;state.curve.knots.forEach(([px,py],i)=>{const distance=Math.hypot(x-20-280*px,y-220+200*py);if(i>0&&i<state.curve.knots.length-1&&distance<best){best=distance;drag=i;}});
      if(drag!==null)svg.setPointerCapture(event.pointerId);
    };
    svg.onpointermove=event=>{
      if(disabled||drag===null)return;const rect=svg.getBoundingClientRect(),x=((event.clientX-rect.left)/rect.width*320-20)/280,y=(220-(event.clientY-rect.top)/rect.height*240)/200;
      const trial=copy(state);trial.curve.knots[drag]=[Math.round(x*1000)/1000,Math.round(y*1000)/1000];
      try{validate(trial);}catch{return;}
      state=trial;notify();
    };
    svg.onpointerup=svg.onpointercancel=()=>{if(drag!==null){drag=null;render();}};
    render();
    if(options.startingPoints!==false && /^https?:$/.test(doc.defaultView?.location?.protocol||'')){
      loadTemplates().then(({rows,fingerprint})=>{
        if(destroyed)return;
        libraryFingerprint=fingerprint;
        for(const row of rows){const id='library:'+row.id,option=el('option',`${row.family} · ${row.name}`);option.value=id;templates.set(id,row);preset.append(option);}
        libraryNote.textContent=`${rows.length} researched, editable colour templates. Each needs review on your footage.`;
        const query=new URLSearchParams(doc.defaultView.location.search).get('look_template');
        if(options.libraryQuery && query){
          const row=templates.get('library:'+query);
          if(!row)libraryNote.textContent='Requested colour template is unavailable; current draft retained.';
          else if(editVersion===0){preset.value='library:'+query;useTemplate(row);}
          else libraryNote.textContent='Your edited draft is retained. Select the requested template explicitly to replace it.';
        }
      }).catch(error=>{if(!destroyed)libraryNote.textContent=error.message+' Existing starting points remain available.';});
    }
    return {getValue:()=>copy(validate(state)),setValue:value=>{editVersion++;state=validate(normalize(value));status.textContent='';render();},
      setDisabled,element:box,destroy:()=>{destroyed=true;box.remove();}};
  }
  return {neutral,normalize,validate,startingPoint,loadTemplates,startingPoints:()=>Object.entries(points).map(([id,row])=>({id,label:row.label})),curveSample,mount};
});
