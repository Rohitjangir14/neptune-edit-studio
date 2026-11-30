"""Read-only library comparisons on existing source-bound analysis frames."""
import json
from pathlib import Path
from .template_library import entry
from .analysis import video_binding
from .source import validate_profile
from .contracts import Stack,Technical
from .processing import process
from core_contracts import ColorSourceProfile
from sequence_color.contracts import Grade
from editing_core.adapters import legacy_state_to_timeline
from editing_core.provenance import object_sha256,content_sha256

def source_example(state,root,resolve,template_id,library_sha,video_sha,clip_id,evidence_key,sample,assumed_sdr=False,bypass=False):
    import cv2
    row=entry(template_id,library_sha)
    if video_binding(state)!=video_sha:raise ValueError('Source sequence changed; inspect current frames again')
    if len(evidence_key)!=64 or any(c not in '0123456789abcdef' for c in evidence_key):raise ValueError('Invalid source evidence identity')
    timeline=legacy_state_to_timeline(state)
    try:track,clip=timeline.item(clip_id)
    except KeyError as exc:raise ValueError('Source shot no longer exists') from exc
    if track.kind!='video' or not clip.enabled:raise ValueError('Choose an enabled primary source shot')
    asset=timeline.media[clip.media_id];source=resolve(asset.resolver_uri)
    directory=(Path(root)/'analysis'/evidence_key).resolve()
    evidence=json.loads((directory/'evidence.json').read_text(encoding='utf-8'))
    source_sha=content_sha256(source)
    if evidence.get('key')!=evidence_key or evidence.get('source_sha256')!=source_sha:raise ValueError('Source bytes or evidence changed')
    from .analysis import POLICY
    identity={'policy':POLICY,'source':source_sha,'interval':evidence['source_interval'],'profile':evidence['profile']}
    if object_sha256(identity)!=evidence_key:raise ValueError('Source evidence metadata changed')
    start,end=evidence['source_interval']
    if not start<=clip.source_in_us<clip.source_out_us<=end:raise ValueError('Source interval is no longer covered by this evidence')
    if type(sample) is not int or not 0<=sample<len(evidence['samples']):raise ValueError('Choose an existing source sample')
    selected=evidence['samples'][sample];path=Path(selected['frame']).resolve()
    if path!=directory/f'{sample}.png' or content_sha256(path)!=selected['sha256']:raise ValueError('Source preview image changed')
    if not start<=selected['source_us']<=end:raise ValueError('Source sample clock changed')
    profile=ColorSourceProfile.model_validate(evidence['profile']);interpretation='reviewed_sdr_assumption' if assumed_sdr else 'metadata_sdr'
    validate_profile(profile,interpretation)
    frame=cv2.imread(str(path))
    if frame is None:raise ValueError('Source preview unavailable')
    if not bypass:
        if row['kind']=='colour':
            frame=process(frame,Grade(source_sha256=source_sha,profile=profile,vnext=Stack(technical=Technical(interpretation=interpretation),development=row['recipe'])))
        else:
            from typography_intelligence.rendering import render
            from editing_core.composition import alpha_over
            rgba=cv2.cvtColor(frame,cv2.COLOR_BGR2RGBA)
            rgba=alpha_over(rgba,render(row['recipe'],frame.shape[1],frame.shape[0],1500000,4000000))
            frame=cv2.cvtColor(rgba,cv2.COLOR_RGBA2BGR)
    ok,png=cv2.imencode('.png',frame)
    if not ok:raise ValueError('Source comparison could not be encoded')
    if content_sha256(source)!=source_sha:raise ValueError('Source changed during preview')
    return png.tobytes()
