"""Bounded acoustic evidence, not invented song/scene semantics."""
from pathlib import Path
import hashlib
import json
import subprocess
import numpy as np
from scipy import signal, ndimage
from ffmpeg_runtime import ffmpeg_executable
from editing_core.provenance import content_sha256, object_sha256

POLICY = "audio-evidence-v1"
RATE = 16000
HOP = 800


def decode(path, start=0., duration=None, rate=RATE):
    command = [ffmpeg_executable(),"-v","error","-i",str(path),"-ss",str(start)]
    if duration is not None: command += ["-t",str(duration)]
    command += ["-vn","-ac","1","-ar",str(rate),"-f","f32le","-"]
    result = subprocess.run(command,capture_output=True,timeout=180)
    if result.returncode: raise ValueError(result.stderr.decode(errors="replace")[-1000:])
    return np.frombuffer(result.stdout,np.float32).copy()


def unit(values):
    lo, hi = np.percentile(values,[10,90])
    return np.clip((values-lo)/max(float(hi-lo),1e-8),0,1)


def analyze_samples(samples, rate=RATE):
    x = np.asarray(samples,dtype=float)
    if not len(x): raise ValueError("Audio contains no decodable samples")
    x = np.nan_to_num(x)
    hop = max(1, round(rate*.05)); size = max(hop, round(rate*.064))
    padded = np.pad(x,(0,max(0,size-len(x))))
    frequencies, times, spectrum = signal.stft(padded,rate,nperseg=size,noverlap=size-hop,boundary=None,padded=True)
    power = np.abs(spectrum)**2 + 1e-14
    frames = np.lib.stride_tricks.sliding_window_view(np.pad(x,(0,size)),size)[::hop][:len(times)]
    rms = np.sqrt(np.mean(frames**2,axis=1)+1e-14)
    energy_db = 20*np.log10(rms)
    logspec = np.log1p(np.abs(spectrum)*100)
    flux = np.r_[0,np.maximum(np.diff(logspec,axis=1),0).mean(axis=0)]
    smooth = ndimage.gaussian_filter1d(energy_db, max(1,.2/(hop/rate)))
    flatness = np.exp(np.log(power).mean(axis=0))/power.mean(axis=0)
    voiceband = power[(frequencies>200)&(frequencies<3500)].sum(axis=0)/power.sum(axis=0)
    rumble = power[frequencies<100].sum(axis=0)/power.sum(axis=0)
    # Timbre plus energy novelty compares observations on either side; no imposed
    # hook/build/drop pattern or universal bar/phrase length.
    bands = np.array([power[(frequencies>=a)&(frequencies<b)].mean(axis=0) for a,b in zip(np.geomspace(40,rate/2,17)[:-1],np.geomspace(40,rate/2,17)[1:])])
    features = np.log(bands+1e-14)
    features = (features-features.mean(axis=1,keepdims=True))/(features.std(axis=1,keepdims=True)+1e-6)
    window = max(2,round(.8/(hop/rate)))
    averaged = ndimage.uniform_filter1d(features,size=window,axis=1)
    novelty = np.linalg.norm(np.roll(averaged,-window,axis=1)-np.roll(averaged,window,axis=1),axis=0)/4
    novelty[:window] = novelty[-window:] = 0
    onset = np.maximum(flux-ndimage.median_filter(flux,size=11),0)
    peaks,_ = signal.find_peaks(onset,prominence=max(float(np.percentile(onset,70)),1e-5),distance=2)
    period, beat_confidence, beats = None, 0., []
    if len(peaks)>=5 and rms.max()>.001:
        differences = np.diff(peaks)*hop/rate
        typical = float(np.median(differences))
        autocorrelation = signal.correlate(onset,onset,mode="full",method="fft")[len(onset)-1:]
        ac_peaks,_ = signal.find_peaks(autocorrelation)
        candidates = [int(k) for k in ac_peaks if k>2 and k*hop/rate<=max(typical*4,1.)]
        if candidates:
            lag=max(candidates,key=lambda k:autocorrelation[k]/(1+abs(np.log((k*hop/rate)/max(typical,.05)))*.2))
            period=lag*hop/rate
            beat_confidence=float(np.clip(autocorrelation[lag]/max(autocorrelation[0],1e-8),0,1))
            if beat_confidence>=.12:
                # Track actual onset peaks around the pulse; don't fabricate a
                # complete grid when the source has no pulse evidence.
                phase=max(range(lag),key=lambda i:float(onset[i::lag].sum()))
                for prediction in np.arange(phase,len(onset),lag):
                    nearby=peaks[np.abs(peaks-prediction)<=max(1,lag*.25)]
                    if len(nearby): beats.append(float(nearby[np.argmax(onset[nearby])]*hop/rate))
    boundaries,_=signal.find_peaks(novelty,prominence=max(.25,float(np.std(novelty))*.8),distance=max(window,round((period or .5)*2*rate/hop)))
    boundaries=[0,*[int(k) for k in boundaries if window<k<len(times)-window],len(times)]
    sections=[]; signatures=[]
    global_lo,global_hi=np.percentile(smooth,[20,80])
    for start,end in zip(boundaries,boundaries[1:]):
        signature=features[:,start:end].mean(axis=1)
        match=next((i for i,previous in enumerate(signatures) if np.linalg.norm(signature-previous)/4<.65),None)
        if match is None: match=len(signatures); signatures.append(signature)
        level=float(np.mean(smooth[start:end])); slope=float(smooth[end-1]-smooth[start])
        label="intensifying" if slope>3 else "releasing" if slope<-3 else "sparse" if level<global_lo else "dense" if level>global_hi else "steady"
        sections.append({"start":start*hop/rate,"end":min(len(x)/rate,end*hop/rate),"energy_db":level,"change_db":slope,"character":label,"recurrence_group":f"section_{match+1}"})
    return {"policy":POLICY,"duration":len(x)/rate,"hop_seconds":hop/rate,
        "rms_db":float(20*np.log10(np.sqrt(np.mean(x*x)+1e-14))),"peak_db":float(20*np.log10(max(float(np.max(np.abs(x))),1e-7))),
        "clipped_fraction":float(np.mean(np.abs(x)>=.995)),"dynamic_range_db":float(np.percentile(energy_db,90)-np.percentile(energy_db,10)),
        "silent":bool(np.max(rms)<.0005),"times":(np.arange(len(times))*hop/rate).tolist(),
        "energy_db":energy_db.tolist(),"energy":unit(smooth).tolist(),"onset":unit(flux).tolist(),
        "flatness":flatness.tolist(),"voiceband":voiceband.tolist(),"rumble":rumble.tolist(),
        "beats":sorted(set(beats)),"pulse_seconds":period,"pulse_confidence":beat_confidence,
        "sections":sections,"limitations":["Structure labels are acoustic, not verse/chorus recognition","Voice-band activity is not verified speech, lyrics or vocal separation"]}


