"""Evidence -> editorial decisions -> typed EditPlan; never commits project state."""
from pathlib import Path
import math
import numpy as np
import cv2
from scipy.ndimage import gaussian_filter1d
from editing_core.actions import EditAction, EditPlan
from editing_core.adapters import legacy_state_to_timeline
from editing_core.engine import EditEngine
from editing_core.audio_models import AudioControls
from editing_core.timebase import seconds_to_us, frames_to_us, us_to_frames
from editing_core.provenance import object_sha256
from editing_core.media import resolve_canonical_media
from .analysis import analyze_file, window_evidence
from .assets import register_audio, LocalSemanticProvider, active_trend_context

POLICY="music-audio-intelligence-v1"


def visual_evidence(timeline, clip):
    path=resolve_canonical_media(timeline.media[clip.media_id].resolver_uri)
    cap=cv2.VideoCapture(path); frames=[]; faces=[]
    candidates=[Path(cv2.data.haarcascades)/"haarcascade_frontalface_default.xml",
        Path(__file__).resolve().parents[1]/"editing_knowledge_base/color_grading/models/haarcascade_frontalface_default.xml"]
    model=next((p for p in candidates if p.is_file()),None)
    detector=cv2.CascadeClassifier(str(model)) if model else None
    try:
        for second in np.linspace(clip.source_in_us/1e6,clip.source_out_us/1e6,6,endpoint=False):
            cap.set(cv2.CAP_PROP_POS_MSEC,float(second)*1000)
            ok,frame=cap.read()
            if not ok: continue
            height,width=frame.shape[:2]
            frame=cv2.resize(frame,(max(1,round(width*320/max(height,width))),max(1,round(height*320/max(height,width)))))
            gray=cv2.cvtColor(frame,cv2.COLOR_BGR2GRAY)
            frames.append(gray)
            faces.append(len(detector.detectMultiScale(gray,1.1,3,minSize=(18,18))) if detector is not None and not detector.empty() else 0)
    finally: cap.release()
    if len(frames)<2: return {"motion":0.,"faces":0.,"confidence":0.}
    # Pixel change is evidence of visual activity, not a claimed action detector.
    motion=float(np.median([np.abs(b.astype(float)-a).mean()/45 for a,b in zip(frames,frames[1:])]))
    return {"motion":min(1.,motion),"faces":float(np.mean(np.array(faces)>0)),"face_detection_available":detector is not None and not detector.empty(),"confidence":len(frames)/6}


def _sample(analysis,key,times):
    return np.interp(times,analysis["times"],analysis[key])


def choose_music_window(music, clips, visual, duration):
    if music["duration"]+1e-3<duration: raise ValueError("Music is shorter than this edit; supply a longer track or shorten the edit")
    # Compare whole candidate excerpts, not just the loudest isolated beat.
    candidates={0.,max(0.,music["duration"]-duration)}
    candidates.update(s["start"] for s in music["sections"] if s["start"]+duration<=music["duration"])
    candidates.update(t for t in music["beats"] if t+duration<=music["duration"])
    centers=np.array([(clip.timeline_start_us+clip.timeline_end_us)/2e6 for clip in clips])
    activity=np.array([visual[clip.item_id]["motion"] for clip in clips])
    scored=[]
    for start in sorted(candidates):
        energy=_sample(music,"energy",centers+start)
        corr=float(np.corrcoef(activity,energy)[0,1]) if np.std(activity)>.03 and np.std(energy)>.03 else 0.
        dynamics=float(np.std(_sample(music,"energy",np.linspace(start,start+duration,60))))
        end_distance=min(abs(start+duration-section["end"]) for section in music["sections"])
        starts_section=any(abs(start-section["start"])<.1 for section in music["sections"])
        score=.55*corr+.35*dynamics+.18*starts_section-.12*min(1,end_distance/max(duration*.2,.1))
        scored.append((score,start,corr))
    score,start,corr=max(scored,key=lambda item:(item[0],-item[1]))
    return start,{"start":start,"duration":duration,"visual_energy_correlation":corr,"score":score,"candidates":len(scored)}


