"""Project evidence -> eligible recordings -> diverse choices -> existing editable audio plans."""
from datetime import datetime, timezone
from pathlib import Path
import json
import re
import numpy as np
from editing_core.adapters import legacy_state_to_timeline
from editing_core.provenance import object_sha256
from editing_core.media import resolve_canonical_media
from .analysis import analyze_file, window_evidence
from .director import AudioDirector, choose_music_window, visual_evidence
from .music_catalog import load_catalog, verified_path
from .trends import TrendObservation, currentness

POLICY = 'autonomous-music-selection-v1'


def project_brief(timeline, clips, visual, intent, energy=None, cache_dir='data/audio_analysis_cache'):
    words = set(re.findall(r'[a-z]+', intent.lower()))
    energetic = bool(words & {'festival','sport','sports','energetic','celebration','exciting','hype','dynamic'})
    restrained = bool(words & {'quiet','calm','gentle','restrained','intimate','relaxing','meditative'})
    durations = np.array([(c.timeline_end_us-c.timeline_start_us)/1e6 for c in clips])
    activity = float(np.average([visual[c.item_id]['motion'] for c in clips], weights=durations))
    cadence = float(1/(1+np.median(durations)/2))
    inferred = .75*activity + .25*cadence
    target = float(energy if energy is not None else (.55*inferred+.45*(.8 if energetic else .2)) if energetic != restrained else inferred)
    voice = []; source = {}; failures = []
    for clip in clips:
        asset = timeline.media[clip.media_id]
        if asset.has_audio is False: continue
        try:
            if clip.media_id not in source:
                source[clip.media_id] = analyze_file(resolve_canonical_media(asset.resolver_uri), cache_dir)
            evidence = window_evidence(source[clip.media_id],clip.source_in_us/1e6,clip.source_out_us/1e6)
            voice.append(evidence.get('voice_candidate',0)*(.5+.5*visual[clip.item_id].get('faces',0)))
        except (ValueError,RuntimeError,FileNotFoundError) as exc:
            failures.append({'media_id':clip.media_id,'reason':str(exc)})
    return {'intent':intent, 'target_energy':target, 'visual_activity':activity, 'cut_cadence':cadence,
            'original_audio_competition':float(np.mean(voice)) if voice else 0., 'source_evidence_failures':failures,
            'interpretation':'Explicit energy overrides; otherwise visual activity/cadence plus a transparent intent vocabulary. No inferred lyrics or genre recognition.',
            'story_context':'Canonical shot order and timing are preserved; no new story structure is invented.'}


def excerpt_features(music, start, duration):
    times = np.asarray(music['times']); mask = (times>=start)&(times<=start+duration)
    def avg(key): return float(np.mean(np.asarray(music[key])[mask])) if mask.any() else 0.
    pulse = music.get('pulse_seconds') or 1.
    confidence = music.get('pulse_confidence',0)
    # Relative energy is track-normalized; spectral texture and pulse add independent evidence.
    drive = float(np.clip(.45*confidence*np.clip((1/pulse-.5)/2.5,0,1)+.35*avg('onset')+.2*avg('energy'),0,1))
    texture = float(np.clip(np.sqrt(max(0,avg('flatness')))*3,0,1))
    dynamics = float(np.clip(music['dynamic_range_db']/24,0,1))
    voice_band = avg('voiceband')
    return {'drive':drive, 'texture':texture, 'dynamics':dynamics, 'pulse_confidence':confidence,
            'pulse_rate':float(np.clip((1/pulse)/4,0,1)), 'voice_band':voice_band,
            'vector':[drive,texture,dynamics,float(np.clip((1/pulse)/4,0,1)),confidence]}


def score_recording(music, clips, visual, duration, brief):
    start, window = choose_music_window(music,clips,visual,duration)
    features = excerpt_features(music,start,duration)
    # Drive is intentionally not loudness: the complete mix is subsequently normalized.
    energy_fit = 1-abs(features['drive']-brief['target_energy'])
    progression = (window['visual_energy_correlation']+1)/2
    space = 1-brief['original_audio_competition']*features['voice_band']
    structural = float(np.clip(.5+window['score'],0,1))
    score = .45*energy_fit+.25*progression+.2*space+.1*structural
    reasons = [f"Energy fit {energy_fit:.2f} for requested/evidenced energy {brief['target_energy']:.2f}",
               f"Excerpt visual/music progression correlation {window['visual_energy_correlation']:.2f}",
               f"Acoustic space for original sound {space:.2f}; voice-band evidence is not verified vocals"]
    direction = ('More driving pulse' if features['drive']>=.4 else 'Gentler pulse') + (' / textured' if features['texture']>=.35 else ' / smoother texture')
    return {'fit':float(score),'excerpt':window,'features':features,'direction':direction,'reasons':reasons}


