"""Evidence-led decisions and rendered candidates above the canonical EditEngine.

Semantic judgement is supplied by an attached visual agent/user. In its absence
the planner preserves. This module neither invents detections nor calls the web.
"""
from pathlib import Path
import json,time,copy
import cv2,numpy as np
from core_contracts import ColorSourceProfile,ColorTransfer
from editing_core.provenance import object_sha256,content_sha256,save_manifest
from editing_core.media import resolve_canonical_media
from editing_core.adapters import legacy_state_to_timeline
from editing_core.actions import EditAction,EditPlan
from editing_core.engine import EditEngine
from editing_knowledge_base.color_grading.color_engine import eotf_to_linear
from sequence_color.contracts import Grade
from sequence_color.processing import normalize
from .contracts import Observation,Direction,Technical,Creative,Stack,Local,Critique,Finishing
from .source import validate_profile
from .analysis import sample_frames,patch_pixels,video_binding
from .processing import process
from .masks import MaskResolver
from .critic import audit,validate_review

POLICY='perceptual-semantic-director-1'
INTENTIONAL={'golden_hour','warm_indoor','mixed','colored_stage','neon','night'}

def implementation_key():
    folder=Path(__file__).parent
    paths=list(folder.glob('*.py'))
    paths.append(folder.parent/'sequence_color/processing.py')
    return object_sha256({str(p.relative_to(folder.parent)):content_sha256(p) for p in paths})

def observe(evidence,observation):
    o=Observation.model_validate(observation)
    if o.evidence_key!=evidence['key']:raise ValueError('Semantic observations belong to another source/interval')
    if sorted(set(o.seen_samples))!=list(range(len(evidence['samples']))):raise ValueError('Inspect all supplied source samples')
    if any(p.sample_index>=len(evidence['samples']) for p in o.patches):raise ValueError('Semantic patch sample missing')
    return o

