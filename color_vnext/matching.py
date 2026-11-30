"""Scene/setup/correspondence matching, never whole-frame histogram forcing."""
import numpy as np
import cv2
from core_contracts import ColorSourceProfile,ColorTransfer
from editing_knowledge_base.color_grading.color_engine import eotf_to_linear
from sequence_color.processing import normalize
from sequence_color.contracts import Grade
from .contracts import Observation
from .analysis import sample_frames,patch_pixels
from .analysis import video_binding
from .director import candidate,INTENTIONAL

def match(state,candidates,root,resolve):
    groups={};reports=[];updated=[]
    for c in candidates:
        if c['binding']!=video_binding(state):raise ValueError('Cannot match stale color candidates')
        o=Observation.model_validate(c['observation'])
        if not o.scene_id or not o.setup_id or o.lighting in INTENTIONAL or o.confidence<.85:
            reports.append({'candidate':c['key'],'decision':'PRESERVE','reason':'No verified shared neutral-light setup.'});continue
        for p in o.patches:
            if p.purpose=='neutral' and p.reference_id and p.confidence>=.85:
                groups.setdefault((o.scene_id,o.setup_id,o.lighting,p.reference_id),[]).append((c,p))
    touched=set()
    for group,members in groups.items():
        rows=[]
        for c,patch in members:
            if c['key'] in {r[0]['key'] for r in rows}:continue
            # Match the already corrected baseline. Measuring raw source here
            # would apply the same WB/exposure repair twice.
            frame=cv2.imread(c['files'][patch.sample_index]['technical'])
            if frame is None:raise ValueError('Missing technical matching reference')
            rgb=frame[...,::-1].astype(np.float32)/255
            pix=patch_pixels(rgb,patch).reshape(-1,3)
            valid=pix[(pix.min(-1)>.08)&(pix.max(-1)<.9)]
            if len(valid)<16:continue
            value=np.median(eotf_to_linear(valid,ColorTransfer.BT709),axis=0)
            rows.append((c,value))
        if len(rows)<2:continue
        median=float(np.median([r[1][1] for r in rows]))
        def anchor_quality(row):
            v=np.maximum(row[1],.001)
            return (abs(float(np.log(v[0]/v[1])))+abs(float(np.log(v[2]/v[1])))+.1*abs(float(np.log(v[1]/max(median,.001)))),row[0]['key'])
        anchor=min(rows,key=anchor_quality)
        for c,value in rows:
            if c['key'] in touched:continue
            touched.add(c['key'])
            ratio=anchor[1]/np.maximum(value,.001);exposure=float(np.clip(np.log2(ratio[1]),-.35,.35))
            red=float(np.clip(ratio[0]/ratio[1],.9,1.1));blue=float(np.clip(ratio[2]/ratio[1],.9,1.1))
            if abs(exposure)<.04 and abs(red-1)<.01 and abs(blue-1)<.01:
                reports.append({'candidate':c['key'],'decision':'PRESERVE','reason':'Corresponding neutral reference already consistent.'});continue
            g=Grade.model_validate(c['grade']);t=g.vnext.technical
            t.exposure_ev=float(np.clip(t.exposure_ev+exposure,-1,1));t.red_gain=float(np.clip(t.red_gain*red,.8,1.25));t.blue_gain=float(np.clip(t.blue_gain*blue,.8,1.25))
            g.vnext.provenance['matching']={'scene_setup_reference':list(group),'anchor':anchor[0]['key'],'exposure_ev':exposure,'relative_red':red,'relative_blue':blue,'reason':'Same observed achromatic object under a verified shared lighting setup; bounded correction, no histogram match.'}
            changed=candidate(state,c['evidence'],c['observation'],c['direction'],root,resolve,grade_override=g,parent=c['key'])
            updated.append(changed);reports.append({'candidate':c['key'],'replacement':changed['key'],'decision':'REVIEW_REQUIRED'})
    return {'candidates':updated,'reports':reports}
