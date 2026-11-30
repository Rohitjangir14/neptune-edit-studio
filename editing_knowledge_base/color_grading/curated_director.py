"""Deterministic clip-level decisions above the existing Universal Color Engine.

Planning is read-only. Rendering never analyzes or ranks presets. All measurement
thresholds are V1 heuristics, not semantic person/scene recognition.
"""
import copy
import hashlib
import json
from pathlib import Path
from dataclasses import dataclass, asdict
from collections import OrderedDict
import cv2
import numpy as np
from core_contracts import (ColorGradeProfile, ColorSourceProfile, ColorRange,
                            OutputColorProfile, TechnicalCorrection)
from .color_engine import AutoColorAnalyzer, get_color_engine
from .preset_library import PresetLibrary

POLICY_VERSION = 'curated-color-v4.1-calibrated'
CALIBRATION_POLICY_VERSION = 'curated-color-v2-calibration.0'


@dataclass(frozen=True)
class ColorPolicy:
    sample_count: int = 5
    shortlist_count: int = 4
    minimum_gain: float = .002
    minimum_safety: float = .80
    intensity_floor: float = .07
    intensity_span: float = .53
    v2_shortlist_count: int = 5
    strength_candidates: tuple = (.15, .25, .35, .50, .65)
    explicit_style_strength: float = .80
    underprocessing_weight: float = .35
    autonomous_strengths: tuple = (.80, .90, 1.00)


def sample_video(path, count=5, max_width=384):
    cap = cv2.VideoCapture(str(path))
    try:
        total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
        fps = cap.get(cv2.CAP_PROP_FPS)
        if not cap.isOpened() or total < 1 or fps <= 0:
            raise ValueError('Cannot sample video')
        indices = np.unique(np.linspace(.12, .85, count).clip(0,1) * max(0,total-1)).astype(int)
        frames, times = [], []
        for index in indices:
            cap.set(cv2.CAP_PROP_POS_FRAMES, int(index))
            ok, frame = cap.read()
            if not ok:
                raise ValueError(f'Cannot decode representative frame {index}')
            if max_width and frame.shape[1] > max_width:
                frame = cv2.resize(frame, (max_width, round(frame.shape[0]*max_width/frame.shape[1])), interpolation=cv2.INTER_AREA)
            frames.append(frame)
            times.append(float(index/fps))
        return frames, times
    finally:
        cap.release()