def decide(evidence,observation,direction):
    o=observe(evidence,observation);d=Direction.model_validate(direction)
    if o.confidence<.7 or o.lighting=='unknown' or o.intent=='uncertain':
        return None,{'decision':'PRESERVE','reasons':['Insufficient scene/lighting evidence; no autonomous creative grade.']}
    profile=ColorSourceProfile.model_validate(evidence['profile'])
    interpretation='reviewed_sdr_assumption' if o.assumed_sdr else 'metadata_sdr'
    try:source_status=validate_profile(profile,interpretation)
    except ValueError as exc:return None,{'decision':'ABSTAIN','reasons':[str(exc)]}
    if evidence.get('normalization_problem'):return None,{'decision':'ABSTAIN','reasons':[evidence['normalization_problem']]}
    frames=sample_frames(evidence);metrics=[s['metrics'] for s in evidence['samples']]
    m={k:float(np.median([v[k] for v in metrics])) for k in ('p05','p50','p90','p99','saturation','clipped','black_fraction')}
    temporal=float(np.ptp([v['p50'] for v in metrics]))
    reasons=[];t=Technical(interpretation=interpretation)
    # Verified achromatic objects + explicit unwanted-cast judgement, never gray-world.
    neutrals=[p for p in o.patches if p.purpose=='neutral' and p.confidence>=.85]
    if o.baseline_issue=='cast' and o.lighting not in INTENTIONAL and neutrals and o.confidence>=.85:
        samples=[]
        for patch in neutrals:
            rgb=normalize(frames[patch.sample_index][...,::-1].astype(np.float32)/255,profile)
            pixels=patch_pixels(rgb,patch).reshape(-1,3)
            valid=pixels[(pixels.min(-1)>.08)&(pixels.max(-1)<.9)]
            if len(valid)>=16:samples.append(np.median(eotf_to_linear(valid,ColorTransfer.BT709),axis=0))
        if samples:
            v=np.median(samples,axis=0);r=float(np.clip(v[1]/max(v[0],.001),.8,1.25));b=float(np.clip(v[1]/max(v[2],.001),.8,1.25))
            t.red_gain=r;t.blue_gain=b
            reasons.append('Bounded source-light balance from reviewed achromatic patches; scene lighting was judged neutral.')
    if t.red_gain==1 and t.blue_gain==1:reasons.append('Preserve source white balance: no supported unwanted neutral-reference cast.')
    if o.baseline_issue=='compressed_sdr' and o.intent=='natural' and o.lighting not in INTENTIONAL and m['p05']>.12 and m['p99']<.9 and temporal<.1:
        t.black_point=float(min(.18,m['p05']*.6));t.white_point=float(max(.84,min(.98,m['p99']+.09)))
        reasons.append('Reviewed washed-out SDR with stable raised blacks and unused highlights: bounded shared range recovery; no log claim or frame-wise normalization.')
    # Technical exposure requires an explicit issue; never brighten every dark scene.
    if o.baseline_issue in ('underexposure','overexposure') and o.intent=='natural' and o.lighting not in INTENTIONAL and temporal<.12:
        sign=1 if o.baseline_issue=='underexposure' else -1
        t.exposure_ev=sign*float(np.clip(abs(np.log2(max(.04,m['p50'])/.42))*.35,0,.4))
        reasons.append('Bounded exposure correction supported by reviewed source defect; not a skin-tone target.')
    t.reason=' '.join(reasons)
    flatness=float(np.clip((.72-(m['p90']-m['p05']))/.55,0,1))
    healthy=float(np.clip((m['p90']-m['p05'])/.7,0,1))
    amplitude=.35+.65*flatness
    if o.intent in ('high_key','low_key','silhouette','stylized') or o.lighting in ('colored_stage','neon'):amplitude*=.45
    c=Creative(contrast=d.contrast*(.15+.45*flatness),density=d.density*.035*amplitude,
               chroma=d.richness*(.08+.8*flatness)*float(np.clip(1-m['saturation'],.1,1)),
               warmth=d.warmth*.024*amplitude,tint=d.tint*.014*amplitude,
               shadow_cool=d.separation*.012*amplitude,
               highlight_softness=min(.65,.15+2*m['clipped']) if m['p99']>.9 else 0,
               reason=d.rationale)
    if o.lighting in INTENTIONAL:
        # Preserve intentional colour relationships; exposure and neutralising WB stay off.
        c.warmth=0;c.tint=0;c.shadow_cool=0
        if o.lighting in ('colored_stage','neon','mixed'):c.chroma=min(0,c.chroma)
        reasons.append('Intentional or mixed illumination retained; no daylight neutralization or added global tint.')
    if o.intent=='silhouette':c.density=max(0,c.density)
    development=None
    if d.mode=='creative_cinematic':
        from .look_planning import plan_development
        if o.protected_regions and not o.masks:
            return None,{'decision':'ABSTAIN','reasons':['Creative grade with explicit protected regions requires source-bound masks; revise protection evidence rather than inventing a region.']}
        development=plan_development(evidence,o,d,m,t)
        c=Creative(reason=d.rationale)
        reasons.append('Explicit creative mode: shot-level look development follows user intent, independent of technical flatness.')
    locals=[]
    if o.protected_regions and o.masks and (abs(c.warmth)+abs(c.tint)+c.shadow_cool)>.005:
        for binding in o.masks:
            locals.append(Local(region=' / '.join(o.protected_regions),mask=binding,preserve_chroma=1,
                                reason='Preserve baseline colour within the reviewed target while retaining creative lightness; target semantics are supplied evidence, not a skin detector.'))
    elif o.protected_regions and (abs(c.warmth)+abs(c.tint))>0:
        # A global warm look must not impersonate selective person protection.
        c.warmth=0;c.tint=0;c.shadow_cool=0
        reasons.append('Protected subject has no reliable temporal mask; omit selective tint rather than inventing a skin matte.')
    # Presence is requested taste, never inferred from complexion or apparent gender.
    # Require reviewed person identity AND visible face/skin patches; a product matte
    # must not silently acquire portrait treatment. Whole-person evidence stays coarse.
    portrait=bool(o.subject_id and o.masks and any(p.purpose in ('face','skin') and p.confidence>=.85 for p in o.patches))
    if portrait and (d.subject_presence or d.subject_participation):
        if not locals:
            locals=[Local(region='reviewed portrait subject',mask=b,reason='Explicit portrait direction with source-bound subject evidence; whole-person adjustment, not facial retouching.') for b in o.masks]
        for op in locals:
            op.preserve_chroma=1-.65*d.subject_participation
            op.chroma=.06*d.subject_participation
            if o.intent=='natural' and o.lighting not in INTENTIONAL:
                op.exposure_ev=.25*d.subject_presence
        reasons.append('Requested bounded person presence and creative participation; no universal skin lightness/hue target, face blur or geometry edit.')
    elif d.subject_presence or d.subject_participation:
        reasons.append('Portrait-specific direction omitted: reliable person binding and reviewed face/skin evidence are required.')
    if development is not None and o.protected_regions and o.masks and not locals:
        locals=[Local(region=' / '.join(o.protected_regions),mask=b,preserve_chroma=1,reason='Explicit protected target retains source chroma under look development.') for b in o.masks]
    if development is not None and portrait:
        # Retain the shared palette on people; optional protection is partial, not exclusion.
        if not locals:locals=[Local(region='reviewed portrait subject',mask=b,reason='Source-bound person participates in the requested creative world.') for b in o.masks]
        participation=d.subject_participation if 'subject_participation' in d.model_fields_set else .7
        for op in locals:op.preserve_chroma=1-participation
    finishing=Finishing(bloom=.16*d.bloom,reason=d.rationale if d.bloom else '')
    grade=Grade(source_sha256=evidence['source_sha256'],profile=profile,vnext=Stack(technical=t,creative=c,locals=locals,finishing=finishing,development=development,
                provenance={'policy':POLICY,'evidence_key':evidence['key'],'observer':o.observer,'source_status':source_status,'scene_id':o.scene_id,'setup_id':o.setup_id,'subject_id':o.subject_id,'lighting':o.lighting,'intent':o.intent,'mode':d.mode}),look=d.name)
    return grade,{'decision':'REVIEW_REQUIRED','reasons':reasons,'flatness':flatness,'healthy_signal_range':healthy,'temporal_luma_spread':temporal,'source_status':source_status}

