/* Applied VNext grades use the same SET_SEQUENCE_COLOR action and history. */
window.NeptuneColorVNextControls = {
  fields(grade) {
    const fields = [ ['strength', 0, 1, .05] ];
    for (const row of [['exposure_ev',-1,1,.05],['red_gain',.8,1.25,.005],['blue_gain',.8,1.25,.005],['black_point',0,.18,.005],['white_point',.82,1,.005]]) fields.push(['vnext.technical.'+row[0],...row.slice(1)]);
    for (const row of [['contrast',0,.65,.025],['density',-.1,.1,.005],['chroma',-.25,1.2,.025],['warmth',-.035,.035,.001],['tint',-.025,.025,.001],['shadow_cool',0,.025,.001],['highlight_softness',0,1,.05]]) fields.push(['vnext.creative.'+row[0],...row.slice(1)]);
    // Older saved VNext grades predate the optional spatial stage.
    grade.vnext.finishing ??= {bloom:0,radius:.012,threshold:.78,reason:''};
    for (const row of [['bloom',0,.25,.01],['radius',.003,.025,.001],['threshold',.65,.98,.01]]) fields.push(['vnext.finishing.'+row[0],...row.slice(1)]);
    grade.vnext.locals.forEach((local,index) => {
      for (const row of [['preserve_chroma',0,1,.05],['exposure_ev',-.5,.5,.025],['chroma',-.3,.3,.025],['warmth',-.02,.02,.001]]) fields.push([`vnext.locals.${index}.${row[0]}`,...row.slice(1)]);
    });
    const look=grade.vnext.development;
    if(look){
      fields.push(['vnext.development.amount',0,1,.05]);
      look.curve.knots.forEach((point,i)=>{if(i>0&&i<look.curve.knots.length-1){fields.push(['vnext.development.curve.knots.'+i+'.0',0,1,.01]);fields.push(['vnext.development.curve.knots.'+i+'.1',0,1,.01]);}});
      for(const zone of ['shadows','midtones','highlights'])for(const [key,min,max,step] of [['a',-.035,.035,.001],['b',-.035,.035,.001],['chroma',-.35,.35,.01],['density',-.035,.035,.001]])fields.push(['vnext.development.'+zone+'.'+key,min,max,step]);
      look.hue_relations.forEach((relation,i)=>{for(const [key,min,max,step] of [['center',0,359.99,1],['width',10,100,1],['shift',-35,35,1],['chroma',-.5,.5,.01],['lightness',-.045,.045,.001]])fields.push(['vnext.development.hue_relations.'+i+'.'+key,min,max,step]);});
    }
    return fields;
  },
  read(grade,path) { return path.split('.').reduce((value,key)=>value?.[key],grade); },
  updated(grade,values) {
    const result=structuredClone(grade);
    const permitted=new Set(this.fields(grade).map(row=>row[0]));
    for (const [path,input] of Object.entries(values)) {
      if (!permitted.has(path)) throw Error('Unknown color control');
      const parts=path.split('.');const key=parts.pop();
      const target=parts.reduce((value,key)=>value[key],result);
      const value=String(input.value).trim()===''?NaN:Number(input.value);
      if (!Number.isFinite(value)) throw Error('Color controls must be finite numbers');
      target[key]=value;
    }
    return result;
  }
};
