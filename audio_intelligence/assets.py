"""Provider-neutral semantic requests with explicit rights and content identity."""
from pathlib import Path
from datetime import datetime, timezone
import json
import re
import av
from editing_core.models import MediaAsset
from editing_core.audio_models import AudioRights
from editing_core.provenance import content_sha256


def register_audio(uri, rights=None):
    path=Path(uri)
    if path.is_absolute() or ".." in path.parts: raise ValueError("Import audio into a managed media directory first")
    from editing_core.media import resolve_canonical_media
    resolved=resolve_canonical_media(uri)
    with av.open(resolved) as container:
        if not container.streams.audio: raise ValueError("Selected asset has no audio")
        stream=container.streams.audio[0]
        duration=float(stream.duration*stream.time_base) if stream.duration else (container.duration or 0)/1e6
    if duration<=0: raise ValueError("Audio duration is unknown")
    digest=content_sha256(resolved)
    return MediaAsset(media_id=f"audio_{digest[:20]}",resolver_uri=path.as_posix(),original_name=path.name,
        fingerprint=digest,duration_us=round(duration*1e6),has_audio=True,probe_status="probed_valid",
        audio_rights=AudioRights.model_validate(rights or {}))


def concepts(text):
    words=set(re.findall(r"[a-z]+",text.lower()))
    groups={"air":{"swish","whoosh","air","aerodynamic"},"directional":{"directional","lateral","left","right"},
        "force":{"impact","heavy","aggressive","energy","concussive"},"soft":{"soft","subtle","delicate","gentle"},
        "contact":{"contact","tap","tactile","click"},"room":{"room","hall","interior"}}
    return words|{concept for concept,matches in groups.items() if matches&words}


class LocalSemanticProvider:
    def __init__(self, manifest="data/dev_sfx_library/manifest.json"):
        path=Path(manifest);self.root=path.parent
        self.entries=json.loads(path.read_text(encoding="utf-8"))["assets"] if path.is_file() else []

    def select(self, need, desired_duration, usage, used=()):
        requested=concepts(need); candidates=[]
        for entry in self.entries:
            if entry.get("is_development_only") and usage!="internal_development": continue
            # No ambient/crowd fabrications for a request for a transition.
            if entry.get("category") not in ("transition","festival","foley"): continue
            supplied=concepts(entry.get("semantic_description",""))
            shared=requested&supplied
            if len(shared)<2: continue
            duration=float(entry["duration_seconds"])
            score=len(shared)/max(1,len(requested))-.25*abs(duration-desired_duration)/max(duration,desired_duration,.01)
            uri=(self.root/entry["asset_path"]).as_posix()
            score-=sum(1 for previous in used if previous==uri)*.6
            candidates.append((score,uri,entry))
        if not candidates: return None
        score,uri,entry=sorted(candidates,key=lambda item:(-item[0],item[1]))[0]
        if score<.12: return None
        dev=entry.get("is_development_only",True)
        status="development_only" if dev else ("owned" if "Owned" in entry.get("license_status","") else "unknown")
        rights={"status":status,"source":entry.get("provenance",""),"scope":entry.get("license_status",""),"attribution":entry.get("source","")}
        return {"media":register_audio(uri,rights),"score":score,"description":entry.get("semantic_description",""),"need":need}


def active_trend_context(context, now=None):
    """Freshness is data, not a permanent editorial rule or invented live ranking."""
    if not context: return {"active":False,"reason":"No verified dated trend context supplied"}
    try:
        now=now or datetime.now(timezone.utc)
        observed=datetime.fromisoformat(context["observed_at"].replace("Z","+00:00"))
        expires=datetime.fromisoformat(context["expires_at"].replace("Z","+00:00"))
        valid=observed<=now<expires and context.get("source_url","").startswith("https://")
        if not valid: return {"active":False,"reason":"Trend evidence is expired, future-dated or unsourced"}
        return {"active":True,"source_url":context["source_url"],"observed_at":context["observed_at"],
                "expires_at":context["expires_at"],"novelty_preference":min(.15,max(0,float(context.get("novelty_preference",0))))}
    except (ValueError,KeyError,TypeError): return {"active":False,"reason":"Invalid trend evidence"}