def candidate(state,evidence,observation,direction,root='data/color_vnext',resolve=resolve_canonical_media,*,grade_override=None,parent=None):
    start=time.perf_counter();o=observe(evidence,observation);d=Direction.model_validate(direction)
    grade,decision=decide(evidence,o,d)
    if grade is None:return {'decision':decision,'candidate':None}
    if grade_override is not None:grade=Grade.model_validate(grade_override)
    t=legacy_state_to_timeline(state);source=resolve(evidence['source_uri'])
    if content_sha256(source)!=evidence['source_sha256']:raise ValueError('Source changed since color analysis')
    for clip_id in evidence['clip_ids']:
        clip=t.item(clip_id)[1]
        if clip.media_id!=evidence['media_id']:raise ValueError('Color source mapping changed')
        if clip.source_in_us<evidence['source_interval'][0] or clip.source_out_us>evidence['source_interval'][1]:raise ValueError('Source interval exceeds reviewed color evidence')
    identity={'policy':POLICY,'implementation':implementation_key(),'binding':video_binding(state),'evidence_key':evidence['key'],'clip_ids':evidence['clip_ids'],'observation':o.model_dump(mode='json'),'direction':d.model_dump(mode='json'),'grade':grade.model_dump(mode='json'),'parent':parent}
    key=object_sha256(identity);directory=Path(root)/'candidates'/key;directory.mkdir(parents=True,exist_ok=True)
    frames=sample_frames(evidence);baselines=[];outputs=[];hashes=[];files=[];mask_resolver=MaskResolver(resolve)
    for i,(raw,sample) in enumerate(zip(frames,evidence['samples'])):
        masks=mask_resolver.arrays(grade,evidence['media_id'],source,sample['source_us'],raw.shape[:2]) if grade.vnext.locals else []
        base=process(raw,grade,stage='technical');creative_frame=process(raw,grade,stage='creative');out=process(raw,grade,masks)
        paths={}
        for name,pixels in [('technical',base),('creative',creative_frame),('final',out)]:
            path=directory/f'{i}_{name}.png'
            if not cv2.imwrite(str(path),pixels):raise OSError('Could not save rendered candidate')
            paths[name]=str(path)
        files.append(paths);hashes.append(content_sha256(paths['final']));baselines.append(base);outputs.append(out)
    payload={'key':key,**identity,'evidence':evidence,'decision':decision,'rendered_hashes':hashes,'files':files,'stage_hashes':[{name:content_sha256(path) for name,path in row.items()} for row in files],'audit':audit(baselines,outputs,o),'wall_seconds':time.perf_counter()-start}
    payload['record_sha256']=object_sha256(payload);save_manifest(directory/'candidate.json',payload)
    return payload

