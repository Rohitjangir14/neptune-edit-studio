"""Project State & Version Control Manager for AI Video Editor Studio.
Manages:
- Unified Project JSON (Video, Subtitles, Visuals/B-Rolls, Audio/BGM, Heading)
- In-memory & disk-persisted Undo/Redo History Stack (up to 50 revisions)
- Revision snapshots with human-readable edit descriptions
"""
import os
import sys
import json
import time
import copy
import shutil
import threading
import uuid
import hashlib
from contextlib import contextmanager

sys.stdout.reconfigure(encoding='utf-8')

PROJECTS_DIR = "projects"
DEFAULT_PROJECT_FILE = os.path.join(PROJECTS_DIR, "default_project.json")
HISTORY_FILE = os.path.join(PROJECTS_DIR, "history.json")

class StaleRevisionError(ValueError):
    """Raised when an update specifies an expected revision that does not match current state."""
    pass

class PersistenceError(OSError):
    """A storage failure with an explicit, observable commit outcome."""
    def __init__(self, message, *, committed=False, revision=None, operation_id=None):
        super().__init__(message)
        self.committed = committed
        self.revision = revision
        self.operation_id = operation_id
        self.code = 'recovery_required' if committed else 'persistence_failed'

class RecoveryRequiredError(PersistenceError):
    def __init__(self, message, *, recovery_candidate=None):
        super().__init__(message)
        self.code = 'recovery_required'
        self.recovery_candidate = recovery_candidate