def distance(a,b):
    return float(np.linalg.norm(np.asarray(a['features']['vector'])-np.asarray(b['features']['vector']))/np.sqrt(5))


def choose_diverse(ranked, count=3, previous=None, action='choose'):
    eligible = [r for r in ranked if r['fit']>=.58]
    if action in ('change_music','different_direction'):
        eligible = [r for r in eligible if not r.get('is_current')]
    if action == 'different_direction' and previous:
        eligible = [r for r in eligible if distance(r,previous)>=.12]
    eligible.sort(key=lambda r:(-r['score'],r['recording_id']))
    if not eligible: return []
    chosen = [eligible.pop(0)]
    while eligible and len(chosen)<count:
        credible = [(min(distance(row,old) for old in chosen),row) for row in eligible
                    if row['fit']>=max(.58,chosen[0]['fit']-.16)]
        credible = [(d,row) for d,row in credible if d>=.12]
        if not credible: break
        _, choice = min(credible,key=lambda pair:(-(pair[1]['score']+.25*pair[0]),pair[1]['recording_id']))
        choice['difference_from_best'] = distance(choice,chosen[0]); chosen.append(choice); eligible.remove(choice)
    return chosen


class MusicSelector:
    def __init__(self,candidates=None,observations=None,cache_dir='data/audio_analysis_cache'):
        self.candidates = candidates if candidates is not None else load_catalog()
        if observations is None:
            path = Path('data/music_selection/trends.json')
            observations = json.loads(path.read_text(encoding='utf-8-sig')).get('observations',[]) if path.exists() else []
        self.observations = [o if isinstance(o,TrendObservation) else TrendObservation.model_validate(o) for o in observations]
        self.cache_dir = cache_dir

    def select(self,state,*,intent='',energy=None,usage='production',platform='unspecified',region='unspecified',
               action='choose',count=3,visual=None,now=None,make_plans=True):
        if usage not in ('production','internal_development'): raise ValueError('Invalid usage')
        if action not in ('choose','change_music','different_direction','more_current'): raise ValueError('Invalid selection action')
        if not 1<=count<=3: raise ValueError('Select one to three directions')
        if energy is not None and not (np.isfinite(energy) and 0<=energy<=1): raise ValueError('Invalid energy')
        if action=='choose':
            phrase=intent.lower().strip().rstrip('.!?')
            if phrase in ('change the music','change music'): action='change_music'
            elif phrase in ('give me a different direction','different direction'): action='different_direction'
            elif phrase in ('make it more current','more current'): action='more_current'
        now = now or datetime.now(timezone.utc)
        timeline = legacy_state_to_timeline(state)
        clips = [c for c in timeline.track('video').items if c.enabled]
        if not clips: raise ValueError('An editable video timeline is required')
        protected = any(t.locked or t.muted or any(i.locked or (i.audio and i.provenance.origin=='user') for i in t.items)
                        for t in timeline.tracks if t.kind=='audio')
        if protected: return {'status':'abstained','reason':'Audio locks, mute or manual audio edits protect the soundtrack','choices':[]}
        visual = visual or {c.item_id:visual_evidence(timeline,c) for c in clips}
        brief = project_brief(timeline,clips,visual,intent,energy,self.cache_dir)
        if brief.get('source_evidence_failures'):
            return {'status':'abstained','reason':'Source audio evidence failed; resolve missing/invalid media before selection','brief':brief,'choices':[]}
        current_hashes = {timeline.media[i.media_id].fingerprint for t in timeline.tracks if t.kind=='audio' for i in t.items
                          if i.media_id and ((i.audio and i.audio.role=='bgm') or i.properties.get('role')=='bgm')}
        current_uris = {timeline.media[i.media_id].resolver_uri for t in timeline.tracks if t.kind=='audio' for i in t.items
                        if i.media_id and ((i.audio and i.audio.role=='bgm') or i.properties.get('role')=='bgm')}
        ranked=[]; rejected=[]; recommendations=[]; seen=set(); by_id={}
        wants_current = action=='more_current' or bool({'current','trending','fresh'} & set(re.findall(r'[a-z]+',intent.lower())))
        for candidate in sorted(self.candidates,key=lambda c:(c.recording_id,c.uri or '')):
            if candidate.recording_id in by_id: raise ValueError('Duplicate recording IDs must be consolidated in the catalog')
            by_id[candidate.recording_id]=candidate
            rights = candidate.render_rights(usage)
            trend = currentness(candidate.recording_id,self.observations,platform,region,now)
            if rights is None:
                recommendations.append({'recording_id':candidate.recording_id,'title':candidate.title,'rights':candidate.rights,
                    'source_url':candidate.source_url,'currentness':trend,'status':'not_renderable',
                    'platform_matches':candidate.platform==platform and region in candidate.regions,
                    'guidance':'Check track/region/account permission in the official platform. Attach there after export. Without accessible audio Neptune cannot verify this song\'s fit, beats or excerpt; these are discovery leads, not ranked recommendations.',
                    'picture_cut_seconds':[c.timeline_start_us/1e6 for c in clips]})
                continue
            try:
                path = verified_path(candidate)
                if candidate.content_sha256 in seen: rejected.append({'recording_id':candidate.recording_id,'reason':'Duplicate audio content'}); continue
                seen.add(candidate.content_sha256)
                from .assets import register_audio
                asset = register_audio(candidate.uri,rights)
                if asset.duration_us>600_000_000: raise ValueError('V1 analysis is bounded to ten-minute music tracks')
                music = analyze_file(path,self.cache_dir)
                if music['duration']>600: raise ValueError('V1 analysis is bounded to ten-minute music tracks')
                if music['silent']: raise ValueError('Silent music')
                row = score_recording(music,clips,visual,timeline.duration_us/1e6,brief)
                row.update(recording_id=candidate.recording_id,title=candidate.title,uri=candidate.uri,rights=candidate.rights,
                           content_sha256=candidate.content_sha256,currentness=trend,
                           is_current=candidate.content_sha256 in current_hashes or candidate.uri in current_uris)
                row['score'] = row['fit'] + (trend['bonus'] if wants_current else 0.)
                ranked.append(row)
            except (ValueError,RuntimeError,FileNotFoundError) as exc:
                rejected.append({'recording_id':candidate.recording_id,'reason':str(exc)})
        previous = next((r for r in ranked if r['is_current']),None)
        pool = ranked
        if action=='more_current':
            pool = [r for r in ranked if r['currentness']['status'] in ('fresh_emerging','current_strong') and not r['is_current']]
        choices = choose_diverse(pool,count,previous,action)
        evaluated = [dict(row) for row in sorted(ranked,key=lambda r:(-r['score'],r['recording_id']))]
        for choice in choices:
            if make_plans:
                candidate = by_id[choice['recording_id']]
                planned = AudioDirector(cache_dir=self.cache_dir).plan(state,candidate.uri,candidate.render_rights(usage),
                    energy=brief['target_energy'],usage=usage,visual=visual,align_cuts=False)
                if planned['plan']:
                    planned['plan']['evidence'].append({'selection_policy':POLICY,'recording_id':choice['recording_id'],
                        'fit':choice['fit'],'reasons':choice['reasons'],'currentness':choice['currentness'],'brief':brief})
                choice['audio_report']=planned['report']; choice['plan']=planned['plan']
        reason = ('No fresh, scoped, suitable alternative music evidence; refresh discovery context or choose by editorial fit' if action=='more_current'
                  else 'No eligible music meets fit, rights and requested diversity requirements') if not choices else ''
        report = {'policy':POLICY,'status':'proposed' if choices else 'abstained','reason':reason,'brief':brief,'choices':choices,
                  'evaluated':evaluated, 'rejected':rejected,'discovery_leads':recommendations,
                  'alternative_limit':f'{len(choices)} credible direction(s) from {len(ranked)} analyzed eligible recordings',
                  'currentness_notice':'Currentness is unknown without fresh evidence for the requested platform/region. Acoustic fit does not establish cultural relevance.',
                  'picture_policy':'Keep canonical picture, crop, timing, color and source mapping unchanged',
                  'observed_at':now.isoformat(),'platform':platform,'region':region,'action':action}
        report['evidence_sha256']=object_sha256({'catalog':[c.model_dump() for c in self.candidates],
            'observations':[o.model_dump(mode='json') for o in self.observations],'brief':brief,'policy':POLICY})
        return report