def fade_points(source_start,source_end,lead,tail,speed=1):
    lead=max(1000,min(round(lead*speed*1e6), (source_end-source_start)//3))
    tail=max(1000,min(round(tail*speed*1e6), (source_end-source_start)//3))
    return [{"source_us":source_start,"gain":0},{"source_us":source_start+lead,"gain":1},
            {"source_us":source_end-tail,"gain":1},{"source_us":source_end,"gain":0}]


def compact_envelope(points, tolerance=.004):
    if len(points)<3: return points
    first,last=points[0],points[-1]
    times=np.array([p["source_us"] for p in points]);values=np.array([p["gain"] for p in points])
    line=np.interp(times,[times[0],times[-1]],[values[0],values[-1]])
    index=int(np.argmax(np.abs(values-line)))
    if abs(values[index]-line[index])<=tolerance: return [first,last]
    return compact_envelope(points[:index+1],tolerance)[:-1]+compact_envelope(points[index:],tolerance)


class AudioDirector:
    def __init__(self, provider=None, cache_dir="data/audio_analysis_cache"):
        self.provider=provider or LocalSemanticProvider();self.cache_dir=cache_dir

    def plan(self,state,music_uri,rights,*,energy=None,usage="production",trend_context=None,visual=None,transcripts=None,align_cuts=True,source_audio_policy="preserve"):
        if source_audio_policy not in ("preserve", "music_only"):
            raise ValueError("Unsupported source-audio policy")
        timeline=legacy_state_to_timeline(state); engine=EditEngine()
        clips=[item for item in timeline.track("video").items if item.enabled]
        report={"policy":POLICY,"status":"proposed","source_audio_policy":source_audio_policy,"music":{},"source_audio":[],"sound_design":[],"cut_decisions":[],"warnings":[],"trend":active_trend_context(trend_context)}
        protected=[item for track in timeline.tracks if track.kind=="audio" for item in track.items
                   if item.locked or (item.provenance.origin=="user" and
                       (item.audio or item.properties.get("role") in ("voice", "ambience")))]
        if any(track.locked or track.muted for track in timeline.tracks if track.kind=="audio") or protected:
            report.update(status="abstained",reason="Audio locks, muted tracks or manually edited audio protect the current soundtrack")
            return {"report":report,"plan":None}
        if not clips: raise ValueError("An editable video timeline is required")
        music_asset=register_audio(music_uri,rights)
        if usage=="production" and music_asset.audio_rights.status not in ("owned","licensed","user_supplied"):
            raise ValueError("Reference/development music requires internal_development usage")
        if music_asset.duration_us>600_000_000: raise ValueError("V1 music analysis supports tracks up to ten minutes")
        music=analyze_file(resolve_canonical_media(music_uri),self.cache_dir)
        if music["silent"]: return {"report":{**report,"status":"abstained","reason":"Selected music is silent"},"plan":None}
        visual=visual or {clip.item_id:visual_evidence(timeline,clip) for clip in clips}
        vigor=float(np.clip(energy if energy is not None else np.mean([v["motion"] for v in visual.values()]),0,1))
        duration=timeline.duration_us/1e6
        offset,selection=choose_music_window(music,clips,visual,duration)
        source={}
        for clip in clips:
            asset=timeline.media[clip.media_id]
            if asset.has_audio is False: continue
            if clip.media_id not in source:
                source[clip.media_id]=analyze_file(resolve_canonical_media(asset.resolver_uri),self.cache_dir)
        seed=object_sha256({"revision":state["revision"],"timeline":timeline.model_dump(mode="json"),"music":music["content_sha256"],"energy":vigor,"usage":usage,"policy":POLICY,"source_audio_policy":source_audio_policy,"trend":report["trend"]})[:16]
        actions=[]; work=timeline.model_copy(deep=True)
        def propose(kind,reason,**kwargs):
            metadata={"audio_policy":POLICY,"source_audio_policy":source_audio_policy,**kwargs.pop("metadata",{})}
            action=EditAction(action_id=f"audio_{seed}_{len(actions):03}",action_type=kind,origin="rule",reason=reason,
                confidence=.75,created_at=0,metadata=metadata,**kwargs)
            nonlocal work
            work=engine.apply_action(work,action);actions.append(action)
        # The planner may shorten cut tails to nearby evidenced pulses. It does not
        # move protected narrative/caption/composition timings just for beat sync.
        can_align=align_cuts and not work.track("video").locked and not any(c.locked for c in clips) and not work.track("caption").items and not work.track("overlay").items and not work.composition.layers
        if can_align and music["pulse_confidence"]>=.2 and vigor>.35:
            for clip in clips[:-1]:
                current=work.item(clip.item_id)[1];cut=current.timeline_end_us/1e6
                evidence=window_evidence(source[clip.media_id],clip.source_in_us/1e6,clip.source_out_us/1e6) if clip.media_id in source else {}
                if evidence.get("voice_candidate",0)>.7 or (transcripts or {}).get(clip.media_id):
                    report["cut_decisions"].append({"clip":clip.item_id,"decision":"keep","reason":"Protect possible speech/phrase"});continue
                maximum=(current.timeline_end_us-current.timeline_start_us)/1e6*(.04+.1*vigor)
                candidates=[beat-offset for beat in music["beats"] if cut-maximum<beat-offset<cut-.02]
                if not candidates: continue
                beat=max(candidates,key=lambda t:float(_sample(music,"onset",t+offset)))
                from fractions import Fraction
                point=frames_to_us(us_to_frames(seconds_to_us(beat),Fraction(work.fps_num,work.fps_den)),Fraction(work.fps_num,work.fps_den))
                if current.timeline_start_us<point<current.timeline_end_us:
                    propose("REMOVE_RANGE","Trim an unprotected shot tail to an evidenced musical pulse",interval={"start_us":point,"end_us":current.timeline_end_us},parameters={"ripple":True})
                    report["cut_decisions"].append({"clip":clip.item_id,"decision":"pulse_alignment","new_cut_us":point})
        duration=work.duration_us/1e6
        # Replace only unprotected source/legacy or prior automatic audio.
        for item in list(work.track("audio").items):
            propose("REMOVE_ITEM","Replace editable automatic/legacy soundtrack layer",target_ids=[item.item_id])
        target=-19+5*vigor;music_target=target-3
        music_gain=float(np.clip(music_target-music["rms_db"],-30,12))
        times=np.arange(0,duration+.05,.1);duck=np.ones(len(times));used=[]
        current_clips=list(work.track("video").items)
        for clip in current_clips:
            if source_audio_policy == "music_only":
                if work.media[clip.media_id].has_audio is not False:
                    report["source_audio"].append({"clip":clip.item_id,"decision":"omit","reason":"Explicit music-only source-audio policy"})
                continue
            if clip.media_id not in source: continue
            evidence=window_evidence(source[clip.media_id],clip.source_in_us/1e6,clip.source_out_us/1e6)
            decision={"clip":clip.item_id,"evidence":evidence}
            if not evidence.get("usable"):
                report["source_audio"].append({**decision,"decision":"omit"});continue
            center=(clip.timeline_start_us+clip.timeline_end_us)/2e6
            sparse=1-float(_sample(music,"energy",offset+center))
            face=visual.get(clip.item_id,{}).get("faces",0)
            confirmed=bool((transcripts or {}).get(clip.media_id))
            prominence=float(np.clip(.35*evidence["voice_candidate"]+.3*face+.35*sparse+.4*confirmed,0,1))
            foreground=prominence>.58 or confirmed
            # Tonal stage playback under another song is generally masking, not
            # ambience. Keep it only where live human/texture evidence motivates it.
            if not foreground and evidence["texture"]<.08 and face<.2:
                report["source_audio"].append({**decision,"decision":"omit","reason":"Tonal source competes with supplied music"});continue
            role="voice" if foreground else "ambience"
            source_target=music_target+(prominence*14-9 if foreground else -15+3*sparse)
            gain=float(np.clip(source_target-evidence["rms_db"],-36,9))
            speed=clip.speed_num/clip.speed_den
            length=(clip.timeline_end_us-clip.timeline_start_us)/1e6
            bridge=length*.12*(1-vigor*.6)*(1-evidence["rumble"])
            lead=min(bridge,clip.source_in_us/1e6/speed,clip.timeline_start_us/1e6)
            tail=min(bridge,(work.media[clip.media_id].duration_us-clip.source_out_us)/1e6/speed,duration-clip.timeline_end_us/1e6)
            start=clip.timeline_start_us-seconds_to_us(lead);end=clip.timeline_end_us+seconds_to_us(tail)
            source_start=clip.source_in_us-round(lead*speed*1e6);source_end=source_start+round((end-start)*speed)
            controls={"role":role,"gain_db":gain,"highpass_hz":70+150*evidence["rumble"],
                "envelope":fade_points(source_start,source_end,max(.008,lead),max(.012,tail),speed)}
            propose("ADD_AUDIO_ITEM","Preserve live source presence with available J/L handles" if lead or tail else "Preserve useful original audio",
                interval={"start_us":start,"end_us":end},parameters={"media":work.media[clip.media_id].model_dump(mode="json"),"source_in_us":source_start,"source_out_us":source_end,"speed_num":clip.speed_num,"speed_den":clip.speed_den,"audio":controls},metadata={"source_clip_id":clip.item_id,"source_audio_kind":"embedded"})
            decision.update(decision=role,prominence=prominence,gain_db=gain,lead_seconds=lead,tail_seconds=tail)
            report["source_audio"].append(decision)
            if foreground:
                active=(times>=start/1e6)&(times<=end/1e6)
                music_db=_sample(music,"energy_db",times+offset)+music_gain
                required=np.clip(10**((source_target-(3+4*evidence["voice_candidate"])-music_db)/20),.05,1)
                duck[active]=np.minimum(duck[active],required[active])
        # Smooth source-driven ducking rather than fixed attenuation per clip.
        duck=gaussian_filter1d(duck,sigma=max(1,(music.get("pulse_seconds") or .4)*.3/.1))
        minimum_duck_gain=float(duck.min())
        fade=min(duration*.06,(music.get("pulse_seconds") or .5)*.5)
        duck*=np.minimum(1,times/max(.015,fade)) * np.minimum(1,np.maximum(0,duration-times)/max(.03,fade*1.5))
        points=[{"source_us":seconds_to_us(offset+min(duration,float(t))),"gain":float(max(0,g))} for t,g in zip(times,duck)]
        points={point["source_us"]:point for point in points};points=sorted(points.values(),key=lambda p:p["source_us"])
        # Keep a bounded editable curve for long timelines.
        if len(points)>500:
            sampled=points[::math.ceil(len(points)/499)]
            points=sampled+([points[-1]] if sampled[-1]["source_us"]!=points[-1]["source_us"] else [])
        points[-1]["gain"]=0
        points=compact_envelope(points)
        propose("ADD_AUDIO_ITEM","Use the selected musical excerpt with source-driven ducking and a controlled ending",
            interval={"start_us":0,"end_us":work.duration_us},parameters={"media":music_asset.model_dump(mode="json"),"source_in_us":seconds_to_us(offset),"source_out_us":seconds_to_us(offset)+work.duration_us,
                "audio":{"role":"bgm","gain_db":music_gain,"envelope":points}})
        last_effect=-1e9
        pulse=music.get("pulse_seconds") or float(np.median([(c.timeline_end_us-c.timeline_start_us)/1e6 for c in current_clips]))/3
        for previous,clip in zip(current_clips,current_clips[1:]):
            cut=clip.timeline_start_us/1e6
            movement=visual.get(clip.item_id,{}).get("motion",0)
            jump=float(_sample(music,"energy",offset+cut+.25)-_sample(music,"energy",max(0,offset+cut-.25)))
            accent=float(_sample(music,"onset",offset+cut))
            occupied=any(s.get("decision")=="voice" and s["clip"] in (previous.item_id,clip.item_id) for s in report["source_audio"])
            benefit=.5*movement+.3*max(0,jump)+.2*accent + (report["trend"].get("novelty_preference",0) if report["trend"]["active"] else 0)
            cost=.48+(1-vigor)*.25+(.5 if occupied else 0)+max(0,1-(cut-last_effect)/max(pulse*6,.1))*.5
            event={"time":cut,"benefit":benefit,"cost":cost}
            if benefit<=cost:
                report["sound_design"].append({**event,"decision":"clean_cut","reason":"Music/live audio already motivates the transition, or effect value is too low"});continue
            need="short directional high energy air movement" if movement>.55 else "short low frequency musical impact"
            asset=self.provider.select(need,pulse*.45,usage,used)
            if not asset:
                report["sound_design"].append({**event,"decision":"clean_cut","reason":"No suitable cleared semantic asset"});continue
            media=asset["media"];length=min(media.duration_us/1e6,duration-cut)
            if length<=.01: continue
            sound=analyze_file(resolve_canonical_media(media.resolver_uri),self.cache_dir)
            gain=float(np.clip(music_target-8+benefit*4-sound["rms_db"],-40,3))
            propose("ADD_AUDIO_ITEM",need,interval={"start_us":seconds_to_us(cut),"end_us":seconds_to_us(cut+length)},
                parameters={"media":media.model_dump(mode="json"),"source_in_us":0,"source_out_us":seconds_to_us(length),"audio":{"role":"sfx","gain_db":gain,"envelope":fade_points(0,seconds_to_us(length),.003,min(.04,length*.15))}})
            used.append(media.resolver_uri);last_effect=cut
            report["sound_design"].append({**event,"decision":"accent","need":need,"asset":media.resolver_uri,"gain_db":gain})
        propose("SET_AUDIO_MIX","Balance the complete soundtrack with measured loudness and true-peak control",
            parameters={"usage":usage,"target_lufs":target,"true_peak_db":-1.5,"loudness_range":11,"normalize":True})
        report["music"]={**selection,"used_duration":duration,"pulse_confidence":music["pulse_confidence"],"pulse_seconds":music["pulse_seconds"],"sections":music["sections"],"source_sha256":music["content_sha256"],"minimum_duck_gain":minimum_duck_gain,"base_gain_db":music_gain}
        report["energy_intent"]=vigor;report["visual_evidence"]=visual
        report["warnings"]+=music["limitations"]+["No semantic speech/cheer/vocal separation model; acoustic candidates remain uncertain","Rights metadata records provider/user declarations, not independent license verification"]
        plan=EditPlan(plan_id=f"music_{seed}",expected_revision=state["revision"],actions=actions,origin="rule",summary="Music-aware editable soundtrack and protected pulse alignment",evidence=[report])
        checked=engine.validate(state,plan)
        if not checked["valid"]: raise ValueError(checked)
        return {"report":report,"plan":plan.model_dump(mode="json")}