def frame_signature(frame):
    rgb = frame[..., ::-1].astype(np.float32)/255
    luma = rgb @ np.array([.2126,.7152,.0722], dtype=np.float32)
    peak, low = rgb.max(-1), rgb.min(-1)
    chroma = peak-low
    p1,p5,p50,p95,p99 = np.percentile(luma, [1,5,50,95,99])
    neutral = (chroma < .065) & (luma > .15) & (luma < .95)
    skin = get_color_engine().build_skin_mask(rgb)[...,0] > .5
    red = (rgb[...,0] > .7) & (rgb[...,0]-rgb[...,1] > .22) & (rgb[...,0]-rgb[...,2] > .22)
    green = (rgb[...,1] > .7) & (rgb[...,1]-rgb[...,0] > .3) & (rgb[...,1]-rgb[...,2] > .3)
    cast = float((rgb[...,0]-rgb[...,2])[neutral].mean()) if neutral.any() else 0.
    dynamic = float(p95-p5)
    # Joint tonal and color deficit: elevated blacks/low whites capture lifted flat footage.
    flatness = float(np.clip(.45*max(0,(.65-dynamic)/.65) + .30*max(0,(.22-chroma.mean())/.22)
                            + .25*np.clip((p5-.025)/.20,0,1), 0,1))
    gray = luma.astype(np.float32)
    local_contrast = float(np.mean(np.abs(gray - cv2.GaussianBlur(gray, (0,0), 2))))
    texture = float(np.mean(np.abs(cv2.Laplacian(gray, cv2.CV_32F))))
    h,w = gray.shape
    center = gray[h//4:3*h//4,w//4:3*w//4]
    border = np.concatenate((gray[:h//4].ravel(),gray[3*h//4:].ravel(),
                             gray[h//4:3*h//4,:w//4].ravel(),gray[h//4:3*h//4,3*w//4:].ravel()))
    subject_separation = float(abs(center.mean()-border.mean())) if center.size and border.size else 0.
    return dict(exposure=float(np.log2(max(p50,1e-5)/.45)), midtone=float(p50), black=float(p1),
                white=float(p99), highlight_clipping=float((luma>=.985).mean()),
                shadow_clipping=float((luma<=.015).mean()), contrast=dynamic, dynamic_range=dynamic,
                saturation=float(chroma.mean()), colorfulness=float(chroma.std()+.3*chroma.mean()),
                neutral_balance=cast, neutral_confidence=float(neutral.mean()), warm_cool_cast=cast,
                skin_presence=float(skin.mean()), skin_confidence=min(1.,float(skin.mean())*5),
                red_risk=float(red.mean()), red_clipping=float((red & (rgb[...,0]>.98)).mean()),
                green_risk=float(green.mean()), already_graded_likelihood=float(np.clip((dynamic-.55)*1.5+chroma.mean(),0,1)),
                flatness=flatness, local_contrast=local_contrast, texture=texture,
                color_separation=float(np.std(chroma)), subject_background_separation=subject_separation,
                highlight_rolloff=float(p99-p95))


def signature(frames, confidence=1.):
    if not frames:
        raise ValueError('At least one representative frame required')
    items = [frame_signature(frame) for frame in frames]
    result = {key: float(np.median([item[key] for item in items])) for key in items[0]}
    result['source_profile_confidence'] = float(confidence)
    result['temporal_variation'] = float(np.ptp([item['midtone'] for item in items]))
    # Never let median aggregation hide a dangerous shot.
    for key in ('highlight_clipping','shadow_clipping','red_clipping','red_risk','green_risk'):
        result[key] = max(item[key] for item in items)
    return result


def classify(sig):
    states = []
    for name, yes in [
        ('UNKNOWN',sig['source_profile_confidence']<.3),
        ('VERY_FLAT',sig['flatness']>.65), ('FLAT',.38<sig['flatness']<=.65),
        ('NEEDS_SLIGHT_PUNCH',.12<sig['flatness']<=.38),
        ('LOW_CONTRAST',sig['contrast']<.4), ('HIGH_CONTRAST',sig['contrast']>.85),
        ('LOW_SATURATION',sig['saturation']<.10), ('HIGH_SATURATION',sig['saturation']>.40),
        ('UNDEREXPOSED',sig['midtone']<.20), ('OVEREXPOSED',sig['midtone']>.8),
        ('WARM_CAST',sig['warm_cool_cast']>.03), ('COOL_CAST',sig['warm_cool_cast']<-.03),
        ('MIXED',sig['temporal_variation']>.3)]:
        if yes: states.append(name)
    if not states: states.append('ALREADY_GOOD')
    return states


def classify_grade_need(sig):
    """Separate visual grade need from the source's declared transfer profile."""
    conditions=[]
    if sig['source_profile_confidence'] < .3: conditions.append('UNKNOWN')
    if sig['flatness'] > .67: conditions.extend(('VERY_FLAT','NEEDS_STRONG_GRADE'))
    elif sig['flatness'] > .44: conditions.extend(('FLAT','NEEDS_STRONG_GRADE'))
    elif sig['flatness'] > .25: conditions.append('NEEDS_MEDIUM_GRADE')
    else: conditions.append('HEALTHY')
    for name, yes in (
        ('LOW_SATURATION',sig['saturation']<.11),('LOW_CONTRAST',sig['contrast']<.42),
        ('WASHED_BLACKS',sig['black']>.075),('UNDEREXPOSED',sig['midtone']<.20),
        ('OVEREXPOSED',sig['midtone']>.80),('HIGH_CONTRAST',sig['contrast']>.85),
        ('WARM_CAST',sig['warm_cool_cast']>.03),('COOL_CAST',sig['warm_cool_cast']<-.03),
        ('MIXED',sig['temporal_variation']>.30)):
        if yes: conditions.append(name)
    if 'UNKNOWN' in conditions: need='NONE'
    elif 'VERY_FLAT' in conditions or ('LOW_SATURATION' in conditions and 'LOW_CONTRAST' in conditions): need='STRONG'
    elif 'FLAT' in conditions or len(set(conditions)&{'LOW_SATURATION','LOW_CONTRAST','WASHED_BLACKS'})>=2: need='STRONG'
    elif set(conditions)&{'NEEDS_MEDIUM_GRADE','LOW_SATURATION','LOW_CONTRAST','WASHED_BLACKS'}: need='MEDIUM'
    elif sig['already_graded_likelihood']>.72 or (sig['saturation']>.36 and sig['contrast']>.68):
        conditions.append('ALREADY_GRADED'); need='NONE'
    else:
        conditions.append('NEEDS_LIGHT_POLISH'); need='LIGHT'
    return need, sorted(set(conditions))


FAMILY_TERMS = {
 'clean_natural': {'clean','natural','business','educational'},
 'social_creator': {'social','creator','vlog','bright'},
 'portrait': {'portrait','person','soft'}, 'cinematic': {'cinematic','cinema','dramatic'},
 'film': {'film','documentary','cinematic'}, 'travel': {'travel','nature','outdoor'},
 'fashion_luxury': {'fashion','luxury','luxurious','premium'},
 'moody_dramatic': {'moody','dark','dramatic'},
 'high_energy_fitness': {'fitness','gym','sports','energetic','action'},
 'product_food': {'product','food'}, 'warm_romantic': {'warm','romantic','wedding'},
 'cool_modern': {'cool','modern','business'}, 'vintage_nostalgic': {'vintage','nostalgic'},
 'night_urban': {'night','urban','city','neon'},
}


def production_shortlist(sig, grade_need, conditions, library, output, intent='', limit=6):
    ordered_tokens=[part for part in ''.join(c.lower() if c.isalnum() else ' ' for c in intent).split()]
    tokens=set(ordered_tokens)
    allowed={'LIGHT':{'SUBTLE'},'MEDIUM':{'MEDIUM'},'STRONG':{'MEDIUM','STRONG'}}.get(grade_need,set())
    family_scores={family:len(tokens&terms)*4 for family,terms in FAMILY_TERMS.items()}
    if ordered_tokens:
        # User/content intent is conventionally stated before mood (for example
        # "travel cinematic"). Keep mood-related families in the shortlist,
        # while giving the declared content family the strongest prior.
        for family,terms in FAMILY_TERMS.items():
            if ordered_tokens[0] in terms: family_scores[family]+=2
    if not tokens:
        priors={'LIGHT':('clean_natural','social_creator','portrait'),
                'MEDIUM':('clean_natural','film','cool_modern','product_food'),
                'STRONG':('cinematic','film','travel','moody_dramatic')}.get(grade_need,())
        for index,family in enumerate(priors): family_scores[family]+=3-index*.4
    top_score=max(family_scores.values(),default=0)
    chosen={family for family,score in family_scores.items() if score==top_score}
    # Include closely related families for explicit multi-dimensional intent.
    if tokens:
        chosen |= {family for family,score in family_scores.items() if score>=max(1,top_score-2)}
    ranked=[]
    for meta,lut in library.discover(roles=('production_curated',)):
        if meta.library_role!='production_curated' or meta.strength_class not in allowed: continue
        if meta.input_transfer!=output.transfer.value or meta.input_primaries!=output.primaries.value: continue
        if meta.family not in chosen: continue
        if set(conditions)&set(meta.avoid_when): continue
        match=family_scores.get(meta.family,0)*2 + len(tokens&set(meta.moods))*2 + len(tokens&set(meta.genres))*2 + len(tokens&set(meta.subjects))
        match += len(set(conditions)&set(meta.best_for))*1.5
        if sig['skin_presence']>.03 and not meta.skin_safe: continue
        ranked.append((match,meta,lut))
    return sorted(ranked,key=lambda row:(-row[0],row[1].preset_id))[:limit]


def estimate_intensity(sig, meta, policy=ColorPolicy()):
    needed = policy.intensity_floor + policy.intensity_span*sig['flatness']
    needed *= np.clip(meta.default_intensity/.30, .6, 1.2)
    risk = max(sig['highlight_clipping']*3, sig['red_clipping']*4,
               max(0,sig['saturation']-.3)*2, sig['already_graded_likelihood']*.3)
    return round(float(np.clip(needed*(1-min(.8,risk)),meta.min_intensity,meta.max_intensity)),4)


def shortlist(sig, states, library, output, intent='', policy=ColorPolicy(), roles=None, limit=None):
    ranked = []
    for meta,lut in library.discover(roles=roles):
        # This is the preserved V1/V2 ranking helper. Production V3 uses the
        # family-first production_shortlist path below.
        if roles is None and meta.library_role == 'production_curated':
            continue
        if roles is not None and meta.library_role not in roles:
            continue
        if meta.input_transfer != output.transfer.value or meta.input_primaries != output.primaries.value:
            continue
        if set(states) & set(meta.avoid_when):
            continue
        score = len(set(states)&set(meta.best_for))
        if sig['skin_presence']>.03:
            if not meta.skin_safe: continue
            score += .5 if 'person' in meta.preferred_subjects else 0
        score += .6 if meta.category.lower() in intent.lower().split() else 0
        score -= .5 if meta.highlight_aggression == 'high' or meta.red_aggression == 'high' else 0
        score += .1 if meta.character.get('warmth') == 'neutral' else 0
        ranked.append((score,meta,lut))
    ordered = sorted(ranked,key=lambda row:(-row[0],row[1].preset_id))
    return ordered[:limit or policy.shortlist_count]


def strength_candidates(meta, states, intent, policy=ColorPolicy()):
    values = tuple(meta.search_intensities) or policy.strength_candidates
    values = [float(value) for value in values if meta.min_intensity <= value <= meta.max_intensity]
    values = [value for value in values if value < policy.explicit_style_strength]
    if not values:
        values = [meta.default_intensity]
    if 'ALREADY_GOOD' in states:
        values = [value for value in values if value <= .20] or [min(.20, meta.max_intensity)]
    explicit = bool(intent.strip())
    if (meta.stylization == 'strong' and explicit and
            meta.min_intensity <= policy.explicit_style_strength <= meta.max_intensity):
        values.append(policy.explicit_style_strength)
    return sorted(set(round(value,4) for value in values))


def visual_improvement_score(before, after, source_signature, states):
    """Score progress toward balanced targets rather than raw saturation/change."""
    result = signature(after, source_signature['source_profile_confidence'])
    need = source_signature['flatness']
    targets = {
        'contrast': min(.80, source_signature['contrast'] + (.13 if need > .38 else .055)),
        'saturation': min(.27, max(source_signature['saturation'], .16 + .08*need)),
        'black': min(source_signature['black'], .045),
        'local_contrast': source_signature['local_contrast'] * (1.12 + .16*need),
        'color_separation': source_signature['color_separation'] + .025*need,
        'subject_background_separation': source_signature['subject_background_separation'] + .018*need,
    }
    scales = {'contrast':.22,'saturation':.18,'black':.16,'local_contrast':.035,
              'color_separation':.08,'subject_background_separation':.10}
    evidence = {}
    progresses = []
    aesthetic = []
    for key,target in targets.items():
        original = source_signature[key]
        current = result[key]
        before_distance = abs(original-target)
        after_distance = abs(current-target)
        progress = float(np.clip((before_distance-after_distance)/max(before_distance,.01),-1,1))
        closeness = float(np.clip(1-after_distance/scales[key],0,1))
        evidence[key] = {'before':original,'after':current,'target':target,
                         'progress':progress,'closeness':closeness}
        progresses.append(progress); aesthetic.append(closeness)
    texture_retention = float(np.clip(result['texture']/max(source_signature['texture'],.002),0,1))
    highlight_quality = float(np.clip(1-result['highlight_clipping']*15-
                                      max(0,result['white']-.98)*10,0,1))
    aesthetic.extend((texture_retention,highlight_quality))
    delta = float(np.mean([np.mean(np.abs(dst.astype(np.float32)-src.astype(np.float32)))/255
                           for src,dst in zip(before,after)]))
    desired_delta = .018 + .075*need
    insufficient_change = float(np.clip((desired_delta-delta)/desired_delta,0,1))
    insufficient_progress = float(np.clip((.18-max(0,np.mean(progresses)))/.18,0,1))
    underprocessing = max(insufficient_change,insufficient_progress) if need > .12 else 0.
    overprocessing = float(np.clip((delta-(.075+.055*need))/.08,0,1))
    evidence.update(visual_change=delta,desired_visual_change=desired_delta,
                    texture_retention=texture_retention,highlight_quality=highlight_quality)
    return {'improvement_score':float(np.clip((np.mean(progresses)+1)/2,0,1)),
            'aesthetic_score':float(np.mean(aesthetic)),
            'underprocessing_penalty':underprocessing,
            'overprocessing_penalty':overprocessing,'output_signature':result,'evidence':evidence}


def safety_score(before, after, lut=None, intensity=0):
    checks = dict(highlight=0., shadows=0., skin=0., neutral=0., saturation=0., red=0.,
                  red_texture_loss=0., green=0., gamut=0., overprocessing=0.)
    for src,dst in zip(before,after):
        a,b = frame_signature(src),frame_signature(dst)
        rgb, out = src[...,::-1]/255.,dst[...,::-1]/255.
        skin = get_color_engine().build_skin_mask(rgb.astype('float32'))[...,0]>.5
        neutral = (rgb.max(-1)-rgb.min(-1)<.06)&(rgb.mean(-1)>.2)
        red = (rgb[...,0]>.7)&(rgb[...,0]-rgb[...,1]>.22)&(rgb[...,0]-rgb[...,2]>.22)
        values = dict(highlight=max(0,b['highlight_clipping']-a['highlight_clipping'])*12,
                      shadows=max(0,b['shadow_clipping']-a['shadow_clipping'])*12,
                      skin=float(np.abs(out-rgb)[skin].mean())*3 if skin.any() else 0.,
                      neutral=float(np.abs((out-out.mean(-1,keepdims=True))-(rgb-rgb.mean(-1,keepdims=True)))[neutral].mean())*8 if neutral.any() else 0.,
                      saturation=max(0,b['saturation']-max(.36,a['saturation']))*4,
                      red=max(0,b['red_clipping']-a['red_clipping'])*15,
                      green=max(0,b['green_risk']-a['green_risk'])*6,
                      gamut=float(((lut.apply(rgb.astype('float32'),intensity)<0)|(lut.apply(rgb.astype('float32'),intensity)>1)).any(-1).mean())*4 if lut else 0.,
                      overprocessing=max(0,float(np.abs(out-rgb).mean())-.08)*5,
                      red_texture_loss=0.)
        if red.sum()>20 and np.std(rgb[...,0][red])>.008:
            # Loss of spatial red detail on the SAME pixels, not changing detector masks.
            dx = np.abs(np.diff(rgb[...,0],axis=1)); dy = np.abs(np.diff(out[...,0],axis=1))
            mask = red[:,1:] & red[:,:-1]
            if mask.any() and dx[mask].mean()>.003:
                values['red_texture_loss'] = max(0,1-float(dy[mask].mean()/dx[mask].mean())-.12)
        for key,value in values.items(): checks[key] = max(checks[key],float(value))
    return max(0.,1-sum(checks.values())), checks


def manual_reason(config):
    if config.get('locked'):
        return 'Color grade is locked'
    if config.get('manual_overrides'):
        return 'Manual color overrides are preserved'
    if 'curated' in config:
        if config['curated'].get('owner') != 'auto': return 'Manual curated selection is preserved'
        previous=config['curated'].get('decision',{}).get('selection')
        if previous is not None and config['curated'].get('selection')!=previous:
            return 'Manual preset/intensity changes are preserved'
        original = config['curated'].get('legacy_snapshot', {})
        if any(config.get(k) != v for k,v in original.items()): return 'Manual grade changes since Auto Color are preserved'
        return None
    defaults = dict(preset='none',exposure=0,
                    temperature=0,tint=0,contrast=1,saturation=1,vibrance=0,look_strength=1,
                    shadows=0,highlights=0,whites=0,blacks=0,vignette=0)
    if any(key in config and config[key] != value for key,value in defaults.items()):
        return 'Existing manual/legacy grade is preserved; opt into Auto Color explicitly'
    return None


def profile_from_config(config):
    stored = config['curated']
    profile = ColorGradeProfile.model_validate(stored['grade_profile'])
    profile.enabled = bool(config.get('enabled',False))
    # Selection lives in one canonical place and remains directly editable.
    profile.curated_lut = copy.deepcopy(stored['selection'])
    snapshot = stored.get('legacy_snapshot', {})
    # Existing manual controls must continue to affect an automatic grade.
    changed = {key:value for key,value in config.items() if key in snapshot and value!=snapshot[key]}
    fields = dict(exposure='exposure_ev',temperature='temperature',tint='tint',contrast='contrast',
                  saturation='saturation',vibrance='vibrance')
    technical=profile.technical_correction.model_dump()
    for key,target in fields.items():
        if key in changed: technical[target]=changed[key]
    profile.technical_correction=TechnicalCorrection.model_validate(technical)
    if 'preset' in changed:
        profile.creative_look=str(changed['preset'])
        profile.curated_lut=dict(preset_id=None,sha256=None,intensity=0.)
    if 'look_strength' in changed: profile.look_strength=float(changed['look_strength'])
    if 'skin_protection' in changed: profile.skin_protection=bool(changed['skin_protection'])
    if 'auto_strength' in changed: profile.auto_correction_strength=float(changed['auto_strength'])
    unsupported=set(changed)-set(fields)-{'enabled','auto_correct','preset','look_strength','skin_protection','auto_strength'}
    if unsupported:
        raise ValueError('Changed manual controls require a new explicit color plan: '+', '.join(sorted(unsupported)))
    return profile


def validate_render_media(config, source_path, timeline=None):
    """Prevent a saved clip decision from silently migrating to different media."""
    if not config.get('curated') or not config.get('enabled'): return
    identity=config['curated'].get('decision',{}).get('media_identity')
    if identity:
        path=Path(source_path).resolve(); stat=path.stat()
        if identity!=dict(path=str(path),size=stat.st_size,mtime_ns=stat.st_mtime_ns):
            raise ValueError('Source media changed since color analysis; create a new color plan')
    if timeline is not None:
        sources={item.media_id for track in timeline.tracks if track.kind=='video' for item in track.items}
        if len(sources)>1:
            raise ValueError('Curated Color V1 supports one source clip per project')


class PresetDirector:
    def __init__(self, library=None, policy=ColorPolicy()):
        self.library = library or PresetLibrary()
        self.policy = policy
        self.cache = OrderedDict()

    def plan(self, path, state, intent=''):
        from media_probe import probe_video_color_profile
        from project_manager import sanitize_state
        config = copy.deepcopy(sanitize_state(state).get('color_grading',{}))
        # V1 chooses one source-level grade. Do not silently grade unrelated sources.
        tracks=(state.get('canonical_timeline') or {}).get('tracks',[])
        sources={item.get('media_id') for track in tracks if track.get('kind')=='video' for item in track.get('items',[])}
        if len(sources)>1:
            return dict(status='abstained',reason='Auto Color V1 requires one source clip',color_grading=config)
        reason = manual_reason(config)
        if reason:
            return dict(status='abstained',reason=reason,color_grading=config)
        path = Path(path).resolve()
        stat = path.stat()
        identity = dict(path=str(path),size=stat.st_size,mtime_ns=stat.st_mtime_ns)
        key = hashlib.sha256(json.dumps([identity,state.get('revision'),config,intent,
                  POLICY_VERSION,asdict(self.policy),self.library.version],sort_keys=True).encode()).hexdigest()
        if key in self.cache: return copy.deepcopy(self.cache[key])
        override=config.get('input_profile')
        source = probe_video_color_profile(str(path),user_override=None if override in (None,'auto') else override)
        decoded = source.model_copy(deep=True)
        decoded.color_range = ColorRange.FULL  # OpenCV has already expanded YUV limited range.
        frames,times = sample_video(path,self.policy.sample_count)
        from core_contracts import ColorTransfer, ColorPrimaries
        target=config.get('output_profile','sdr_rec709').lower()
        output=OutputColorProfile()
        if target in ('hdr_hlg','hdr_pq'):
            output=OutputColorProfile(target_id=target.upper(),primaries=ColorPrimaries.BT2020,
                                     transfer=ColorTransfer.HLG if target=='hdr_hlg' else ColorTransfer.PQ)
        elif target!='sdr_rec709':
            raise ValueError('Unsupported output profile: '+target)
        result = self.evaluate_final(frames,decoded,intent,output=output)
        result.update(media_identity=identity,cache_key=key,timestamps=times,source_profile=source.model_dump(mode='json'),
                      project_revision=state.get('revision'),library_version=self.library.version,policy_version=POLICY_VERSION)
        if result['status']=='planned':
            config.update(enabled=True, auto_correct=True)
            snapshot = {k:v for k,v in config.items() if k!='curated'}
            config['curated'] = dict(owner='auto',selection=result['selection'],grade_profile=result['grade_profile'],
                                     legacy_snapshot=snapshot,decision={k:v for k,v in result.items() if k not in ('grade_profile',)})
        result['color_grading']=config
        self.cache[key]=copy.deepcopy(result)
        if len(self.cache)>16: self.cache.popitem(last=False)
        return result

    def evaluate_final(self, frames, source, intent='', output=None):
        """Production: source recovery, then evidence-based creative finishing."""
        from .finish_director import evaluate
        return evaluate(self, frames, source, intent, output)

    def calibrate_v2(self, path, state=None, intent=''):
        """Read-only V2 preset-strength search; never changes production state."""
        from media_probe import probe_video_color_profile
        state = state or {'revision': 1, 'color_grading': {}}
        config = copy.deepcopy(state.get('color_grading', {}))
        path = Path(path).resolve()
        stat = path.stat()
        identity = dict(path=str(path),size=stat.st_size,mtime_ns=stat.st_mtime_ns)
        override = config.get('input_profile')
        source = probe_video_color_profile(str(path),user_override=None if override in (None,'auto') else override)
        decoded = source.model_copy(deep=True)
        decoded.color_range = ColorRange.FULL
        frames,times = sample_video(path,self.policy.sample_count,max_width=256)
        result = self.evaluate_v2(frames,decoded,intent)
        result.update(media_identity=identity,timestamps=times,
                      source_profile=source.model_dump(mode='json'),
                      project_revision=state.get('revision'),library_version=self.library.version,
                      policy_version=CALIBRATION_POLICY_VERSION,
                      production_defaults_changed=False)
        return result

    def evaluate(self, frames, source, intent='', output=None):
        output = output or OutputColorProfile()
        analyzer = AutoColorAnalyzer(temporal_smoothing=0)
        corrections = [analyzer.analyze_frame(f, source_profile=source).model_dump() for f in frames]
        numeric = ('exposure_ev','temperature','tint','contrast','saturation','vibrance')
        tech = TechnicalCorrection(**{k:float(np.median([x[k] for x in corrections])) for k in numeric},
                                   explanation='Median technical correction across representative frames')
        # Use existing normalization, bounded globally once per clip to avoid pumping.
        profile = ColorGradeProfile(input_profile=source,output_profile=output,technical_correction=tech,
                                    creative_look='identity',provenance={'policy':POLICY_VERSION,'decoded_range':'full'})
        engine = get_color_engine()
        before = [engine.grade_frame_full(f,profile) for f in frames]
        sig = signature(before,source.detection_confidence)
        states = classify(sig)
        selection = dict(preset_id=None,sha256=None,intensity=0.)
        baseline = sig['flatness']
        candidates=[]
        # V2 remains calibration-only until human review approves new defaults.
        ranked = shortlist(sig,states,self.library,output,intent,self.policy,
                           roles=('v1_reference',))
        for match,meta,lut in ranked:
            intensity=estimate_intensity(sig,meta,self.policy)
            proposed=dict(preset_id=meta.preset_id,sha256=lut.sha256,intensity=intensity)
            trial=profile.model_copy(deep=True); trial.curated_lut=proposed
            after=[engine.grade_frame_full(f,trial,lut) for f in frames]
            safety,checks=safety_score(before,after,lut,intensity)
            gain=baseline-signature(after,source.detection_confidence)['flatness']
            score=gain-.12*(1-safety)+.001*match
            candidates.append(dict(preset_id=meta.preset_id,intensity=intensity,safety=safety,checks=checks,
                                   improvement=gain,score=score,selection=proposed))
        viable=[x for x in candidates if x['safety']>=self.policy.minimum_safety and x['improvement']>=self.policy.minimum_gain and x['score']>0]
        reason='No creative LUT: no candidate offered a safe useful improvement'
        safety=1.
        if viable and not (set(states)&{'UNKNOWN','HIGH_SATURATION'}) and sig['flatness']>.12:
            winner=sorted(viable,key=lambda x:(-x['score'],x['preset_id']))[0]
            selection=winner['selection']; safety=winner['safety']
            reason='Best measured improvement after skin, highlight, red, neutral and gamut safety penalties'
        if 'UNKNOWN' in states:
            return dict(status='abstained',reason='Source profile confidence too low; select source profile manually',
                        signature=sig,states=states,shortlist=candidates,selection=selection,safety=1.)
        profile.curated_lut=selection
        return dict(status='planned',signature=sig,states=states,shortlist=candidates,selection=selection,
                    safety=safety,reason=reason,grade_profile=profile.model_dump(mode='json'))

    def evaluate_v2(self, frames, source, intent='', output=None):
        """Rank V2 preset and intensity together for human calibration review."""
        output = output or OutputColorProfile()
        analyzer = AutoColorAnalyzer(temporal_smoothing=0)
        corrections = [analyzer.analyze_frame(frame, source_profile=source).model_dump()
                       for frame in frames]
        numeric = ('exposure_ev','temperature','tint','contrast','saturation','vibrance')
        tech = TechnicalCorrection(**{
            key:float(np.median([item[key] for item in corrections])) for key in numeric},
            explanation='Median technical correction across representative frames')
        profile = ColorGradeProfile(input_profile=source,output_profile=output,
                                    technical_correction=tech,creative_look='identity',
                                    provenance={'policy':CALIBRATION_POLICY_VERSION,
                                                'decoded_range':'full','calibration_only':True})
        engine = get_color_engine()
        normalized = [engine.grade_frame_full(frame,profile) for frame in frames]
        sig = signature(normalized,source.detection_confidence)
        states = classify(sig)
        if 'UNKNOWN' in states:
            return {'status':'abstained','reason':'Source profile confidence too low; select source profile manually',
                    'signature':sig,'states':states,'shortlist':[],'ranked_variants':[],
                    'recommended_options':[],'grade_profile':profile.model_dump(mode='json')}
        presets = shortlist(sig,states,self.library,output,intent,self.policy,
                            roles=('v2_evaluation','licensed_curated'),
                            limit=self.policy.v2_shortlist_count)
        variants=[]
        for metadata_match,meta,lut in presets:
            for intensity in strength_candidates(meta,states,intent,self.policy):
                selection={'preset_id':meta.preset_id,'sha256':lut.sha256,'intensity':intensity}
                trial=profile.model_copy(deep=True); trial.curated_lut=selection
                rendered=[engine.grade_frame_full(frame,trial,lut) for frame in frames]
                safety,checks=safety_score(normalized,rendered,lut,intensity)
                quality=visual_improvement_score(normalized,rendered,sig,states)
                score=(.44*quality['aesthetic_score'] + .38*quality['improvement_score'] +
                       .02*min(2.,metadata_match) - self.policy.underprocessing_weight*
                       quality['underprocessing_penalty'] - .24*quality['overprocessing_penalty'])
                safe=safety>=self.policy.minimum_safety
                if not safe: score-=1
                variants.append({
                    'preset':meta.preset_id,'display_name':meta.display_name,
                    'category':meta.category,'intensity':intensity,
                    'improvement_score':quality['improvement_score'],
                    'aesthetic_score':quality['aesthetic_score'],'safety_score':safety,
                    'underprocessing_penalty':quality['underprocessing_penalty'],
                    'overprocessing_penalty':quality['overprocessing_penalty'],
                    'safe':safe,'score':float(score),'selection':selection,
                    'safety_checks':checks,'evidence':quality['evidence'],
                    'output_signature':quality['output_signature']})
        variants.sort(key=lambda item:(-item['score'],item['preset'],item['intensity']))
        safe_variants=[item for item in variants if item['safe']]
        if 'ALREADY_GOOD' in states:
            safe_variants=[item for item in safe_variants if item['intensity']<=.20]
        # Human review needs distinct looks, not three strengths of one preset.
        options=[]
        for item in safe_variants:
            if item['preset'] not in {choice['preset'] for choice in options}:
                options.append(item)
            if len(options)==3: break
        reason=('Calibration ranked safe preset-strength combinations with visual-improvement '
                'targets and an explicit insufficient-improvement penalty. No production state changed.')
        return {'status':'calibration','reason':reason,'signature':sig,'states':states,
                'shortlist':[{'preset_id':meta.preset_id,'display_name':meta.display_name,
                              'category':meta.category,'metadata_match':match,
                              'strengths':strength_candidates(meta,states,intent,self.policy)}
                             for match,meta,_ in presets],
                'ranked_variants':variants,'recommended_options':options,
                'grade_profile':profile.model_dump(mode='json')}