def load_candidate(key,root='data/color_vnext'):
    if len(key)!=64 or any(c not in '0123456789abcdef' for c in key):raise ValueError('Invalid color candidate key')
    value=json.loads((Path(root)/'candidates'/key/'candidate.json').read_text())
    digest=value.pop('record_sha256')
    if object_sha256(value)!=digest or value['key']!=key:raise ValueError('Color candidate record changed')
    if value.get('implementation')!=implementation_key():raise ValueError('Color implementation changed; render and review a new candidate')
    value['record_sha256']=digest
    for paths,digest in zip(value['files'],value['rendered_hashes']):
        if content_sha256(paths['final'])!=digest:raise ValueError('Rendered candidate pixels changed')
    for paths,digests in zip(value['files'],value['stage_hashes']):
        if any(content_sha256(paths[name])!=digest for name,digest in digests.items()):raise ValueError('Rendered color stage pixels changed')
    sample_frames(value['evidence'])
    return value

def repair(state,c,review,root='data/color_vnext',resolve=resolve_canonical_media):
    """Bounded issue-specific repair; output always requires a new visual critique."""
    if c['binding']!=video_binding(state):raise ValueError('Cannot repair a stale color candidate')
    r=validate_review(c,review)
    if r.decision not in ('ADJUST','ABSTAIN'):raise ValueError('Repair requires an unresolved review')
    g=Grade.model_validate(c['grade']);s=g.vnext
    kinds={i.kind for i in r.issues if i.severity in ('repair','reject')}
    kinds.update(a for row in c['audit']['samples'] for a in row['alarms'])
    if not kinds:raise ValueError('Repair needs an identified issue, not an arbitrary stronger grade')
    if kinds&{'skin_cast','neutral_cast','product_cast','lighting_intent'}:
        s.creative.warmth*=.35;s.creative.tint*=.35;s.creative.shadow_cool*=.35;s.creative.chroma*=.7
        for local in s.locals:local.preserve_chroma=1;local.warmth=0;local.chroma=0
    if 'clipping' in kinds:s.technical.exposure_ev=min(0,s.technical.exposure_ev);s.creative.contrast*=.6;s.creative.highlight_softness=min(1,s.creative.highlight_softness+.2)
    if 'crushing' in kinds:s.creative.density=min(0,s.creative.density);s.creative.contrast*=.6
    if 'saturation' in kinds:s.creative.chroma=min(0,s.creative.chroma*.5)
    if 'mask_boundary' in kinds:s.locals=[];s.creative.warmth=0;s.creative.tint=0;s.creative.shadow_cool=0
    if s.development is not None and kinds&{'skin_cast','neutral_cast','product_cast','lighting_intent','clipping','crushing','saturation'}:
        s.development.amount*=.65
    if kinds&{'excessive_glow','texture_loss'}:s.finishing.bloom=0
    exposure_repaired=False
    if 'exposure' in kinds:
        o=Observation.model_validate(c['observation'])
        patches=[p for p in o.patches if p.purpose in ('face','skin') and p.confidence>=.85]
        if patches and o.masks and o.intent=='natural' and o.lighting not in INTENTIONAL:
            from .processing import to_lab
            # Only a visual finding can request this lift. Darker reflectance alone
            # must never automatically be diagnosed as underexposure.
            ratios=[]
            for p in patches:
                base=cv2.imread(c['files'][p.sample_index]['technical'])
                lab=to_lab(base[...,::-1].astype(np.float32)/255)
                subject=float(np.median(patch_pixels(lab,p)[...,0]));scene=float(np.median(lab[...,0]))
                ratios.append(max(0,3*np.log2(max(scene,.01)/max(subject,.01))*.5))
            lift=float(np.clip(np.median(ratios),0,.25))
            if lift>0:
                if not s.locals:s.locals=[Local(region='visually underexposed subject',mask=o.masks[0],reason='Bounded lift requested by independent visual exposure finding; not inferred from skin tone alone.')]
                for op in s.locals:op.exposure_ev=min(.5,op.exposure_ev+lift)
                exposure_repaired=True
    if kinds <= {'taste','other','shot_mismatch','exposure'} and not exposure_repaired:raise ValueError('This judgement needs revised semantic/taste evidence; no blind automatic repair')
    s.provenance['repair']={'parent':c['key'],'critique':r.model_dump(mode='json'),'kinds':sorted(kinds)}
    return candidate(state,c['evidence'],c['observation'],c['direction'],root,resolve,grade_override=g,parent=c['key'])