def _atomic_json_write(filepath: str, data: dict, backup: bool = True):
    """
    Durably and atomically writes JSON data to filepath using a temporary file
    in the destination directory, flushes and fsyncs, and optionally creates/refreshes
    a last-known-good recovery copy.
    """
    dirname = os.path.dirname(filepath) or "."
    os.makedirs(dirname, exist_ok=True)
    tmp_path = os.path.join(dirname, f".tmp_{uuid.uuid4().hex}.json")
    try:
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, allow_nan=False)
            f.flush()
            os.fsync(f.fileno())

        # Retry loop for Windows file locking / filesystem sync
        for attempt in range(5):
            try:
                os.replace(tmp_path, filepath)
                break
            except OSError:
                if attempt == 4:
                    raise
                time.sleep(0.01 * (attempt + 1))

        # On POSIX also persist the directory entry. Windows has no portable
        # directory fsync; the contract covers process interruption, not hardware
        # power-loss or remote OneDrive sync completion.
        if os.name != 'nt':
            fd = os.open(dirname, os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        if backup:
            _atomic_json_write(filepath + '.last_good', data, backup=False)
    finally:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass


def _content(state):
    value = copy.deepcopy(state)
    value.pop('revision', None)
    value.pop('last_modified', None)
    if isinstance(value.get('canonical_timeline'), dict):
        value['canonical_timeline'].pop('project_revision', None)
    return value


def _record_hash(record):
    return hashlib.sha256(json.dumps({k:v for k,v in record.items() if k != 'sha256'},
                                    sort_keys=True, separators=(',', ':'), allow_nan=False).encode('utf8')).hexdigest()


@contextmanager
def _filesystem_lock(path):
    """Serialize cooperating managers/processes without installing dependencies."""
    try:
        stream = open(path, 'a+b')
    except OSError as exc:
        raise RecoveryRequiredError('Project writer lock is unavailable: ' + str(exc)) from exc
    with stream:
        stream.seek(0, os.SEEK_END)
        if stream.tell() == 0:
            stream.write(b'0'); stream.flush()
        stream.seek(0)
        if os.name == 'nt':
            import msvcrt
            for attempt in range(100):
                try:
                    msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    if attempt == 99:
                        raise PersistenceError('Project storage is busy; retry after the current operation finishes')
                    time.sleep(.02)
            try:
                yield
            finally:
                stream.seek(0); msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def _safe_float(val, default):
    try:
        return float(val)
    except (ValueError, TypeError):
        return default

def _safe_int(val, default):
    try:
        return int(val)
    except (ValueError, TypeError):
        return default

def sanitize_state(state: dict) -> dict:
    """Validates and sanitizes a project state dictionary, ensuring all required
    sections exist, types are correct, and timestamps are sane."""
    if not isinstance(state, dict):
        raise ValueError("Project state must be a dictionary")
        
    clean = copy.deepcopy(state)
    
    # 1. Video
    if "video" not in clean or not isinstance(clean["video"], dict):
        clean["video"] = {}
    v = clean["video"]
    v["source_file"] = str(v.get("source_file") or "uploads/0830(1)_with_heading.mp4")
    if "original_name" in v and v["original_name"] is not None:
        v["original_name"] = str(v["original_name"])
    v["width"] = _safe_int(v.get("width"), 1080)
    v["height"] = _safe_int(v.get("height"), 1920)
    v["fps"] = _safe_float(v.get("fps"), 30.0)
    v["duration"] = max(0.1, _safe_float(v.get("duration"), 109.33))
    
    # 2. Heading
    if "heading" not in clean or not isinstance(clean["heading"], dict):
        clean["heading"] = {}
    h = clean["heading"]
    # An absent/empty heading is not permission to insert the starter project's
    # demo text. Explicit legacy headings retain their previous enabled default.
    h["enabled"] = bool(h.get("enabled", bool(h.get("title") or h.get("subtitle"))))
    h["title"] = str(h.get("title") or "")
    h["subtitle"] = str(h.get("subtitle") or "")
    h["top_offset"] = _safe_int(h.get("top_offset"), 120)
    h["title_color"] = str(h.get("title_color") or "#B40028")
    h["pill_bg"] = str(h.get("pill_bg") or "#FFDCE6EB")
    
    # 3. Audio
    if "audio" not in clean or not isinstance(clean["audio"], dict):
        clean["audio"] = {}
    a = clean["audio"]
    a["voice_volume"] = max(0.0, min(2.0, _safe_float(a.get("voice_volume"), 1.0)))
    a["bgm_file"] = str(a.get("bgm_file") or "background music/leberch-background-581369.mp3")
    a["bgm_volume"] = max(0.0, min(2.0, _safe_float(a.get("bgm_volume"), 0.45)))
    a["bgm_loop"] = bool(a.get("bgm_loop", True))
    a["fade_in"] = max(0.0, _safe_float(a.get("fade_in"), 0.5))
    a["fade_out"] = max(0.0, _safe_float(a.get("fade_out"), 1.8))
    a["bgm_start_offset"] = max(0.0, _safe_float(a.get("bgm_start_offset"), 0.0))
    
    # 4. Global Subtitle Style
    if "global_subtitle_style" not in clean or not isinstance(clean["global_subtitle_style"], dict):
        clean["global_subtitle_style"] = {}
    gss = clean["global_subtitle_style"]
    gss["font_family"] = str(gss.get("font_family") or "Georgia")
    gss["font_size"] = _safe_int(gss.get("font_size"), 95)
    gss["bold"] = bool(gss.get("bold", False))
    gss["italic"] = bool(gss.get("italic", True))
    gss["underline"] = bool(gss.get("underline", False))
    gss["text_color"] = str(gss.get("text_color") or "#FFFFFF")
    gss["position_y"] = _safe_int(gss.get("position_y"), 1050)
    gss["align"] = str(gss.get("align") or "center")
    
    # 5. Subtitles
    raw_subs = clean.get("subtitles")
    if not isinstance(raw_subs, list):
        clean["subtitles"] = []
    else:
        valid_subs = []
        seen_ids = set()
        for idx, sub in enumerate(raw_subs):
            if not isinstance(sub, dict):
                continue
            sub_id = str(sub.get("id") or f"sub_{idx}")
            while sub_id in seen_ids:
                sub_id = f"{sub_id}_dup"
            seen_ids.add(sub_id)
            
            start = round(_safe_float(sub.get("start"), 0.0), 6)
            end = round(_safe_float(sub.get("end"), start + 1.0), 6)
                
            if end <= start:
                end = round(start + 0.5, 6)
                
            text = str(sub.get("text") or "").strip()
            style = sub.get("style", {}) if isinstance(sub.get("style"), dict) else {}
            words = sub.get("words", []) if isinstance(sub.get("words"), list) else []
            
            valid_subs.append({
                "id": sub_id,
                "start": start,
                "end": end,
                "text": text,
                "words": words,
                "style": style
            })
        valid_subs.sort(key=lambda x: x["start"])
        clean["subtitles"] = valid_subs
        
    # 6. Overlays
    raw_ovs = clean.get("overlays")
    if not isinstance(raw_ovs, list):
        clean["overlays"] = []
    else:
        valid_ovs = []
        seen_ov_ids = set()
        for idx, ov in enumerate(raw_ovs):
            if not isinstance(ov, dict):
                continue
            ov_id = str(ov.get("id") or f"ov_{idx}")
            while ov_id in seen_ov_ids:
                ov_id = f"{ov_id}_dup"
            seen_ov_ids.add(ov_id)
            
            start = round(_safe_float(ov.get("start"), 0.0), 6)
            end = round(_safe_float(ov.get("end"), start + 2.0), 6)
                
            if end <= start:
                end = round(start + 1.0, 6)
                
            valid_ovs.append({
                "id": ov_id,
                "name": str(ov.get("name") or "Visual B-Roll"),
                "word": str(ov.get("word") or ""),
                "start": start,
                "end": end,
                "file": str(ov.get("file") or ""),
                "type": str(ov.get("type") or "image"),
                "motion": str(ov.get("motion") or "ken_burns"),
                "color": str(ov.get("color") or "#F7ACCA")
            })
        valid_ovs.sort(key=lambda x: x["start"])
        clean["overlays"] = valid_ovs

    # 7. Color Grading
    if "color_grading" not in clean or not isinstance(clean["color_grading"], dict):
        clean["color_grading"] = {
            "enabled": False,
            "preset": "none",
            "input_profile": "auto",
            "output_profile": "sdr_rec709",
            "auto_correct": False,
            "auto_strength": 1.0,
            "exposure": 0.0,
            "temperature": 0.0,
            "tint": 0.0,
            "contrast": 1.0,
            "highlights": 0.0,
            "shadows": 0.0,
            "whites": 0.0,
            "blacks": 0.0,
            "saturation": 1.0,
            "vibrance": 0.0,
            "look_strength": 1.0,
            "skin_protection": True,
            "gamma": 1.0,
            "input_black": 0.0,
            "input_white": 1.0,
            "vignette": 0.0
        }
    else:
        cg = clean["color_grading"]
        cg["enabled"] = bool(cg.get("enabled", False))
        cg["preset"] = str(cg.get("preset") or "none")
        cg["input_profile"] = str(cg.get("input_profile") or "auto")
        cg["output_profile"] = str(cg.get("output_profile") or "sdr_rec709")
        cg["auto_correct"] = bool(cg.get("auto_correct", False))
        cg["auto_strength"] = max(0.0, min(1.0, _safe_float(cg.get("auto_strength"), 1.0)))
        cg["exposure"] = max(-4.0, min(4.0, _safe_float(cg.get("exposure"), 0.0)))
        cg["temperature"] = max(-100.0, min(100.0, _safe_float(cg.get("temperature"), 0.0)))
        cg["tint"] = max(-100.0, min(100.0, _safe_float(cg.get("tint"), 0.0)))
        cg["contrast"] = max(0.1, min(3.0, _safe_float(cg.get("contrast"), 1.0)))
        cg["highlights"] = max(-100.0, min(100.0, _safe_float(cg.get("highlights"), 0.0)))
        cg["shadows"] = max(-100.0, min(100.0, _safe_float(cg.get("shadows"), 0.0)))
        cg["whites"] = max(-100.0, min(100.0, _safe_float(cg.get("whites"), 0.0)))
        cg["blacks"] = max(-100.0, min(100.0, _safe_float(cg.get("blacks"), 0.0)))
        cg["saturation"] = max(0.0, min(3.0, _safe_float(cg.get("saturation"), 1.0)))
        cg["vibrance"] = max(-1.0, min(1.0, _safe_float(cg.get("vibrance"), 0.0)))
        cg["look_strength"] = max(0.0, min(1.0, _safe_float(cg.get("look_strength"), 1.0)))
        cg["skin_protection"] = bool(cg.get("skin_protection", True))
        cg["gamma"] = max(0.1, min(3.0, _safe_float(cg.get("gamma"), 1.0)))
        cg["input_black"] = max(0.0, min(0.49, _safe_float(cg.get("input_black"), 0.0)))
        cg["input_white"] = max(0.50, min(1.0, _safe_float(cg.get("input_white"), 1.0)))
        cg["vignette"] = max(0.0, min(1.0, _safe_float(cg.get("vignette"), 0.0)))
        
    clean["version"] = str(clean.get("version") or "2.0.0")
    clean["revision"] = max(1, _safe_int(clean.get("revision"), 1))
    if isinstance(clean.get("canonical_timeline"), dict):
        clean["canonical_timeline"]["project_revision"] = clean["revision"]
    clean["project_name"] = str(clean.get("project_name") or "Aura Project")
    clean["last_modified"] = time.time()
    return clean

class ProjectManager:
    def __init__(self, project_path=DEFAULT_PROJECT_FILE, history_path=None):
        self.project_path = os.path.abspath(project_path)
        if history_path is not None:
            self.history_path = os.path.abspath(history_path)
        else:
            # If custom project_path was supplied, put history alongside it
            if os.path.abspath(project_path) != os.path.abspath(DEFAULT_PROJECT_FILE):
                self.history_path = os.path.abspath(os.path.join(os.path.dirname(self.project_path), "history.json"))
            else:
                self.history_path = os.path.abspath(HISTORY_FILE)

        self.lock = threading.RLock()
        self.commit_path = self.project_path + '.commit.json'
        self.storage_lock_path = self.project_path + '.writer.lock'
        self.commit_record = None
        self.storage_stamp = None
        self.recovery_error = None
        self.recovery_candidate = None
        self.recovery_message = None
        self.current_state = None
        self.history_stack = [] # list of snapshots
        self.history_index = -1
        self.max_history = 50
        
        try:
            os.makedirs(os.path.dirname(self.project_path) or PROJECTS_DIR, exist_ok=True)
            os.makedirs(os.path.dirname(self.history_path) or PROJECTS_DIR, exist_ok=True)
            with self.lock, _filesystem_lock(self.storage_lock_path):
                self.load_or_create_default()
        except OSError as exc:
            # Keep the HTTP application available to report the problem.
            # No synthetic project or history replaces damaged user data.
            self.recovery_error = str(exc)
            self.recovery_candidate = getattr(exc, 'recovery_candidate', None)

    def get_default_state(self):
        """Construct initial state based on current workspace assets."""
        # Load transcript if available
        subtitles = []
        if os.path.exists("temp_0830_transcription.json"):
            try:
                with open("temp_0830_transcription.json", "r", encoding="utf-8") as f:
                    data = json.load(f)
                    words = data.get("words", [])
                    # Group into phrases of 3-4 words for editable subtitle blocks
                    chunk_size = 3
                    for i in range(0, len(words), chunk_size):
                        chunk = words[i:i+chunk_size]
                        if not chunk:
                            continue
                        subtitles.append({
                            "id": f"sub_{i//chunk_size}",
                            "start": chunk[0]["start"],
                            "end": chunk[-1]["end"],
                            "text": " ".join([w["word"] for w in chunk]),
                            "words": chunk,
                            "style": {
                                "bold": False,
                                "italic": True if (chunk[0]["start"] >= 77.0 and chunk[-1]["end"] <= 85.0) else False,
                                "underline": False,
                                "font_family": "Georgia",
                                "font_size": 95,
                                "text_color": "#FFFFFF",
                                "highlight_color": "#EB0F6E",
                                "active_badge": False,
                                "position_y": 1050,
                                "align": "center"
                            }
                        })
            except Exception as e:
                print(f"Error loading transcript: {e}")

        # If no transcript found, provide standard fallback
        if not subtitles:
            subtitles = [
                {
                    "id": "sub_pink_1",
                    "start": 77.00,
                    "end": 78.40,
                    "text": "Content feel karawa",
                    "style": {
                        "bold": False,
                        "italic": True,
                        "font_family": "Georgia",
                        "font_size": 105,
                        "text_color": "#FFFFFF",
                        "position_y": 1050,
                        "align": "center"
                    }
                },
                {
                    "id": "sub_pink_2",
                    "start": 78.40,
                    "end": 79.80,
                    "text": "Sakte hai Shukra",
                    "style": {
                        "bold": False,
                        "italic": True,
                        "font_family": "Georgia",
                        "font_size": 105,
                        "text_color": "#FFFFFF",
                        "position_y": 1050,
                        "align": "center"
                    }
                },
                {
                    "id": "sub_pink_3",
                    "start": 79.80,
                    "end": 81.30,
                    "text": "Aapko sirf love,",
                    "style": {
                        "bold": False,
                        "italic": True,
                        "font_family": "Georgia",
                        "font_size": 105,
                        "text_color": "#FFFFFF",
                        "position_y": 1050,
                        "align": "center"
                    }
                },
                {
                    "id": "sub_pink_4",
                    "start": 81.30,
                    "end": 83.10,
                    "text": "Beauty aur pleasures",
                    "style": {
                        "bold": False,
                        "italic": True,
                        "font_family": "Georgia",
                        "font_size": 105,
                        "text_color": "#FFFFFF",
                        "position_y": 1050,
                        "align": "center"
                    }
                },
                {
                    "id": "sub_pink_5",
                    "start": 83.10,
                    "end": 85.00,
                    "text": "Nahi dene aaya",
                    "style": {
                        "bold": False,
                        "italic": True,
                        "font_family": "Georgia",
                        "font_size": 105,
                        "text_color": "#FFFFFF",
                        "position_y": 1050,
                        "align": "center"
                    }
                }
            ]

        # Load Visual Overlays
        overlays = [
            {"id": "ov_0", "name": "Diplomatic Leader", "word": "diplomatic person", "start": 8.00, "end": 9.30, "file": "diplomatic_leader.jpg", "type": "image", "motion": "ken_burns"},
            {"id": "ov_1", "name": "Artistic Painter", "word": "artistic", "start": 10.58, "end": 12.35, "file": "acc_03a_artistic_image.jpg", "type": "image", "motion": "ken_burns"},
            {"id": "ov_2", "name": "Charming Portrait", "word": "charming", "start": 12.40, "end": 13.08, "file": "acc_03b_charming_image.jpg", "type": "image", "motion": "ken_burns"},
            {"id": "ov_3", "name": "Romantic Wedding", "word": "romantic", "start": 13.08, "end": 14.30, "file": "acc_03c_romantic_image.jpg", "type": "image", "motion": "ken_burns"},
            {"id": "ov_4", "name": "Refined Taste", "word": "refined", "start": 18.20, "end": 19.30, "file": "broll_04_refined_image.jpg", "type": "image", "motion": "ken_burns"},
            {"id": "ov_5", "name": "Delicious Food", "word": "food", "start": 21.16, "end": 22.40, "file": "acc_05a_food_image.jpg", "type": "image", "motion": "ken_burns"},
            {"id": "ov_6", "name": "Art Gallery", "word": "art", "start": 22.45, "end": 23.30, "file": "acc_05b_art_image.jpg", "type": "image", "motion": "ken_burns"},
            {"id": "ov_7", "name": "Romantic Couple", "word": "relationships", "start": 23.35, "end": 24.40, "file": "acc_05c_relationships_image.jpg", "type": "image", "motion": "ken_burns"},
            {"id": "ov_8", "name": "Luxury Lifestyle", "word": "lifestyle", "start": 24.50, "end": 25.80, "file": "acc_05d_lifestyle_image.jpg", "type": "image", "motion": "ken_burns"},
            {"id": "ov_9", "name": "Keen Observers", "word": "keen observers", "start": 28.20, "end": 30.10, "file": "broll_08_keen_observers_image.jpg", "type": "image", "motion": "ken_burns"},
            {"id": "ov_10", "name": "Patterns & Symmetry", "word": "patterns", "start": 34.80, "end": 36.20, "file": "patterns.jpg", "type": "image", "motion": "ken_burns"},
            {"id": "ov_11", "name": "Celebration & Fame", "word": "acknowledgement", "start": 42.70, "end": 44.60, "file": "broll_14_celebration_image.jpg", "type": "image", "motion": "ken_burns"},
            {"id": "ov_12", "name": "Luxury & Pleasures", "word": "luxury", "start": 53.48, "end": 55.00, "file": "broll_09_luxury_pleasures_image.jpg", "type": "image", "motion": "ken_burns"},
            {"id": "ov_13", "name": "Inner Peace", "word": "inner satisfaction", "start": 60.50, "end": 62.00, "file": "broll_10_inner_peace_image.jpg", "type": "image", "motion": "ken_burns"},
            {"id": "ov_14", "name": "Cosmic Depth", "word": "desire", "start": 62.80, "end": 64.20, "file": "broll_13_depth_universe_image.jpg", "type": "image", "motion": "ken_burns"},
            {"id": "ov_pink", "name": "Pink Aesthetic Background", "word": "Pink Segment", "start": 77.00, "end": 85.00, "type": "solid_color", "color": "#F7ACCA", "motion": "none"},
            {"id": "ov_18", "name": "Cosmic Depth Part 2", "word": "depth", "start": 86.50, "end": 88.00, "file": "cosmic_depth.jpg", "type": "image", "motion": "ken_burns"},
            {"id": "ov_19", "name": "Worldly Celebration", "word": "enjoy / celebration", "start": 98.50, "end": 101.50, "file": "worldly_celebration.jpg", "type": "image", "motion": "ken_burns"},
            {"id": "ov_20", "name": "Chained Slave", "word": "slave", "start": 103.50, "end": 104.80, "file": "slave.jpg", "type": "image", "motion": "ken_burns"}
        ]

        return {
            "version": "2.0.0",
            "project_name": "Atmakaraka Venus Episode 2",
            "last_modified": time.time(),
            "video": {
                "source_file": "uploads/0830(1)_with_heading.mp4",
                "width": 1080,
                "height": 1920,
                "fps": 30.0,
                "duration": 109.33
            },
            "heading": {
                "enabled": True,
                "title": "Atmakaraka Series",
                "subtitle": "EPISODE 2 - VENUS",
                "top_offset": 120,
                "title_color": "#B40028",
                "pill_bg": "#FFDCE6EB"
            },
            "audio": {
                "voice_volume": 1.0,
                "bgm_file": "background music/leberch-background-581369.mp3",
                "bgm_volume": 0.45,
                "bgm_loop": True,
                "fade_in": 0.5,
                "fade_out": 1.8
            },
            "global_subtitle_style": {
                "font_family": "Georgia",
                "font_size": 95,
                "bold": False,
                "italic": True,
                "underline": False,
                "text_color": "#FFFFFF",
                "position_y": 1050,
                "align": "center"
            },
            "subtitles": subtitles,
            "overlays": overlays
        }

    @staticmethod
    def _read_json(path):
        with open(path, encoding='utf8') as stream:
            return json.load(stream, parse_constant=lambda v: (_ for _ in ()).throw(ValueError('Nonfinite JSON')))

    @staticmethod
    def _validate_history(data):
        if not isinstance(data, dict) or not isinstance(data.get('history'), list) or not data['history']:
            raise ValueError('Missing history snapshots')
        index = data.get('current_index')
        if type(index) is not int or not 0 <= index < len(data['history']):
            raise ValueError('Invalid selected history index')
        for item in data['history']:
            if not isinstance(item, dict) or not isinstance(item.get('state'), dict):
                raise ValueError('Damaged history snapshot; indices cannot be shifted')
            if type(item['state'].get('revision', 1)) is not int or item['state'].get('revision', 1) < 1:
                raise ValueError('Invalid snapshot revision')
        return data

    @classmethod
    def _validate_record(cls, record):
        if not isinstance(record, dict) or record.get('format') != 'neptune-project-commit-1':
            raise ValueError('Unsupported project commit record')
        if record.get('sha256') != _record_hash(record):
            raise ValueError('Project commit checksum mismatch')
        project = record.get('project')
        if not isinstance(project, dict) or type(project.get('revision')) is not int or project['revision'] < 1:
            raise ValueError('Invalid committed project revision')
        timeline = project.get('canonical_timeline')
        if isinstance(timeline, dict) and timeline.get('project_revision') != project['revision']:
            raise ValueError('Canonical/project revisions disagree')
        history = cls._validate_history(record.get('history'))
        if project['revision'] < max(item['state'].get('revision', 1) for item in history['history']):
            raise ValueError('Live revision is older than committed history')
        if _content(history['history'][history['current_index']]['state']) != _content(project):
            raise ValueError('Selected history and committed project disagree')
        if not isinstance(record.get('commit_id'), str) or not isinstance(record.get('receipts', []), list):
            raise ValueError('Invalid commit identity')
        receipts = record.get('receipts', [])
        if len(receipts) > 100:
            raise ValueError('Invalid receipt window')
        identities = set(); last_revision = 0
        for receipt in receipts:
            if (not isinstance(receipt, dict) or not isinstance(receipt.get('operation_id'), str)
                or not receipt['operation_id'] or receipt['operation_id'] in identities
                or type(receipt.get('revision')) is not int or not last_revision < receipt['revision'] <= project['revision']):
                raise ValueError('Invalid committed operation receipt')
            identities.add(receipt['operation_id']); last_revision = receipt['revision']
        return record

    def _publish_locked(self, record):
        self.commit_record = copy.deepcopy(record)
        self.current_state = copy.deepcopy(record['project'])
        self.history_stack = copy.deepcopy(record['history']['history'])
        self.history_index = record['history']['current_index']

    def _storage_stamp(self):
        result = []
        for path in (self.commit_path, self.commit_path + '.last_good', self.project_path,
                     self.history_path, self.project_path + '.last_good', self.history_path + '.last_good'):
            try:
                stat = os.stat(path); result.append((stat.st_mtime_ns, stat.st_size))
            except FileNotFoundError:
                result.append(None)
            except OSError as exc:
                raise RecoveryRequiredError('Project storage metadata is temporarily unavailable: ' + str(exc)) from exc
        return tuple(result)

    def _preserve_damaged(self, path):
        if os.path.isfile(path):
            target = path + '.corrupt.' + uuid.uuid4().hex
            # Preserve bytes before replacing a damaged or interrupted mirror.
            with open(path, 'rb') as source, open(target, 'xb') as destination:
                shutil.copyfileobj(source, destination)
                destination.flush(); os.fsync(destination.fileno())

    def _materialize_locked(self, record):
        values = [(self.commit_path + '.last_good', record),
                  (self.project_path, record['project']), (self.history_path, record['history']),
                  (self.project_path + '.last_good', record['project']),
                  (self.history_path + '.last_good', record['history'])]
        for path, data in values:
            try:
                existing = self._read_json(path)
                if existing == data:
                    continue
                if path == self.commit_path + '.last_good':
                    self._validate_record(existing)
                elif path in (self.history_path, self.history_path + '.last_good'):
                    self._validate_history(existing)
                elif not isinstance(existing, dict) or type(existing.get('revision')) is not int:
                    raise ValueError('Damaged project mirror')
            except FileNotFoundError:
                pass
            except (ValueError, TypeError):
                self._preserve_damaged(path)
            _atomic_json_write(path, data, backup=False)
        self.storage_stamp = self._storage_stamp()

    def _check_external_locked(self, record):
        # A previous-version writer does not participate in our lock. Its newer
        # work must never be silently shadowed by a consistency sidecar.
        known = [record]
        try:
            known.append(self._validate_record(self._read_json(self.commit_path + '.previous')))
        except (FileNotFoundError, ValueError, TypeError):
            pass
        except OSError as exc:
            raise RecoveryRequiredError('Prior commit record is temporarily unavailable: ' + str(exc)) from exc
        for path in (self.project_path, self.project_path + '.last_good'):
            try:
                state = self._read_json(path)
            except (FileNotFoundError, ValueError, TypeError):
                continue
            if isinstance(state, dict):
                revision = state.get('revision', 1)
                if type(revision) is not int:
                    raise RecoveryRequiredError('Invalid external project revision')
                if not any(state == generation['project'] for generation in known):
                    raise RecoveryRequiredError('Project files contain different or newer edits than the commit record; preserve both versions and reconcile explicitly', recovery_candidate=state)
        try:
            history = self._read_json(self.history_path)
            self._validate_history(history)
        except (FileNotFoundError, ValueError, TypeError):
            return
        if not any(history == generation['history'] for generation in known):
            raise RecoveryRequiredError('History contains edits outside the known committed generations; recovery requires reconciliation', recovery_candidate=history['history'][history['current_index']]['state'])

    def _refresh_locked(self):
        if self.commit_record is not None and not self.recovery_error and self.storage_stamp == self._storage_stamp():
            return
        if not os.path.exists(self.commit_path):
            if self.commit_record is not None:
                raise RecoveryRequiredError('Committed project record disappeared; reopen to inspect recovery copies')
            return
        try:
            record = self._validate_record(self._read_json(self.commit_path))
            if self.commit_record is not None and record['commit_id'] == self.commit_record['commit_id'] and record['sha256'] != self.commit_record['sha256']:
                raise RecoveryRequiredError('An immutable commit identity was changed; recovery requires reconciliation', recovery_candidate=record['project'])
            self._check_external_locked(record)
            if self.commit_record is None or record['sha256'] != self.commit_record['sha256']:
                self._publish_locked(record)
            self._materialize_locked(record)
            self.recovery_error = None
        except RecoveryRequiredError:
            raise
        except (OSError, ValueError, TypeError) as exc:
            raise RecoveryRequiredError('Cannot validate or synchronize committed project: ' + str(exc)) from exc

    def load_or_create_default(self):
        if os.path.exists(self.commit_path) or os.path.exists(self.commit_path + '.last_good'):
            try:
                record = self._validate_record(self._read_json(self.commit_path))
            except (FileNotFoundError, ValueError, TypeError) as exc:
                try:
                    record = self._validate_record(self._read_json(self.commit_path + '.last_good'))
                    self._check_external_locked(record)
                except (OSError, ValueError, TypeError) as backup_exc:
                    raise RecoveryRequiredError('Committed record is unavailable or damaged; no safe matching recovery copy: ' + str(backup_exc)) from exc
                self._preserve_damaged(self.commit_path)
                _atomic_json_write(self.commit_path, record, backup=False)
                self.recovery_message = 'Recovered validated committed record from its recovery copy'
            except OSError as exc:
                raise RecoveryRequiredError('Committed record is temporarily unavailable; no older state selected: ' + str(exc)) from exc
            self._check_external_locked(record)
            self._publish_locked(record)
            try:
                self._materialize_locked(record)
            except OSError as exc:
                self.recovery_error = 'Committed edit is safe; compatibility files require repair: ' + str(exc)
            return

        # Previous-version files remain readable. Do not migrate or rewrite them
        # just by opening a healthy project.
        history = None
        history_exists = any(os.path.exists(p) for p in (self.history_path, self.history_path + '.last_good'))
        for path in (self.history_path, self.history_path + '.last_good'):
            try:
                history = self._validate_history(self._read_json(path))
                break
            except (FileNotFoundError, ValueError, TypeError):
                continue
            except OSError as exc:
                raise RecoveryRequiredError('History is temporarily unavailable: ' + str(exc)) from exc
        if history_exists and history is None:
            raise RecoveryRequiredError('History is damaged; existing snapshots were preserved')
        project = None
        project_exists = any(os.path.exists(p) for p in (self.project_path, self.project_path + '.last_good'))
        for path in (self.project_path, self.project_path + '.last_good'):
            try:
                raw = self._read_json(path)
                if not isinstance(raw, dict):
                    raise ValueError('Project must be an object')
                project = sanitize_state(raw)
                project['last_modified'] = raw.get('last_modified', project['last_modified'])
                break
            except (FileNotFoundError, ValueError, TypeError):
                continue
            except OSError as exc:
                raise RecoveryRequiredError('Project is temporarily unavailable: ' + str(exc)) from exc
        if project is None and history is not None:
            selected = copy.deepcopy(history['history'][history['current_index']]['state'])
            raise RecoveryRequiredError('Selected legacy history is recoverable, but the live revision was lost; automatic writable recovery cannot guarantee monotonic revisions', recovery_candidate=selected)
        if project is None and project_exists:
            raise RecoveryRequiredError('Project and recovery copy are damaged; no default replaced them')
        if project is None:
            project = sanitize_state(self.get_default_state())
        if history is None:
            history = {'current_index': 0, 'history': [{'timestamp': project['last_modified'], 'description': 'Initial Project State', 'state': copy.deepcopy(project)}]}
        else:
            # Sanitize only old mirrors; keep stored timestamps/unknown graph.
            history = copy.deepcopy(history)
            for item in history['history']:
                raw = item['state']; item['state'] = sanitize_state(raw)
                item['state']['last_modified'] = raw.get('last_modified', item['state']['last_modified'])
                item.setdefault('description', 'Snapshot'); item.setdefault('timestamp', item['state']['last_modified'])
            if _content(history['history'][history['current_index']]['state']) != _content(project):
                raise RecoveryRequiredError('Legacy project and selected history disagree; no snapshot was guessed', recovery_candidate=project)
            if project['revision'] < max(item['state']['revision'] for item in history['history']):
                raise RecoveryRequiredError('Legacy live revision is older than known history; writable recovery is ambiguous', recovery_candidate=project)
        self.current_state = project
        self.history_stack = history['history']; self.history_index = history['current_index']
        if not project_exists:
            self._adopt_baseline_locked()

    def _make_record(self, project, history, receipts):
        record = {'format': 'neptune-project-commit-1', 'commit_id': uuid.uuid4().hex,
                  'project': copy.deepcopy(project), 'history': copy.deepcopy(history), 'receipts': copy.deepcopy(receipts)}
        record['sha256'] = _record_hash(record)
        return self._validate_record(record)

    def _adopt_baseline_locked(self):
        if self.commit_record is None:
            record = self._make_record(self.current_state, {'history': self.history_stack, 'current_index': self.history_index}, [])
            try:
                _atomic_json_write(self.commit_path, record, backup=False)
            except OSError as exc:
                try:
                    installed = self._validate_record(self._read_json(self.commit_path))
                    committed = installed['commit_id'] == record['commit_id']
                except (OSError, ValueError, TypeError):
                    committed = False
                if committed:
                    self._publish_locked(record); self.recovery_error = str(exc)
                error = PersistenceError('Requested edit did not commit; existing baseline could not finish synchronization: ' + str(exc), revision=self.current_state['revision'])
                if committed:
                    error.code = 'recovery_required'
                raise error from exc
            self._publish_locked(record)
            try:
                self._materialize_locked(record)
            except OSError as exc:
                self.recovery_error = str(exc)
                error = PersistenceError('Requested edit did not commit; existing baseline requires compatibility repair: ' + str(exc), revision=self.current_state['revision'])
                error.code = 'recovery_required'
                raise error from exc

    def _prepare_locked(self):
        if self.current_state is None:
            raise RecoveryRequiredError(self.recovery_error or 'Project recovery is required', recovery_candidate=self.recovery_candidate)
        self._refresh_locked()
        if self.recovery_error:
            raise RecoveryRequiredError(self.recovery_error)

    def _commit_locked(self, project, history, operation_id=None):
        from editing_core.write_safety import request_operation
        operation_id = operation_id or request_operation.get() or uuid.uuid4().hex
        receipts = (self.commit_record or {}).get('receipts', [])
        if any(r['operation_id'] == operation_id for r in receipts):
            raise ValueError('Operation identity already committed; reconcile its recorded revision instead of repeating it')
        record = self._make_record(project, history, (receipts + [{'operation_id': operation_id, 'revision': project['revision']}])[-100:])
        try:
            self._adopt_baseline_locked()
        except PersistenceError as exc:
            exc.operation_id = operation_id
            raise
        try:
            # Required prior-generation backup must finish before commit. It
            # never contains an uncommitted candidate.
            _atomic_json_write(self.commit_path + '.previous', self.commit_record, backup=False)
            if len(history['history']) <= len(self.history_stack) or self.history_index < len(self.history_stack)-1:
                archive = self.commit_path + '.archive'
                _atomic_json_write(os.path.join(archive, self.commit_record['commit_id'] + '.json'), self.commit_record, backup=False)
            _atomic_json_write(self.commit_path, record, backup=False)
        except OSError as exc:
            # Replacement may have succeeded before a later fsync/error/response
            # interruption. Classify by the installed, validated commit identity.
            try:
                installed = self._validate_record(self._read_json(self.commit_path))
                committed = installed['commit_id'] == record['commit_id']
            except (OSError, ValueError, TypeError):
                committed = False
            if not committed:
                raise PersistenceError('Project was not committed: ' + str(exc), revision=self.current_state['revision'], operation_id=operation_id) from exc
            self._publish_locked(record); self.recovery_error = str(exc)
            raise PersistenceError('Commit installed; synchronization requires recovery: ' + str(exc), committed=True, revision=project['revision'], operation_id=operation_id) from exc
        self._publish_locked(record)
        try:
            self._materialize_locked(record)
            self.recovery_error = None
        except OSError as exc:
            self.recovery_error = str(exc)
            raise PersistenceError('Edit committed; compatibility files require repair: ' + str(exc), committed=True, revision=project['revision'], operation_id=operation_id) from exc
        return copy.deepcopy(self.current_state)

    def get_state(self):
        with self.lock, _filesystem_lock(self.storage_lock_path):
            if self.current_state is None:
                raise RecoveryRequiredError(self.recovery_error or 'Project recovery required', recovery_candidate=self.recovery_candidate)
            try:
                self._refresh_locked()
            except RecoveryRequiredError as exc:
                self.recovery_error = str(exc)
                # A postcommit mirror failure leaves the committed graph readable.
                if self.commit_record is None or exc.recovery_candidate is not None:
                    raise
            return copy.deepcopy(self.current_state)

    def read_at_revision(self, expected_revision, operation):
        """Run an artifact publication against a locked, refreshed read snapshot.

        The callback receives a copy; this does not create a project revision or
        another project writer. Hold the existing cross-process storage gate so
        an artifact cannot be published between its revision check and a commit.
        """
        with self.lock, _filesystem_lock(self.storage_lock_path):
            if self.current_state is None:
                raise RecoveryRequiredError(self.recovery_error or 'Project recovery required')
            self._refresh_locked()
            self._check_revision_locked(expected_revision)
            return operation(copy.deepcopy(self.current_state))

    def get_persistence_status(self):
        with self.lock:
            try:
                state = self.get_state()
            except PersistenceError as exc:
                state = None
                self.recovery_error = str(exc)
            receipts = copy.deepcopy((self.commit_record or {}).get('receipts', []))
            return {'status': 'recovery_required' if self.recovery_error else 'saved',
                    'message': self.recovery_error or self.recovery_message,
                    'committed_revision': state.get('revision') if state else None,
                    'commit_id': (self.commit_record or {}).get('commit_id'),
                    'last_operation_id': receipts[-1]['operation_id'] if receipts else None,
                    'receipts': receipts, 'state': state, 'history_index': self.history_index}

    def _check_revision_locked(self, expected_revision=None):
        from editing_core.write_safety import request_revision
        current = int(self.current_state.get('revision', 1))
        for expected in (expected_revision, request_revision.get()):
            if expected is not None and int(expected) != current:
                raise StaleRevisionError(f'Stale revision: expected {expected}, current {current}')
        return current

    def save_state(self, description='User Edit', expected_revision=None):
        raise ValueError('Use update_state with a revisioned snapshot or EditEngine; direct mutable-state saves are disabled')

    def update_state(self, new_state, description='Updated Project', expected_revision=None, *, replace_source=False, operation_id=None):
        from editing_core.write_safety import engine_commit, validate_legacy_write, request_revision
        with self.lock, _filesystem_lock(self.storage_lock_path):
            self._prepare_locked()
            expected = expected_revision if expected_revision is not None else new_state.get('revision', request_revision.get())
            if expected is None:
                raise StaleRevisionError('A project revision is required')
            revision = self._check_revision_locked(expected)
            clean = sanitize_state(new_state)
            if not engine_commit.get():
                validate_legacy_write(self.current_state, clean, replace_source=replace_source)
            clean['revision'] = revision + 1
            if isinstance(clean.get('canonical_timeline'), dict):
                clean['canonical_timeline']['project_revision'] = revision + 1
            stack = copy.deepcopy(self.history_stack[:self.history_index+1])
            stack.append({'timestamp': clean['last_modified'], 'description': description, 'state': copy.deepcopy(clean)})
            stack = stack[-self.max_history:]
            return self._commit_locked(clean, {'history': stack, 'current_index': len(stack)-1}, operation_id)

    def _navigate_locked(self, index, operation_id=None):
        clean = copy.deepcopy(self.history_stack[index]['state'])
        clean['revision'] = self.current_state['revision'] + 1
        clean['last_modified'] = time.time()
        if isinstance(clean.get('canonical_timeline'), dict):
            clean['canonical_timeline']['project_revision'] = clean['revision']
        state = self._commit_locked(clean, {'history': self.history_stack, 'current_index': index}, operation_id)
        return {'success': True, 'description': self.history_stack[index]['description'],
                'can_undo': index > 0, 'can_redo': index < len(self.history_stack)-1, 'state': state}

    def undo(self, expected_revision=None, *, operation_id=None):
        with self.lock, _filesystem_lock(self.storage_lock_path):
            self._prepare_locked(); self._check_revision_locked(expected_revision)
            return self._navigate_locked(self.history_index-1, operation_id) if self.history_index > 0 else {'success': False, 'message': 'Nothing to undo'}

    def redo(self, expected_revision=None, *, operation_id=None):
        with self.lock, _filesystem_lock(self.storage_lock_path):
            self._prepare_locked(); self._check_revision_locked(expected_revision)
            return self._navigate_locked(self.history_index+1, operation_id) if self.history_index < len(self.history_stack)-1 else {'success': False, 'message': 'Nothing to redo'}

    def restore_revision(self, index, expected_revision=None, *, operation_id=None):
        with self.lock, _filesystem_lock(self.storage_lock_path):
            self._prepare_locked(); self._check_revision_locked(expected_revision)
            return self._navigate_locked(index, operation_id) if type(index) is int and 0 <= index < len(self.history_stack) else {'success': False, 'message': 'Invalid revision index'}

    def get_history(self):
        with self.lock:
            self.get_state()
            return {'current_index': self.history_index, 'history': [
                {'index': i, 'timestamp': h['timestamp'], 'description': h['description']}
                for i,h in enumerate(self.history_stack)]}

    def save_history_file(self):
        with self.lock, _filesystem_lock(self.storage_lock_path):
            self._prepare_locked()
            self._adopt_baseline_locked()
            # Compatibility method persists only the already committed pair.
            self._materialize_locked(self.commit_record)

project_manager = ProjectManager()