def analyze_file(path, cache_dir=None):
    digest=content_sha256(path)
    key=object_sha256({"content":digest,"policy":POLICY})
    cached=Path(cache_dir)/f"{key}.json" if cache_dir else None
    if cached and cached.is_file(): return json.loads(cached.read_text())
    result=analyze_samples(decode(path));result["content_sha256"]=digest
    if cached:
        from editing_core.provenance import save_manifest
        save_manifest(cached,result)
    return result


def window_evidence(analysis,start,end):
    times=np.asarray(analysis["times"])
    mask=(times>=start)&(times<end)
    if not mask.any(): return {"usable":False,"reason":"No audio observations"}
    db=np.asarray(analysis["energy_db"])[mask]
    flat=np.asarray(analysis["flatness"])[mask]
    band=np.asarray(analysis["voiceband"])[mask]
    rumble=float(np.mean(np.asarray(analysis["rumble"])[mask]))
    activity=float(np.mean(db>-50))
    modulation=float(np.percentile(db,90)-np.percentile(db,10))
    voice_candidate=float(np.clip(np.mean(band)*min(1,modulation/12)*(1-np.mean(flat)),0,1))
    usable=activity>.15 and analysis["clipped_fraction"]<.02 and rumble<.8
    return {"usable":usable,"activity":activity,"rms_db":float(np.mean(db)),"rumble":rumble,
        "voice_candidate":voice_candidate,"texture":float(np.mean(flat)),"modulation_db":modulation,
        "reason":"Audible source texture with recoverable headroom" if usable else "Silent, heavily clipped or wind-dominated source",
        "semantic_confidence":"acoustic_only"}