def plan(state,selections,root='data/color_vnext',resolve=resolve_canonical_media):
    if state.get('color_grading',{}).get('enabled'):raise ValueError('Bypass legacy global Color explicitly before applying source Color VNext')
    timeline=legacy_state_to_timeline(state);actions=[];decisions=[];seen=set()
    for selection in selections:
        c=load_candidate(selection['candidate_key'],root);review=validate_review(c,selection['critique'])
        if c['binding']!=video_binding(state):raise ValueError('Color candidate source/timeline mapping is stale')
        if content_sha256(resolve(c['evidence']['source_uri']))!=c['evidence']['source_sha256']:raise ValueError('Color source changed')
        if review.decision!='USE':decisions.append({'key':c['key'],'decision':review.decision});continue
        grade=Grade.model_validate(c['grade']);g=grade.model_dump(mode='json')
        if not c['evidence']['still'] and not review.full_motion_reviewed:raise ValueError('Video color motion review is still required')
        if not c['evidence']['still']:
            from .review import verify_receipt
            verify_receipt(c,review.motion_review_sha256,root)
        # Revalidate model files, full quality intervals and identity before creating an action.
        if grade.vnext.locals:
            resolver=MaskResolver(resolve)
            resolver.arrays(grade,c['evidence']['media_id'],resolve(c['evidence']['source_uri']),c['evidence']['samples'][0]['source_us'],(1,1))
        for clip_id in c['clip_ids']:
            if clip_id in seen:raise ValueError('Conflicting color candidates target the same clip')
            seen.add(clip_id);track,clip=timeline.item(clip_id)
            if track.locked or clip.locked or clip.properties.get('sequence_color',{}).get('manual'):raise ValueError('Locked/manual color is protected')
        g['vnext']['provenance']['review']={'candidate':c['key'],'record_sha256':c['record_sha256'],'critique':review.model_dump(mode='json')}
        actions.append(EditAction(action_id='cvn_'+c['key'][:20],action_type='SET_SEQUENCE_COLOR',target_ids=c['clip_ids'],parameters={'grade':g},created_at=0,origin='model_assisted',reason='Reviewed source correction, creative direction and local finishing: '+c['direction']['rationale'],confidence=c['observation']['confidence'],evidence=[{'candidate_key':c['key'],'reviewer':review.reviewer}]))
        decisions.append({'key':c['key'],'decision':'USE'})
    result=EditPlan(plan_id='cvn_'+object_sha256({'revision':state['revision'],'actions':[a.model_dump(mode='json') for a in actions]})[:20],expected_revision=state['revision'],actions=actions,origin='model_assisted',summary='Perceptual Color VNext: reviewed editable source grades')
    report=EditEngine().validate(state,result)
    if not report['valid']:raise ValueError(report)
    return {'plan':result.model_dump(mode='json'),'decisions':decisions}
