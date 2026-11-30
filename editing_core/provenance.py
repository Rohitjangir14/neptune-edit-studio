"""Portable, verified benchmark snapshots. No project mutations or media copying."""
from __future__ import annotations

import copy
import hashlib
import json
import os
from pathlib import Path
import tempfile

from .actions import EditPlan
from .adapters import legacy_state_to_timeline, timeline_to_legacy_state
from .engine import EditEngine
from .timebase import FRAME_POLICY, output_frame_count


def content_sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def object_sha256(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode()).hexdigest()


def managed_path(root, uri):
    root = Path(root).resolve()
    path = (root / uri).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise ValueError(f"Missing or outside managed media: {uri}")
    return path


def implementation_fingerprints():
    root = Path(__file__).resolve().parent.parent
    files = ["export_engine.py", "hw_encoder.py", "render_backend.py", "ffmpeg_runtime.py"]
    files += [str(path.relative_to(root)).replace("\\", "/") for path in (root/"editing_core").glob("*.py")]
    files += [str(path.relative_to(root)).replace("\\", "/") for path in (root/"audio_intelligence").glob("*.py")]
    files += [str(path.relative_to(root)).replace("\\", "/") for path in (root/"motion_intelligence").glob("*.py")]
    files += [str(path.relative_to(root)).replace("\\", "/") for path in (root/"sequence_color").glob("*.py")]
    files += [str(path.relative_to(root)).replace("\\", "/") for path in (root/"performance_pipeline").glob("*.py")]
    files += [str(path.relative_to(root)).replace('\\', '/') for path in (root/'typography_intelligence').rglob('*') if path.is_file() and path.suffix in ('.py','.ttf','.txt')]
    files += [str(path.relative_to(root)).replace('\\', '/') for path in (root/'temporal_masking').glob('*.py')]
    files += [str(path.relative_to(root)).replace(chr(92), '/') for path in (root/'color_vnext').glob('*.py')]
    return {name: content_sha256(root/name) for name in sorted(files)}


def build_benchmark_manifest(initial_state, plan, root, render_state=None):
    plan = EditPlan.model_validate(plan) if isinstance(plan, dict) else plan
    report = EditEngine().dry_run(initial_state, plan)
    if not report["valid"]:
        raise ValueError(f"Benchmark plan rejected: {report['rejected_actions']}")
    from .models import CanonicalTimeline
    timeline = CanonicalTimeline.model_validate(report["timeline"])
    timeline.project_revision = plan.expected_revision + 1
    state = timeline_to_legacy_state(timeline, initial_state)
    state["revision"] = timeline.project_revision
    if render_state is not None:
        candidate = legacy_state_to_timeline(render_state)
        candidate.project_revision = timeline.project_revision
        if candidate != timeline:
            raise ValueError("Render timeline differs from replayed plan")
        state = copy.deepcopy(render_state)
        state["revision"] = timeline.project_revision
        state["canonical_timeline"] = timeline.model_dump(mode="json")
    # Include initial-state media too, so the initial snapshot can be reconstructed.
    media = {**legacy_state_to_timeline(initial_state).media, **timeline.media}
    sources = []
    for media_id, asset in sorted(media.items()):
        path = managed_path(root, asset.resolver_uri)
        sources.append({"media_id": media_id, "resolver_uri": asset.resolver_uri,
                        "sha256": content_sha256(path), "size_bytes": path.stat().st_size,
                        "registered_metadata": asset.model_dump(mode="json")})
    manifest = {"schema": "neptune-benchmark-v1", "frame_policy": FRAME_POLICY,
                "frame_count": output_frame_count(timeline.duration_us, timeline.fps_num, timeline.fps_den),
                "initial_state": copy.deepcopy(initial_state), "plan": plan.model_dump(mode="json"),
                "render_state": state, "sources": sources,
                "renderer_contract": "shared-cpu-composition; optional hardware encoding",
                "color_policy": "curated-color-v4.1-calibrated",
                "implementation_sha256": implementation_fingerprints()}
    if timeline.composition.derived_assets:
        derived_sources={}
        from temporal_masking.composition import evidence_dependencies
        for asset in timeline.composition.derived_assets:
            paths={str(managed_path(root,asset.matte_reference)):content_sha256(managed_path(root,asset.matte_reference))}
            paths.update(evidence_dependencies(asset,lambda uri:str(managed_path(root,uri))))
            for path,digest in paths.items():
                relative=Path(path).resolve().relative_to(Path(root).resolve()).as_posix()
                derived_sources[relative]={'resolver_uri':relative,'sha256':digest,'size_bytes':Path(path).stat().st_size}
        manifest['derived_sources']=list(derived_sources.values())
    from color_vnext.masks import dependencies
    color_sources=dependencies(timeline,lambda uri:str(managed_path(root,uri)))
    if color_sources:
        existing={d['resolver_uri']:d for d in manifest.get('derived_sources',[])}
        for path,digest in color_sources.items():
            relative=Path(path).resolve().relative_to(Path(root).resolve()).as_posix()
            existing[relative]={'resolver_uri':relative,'sha256':digest,'size_bytes':Path(path).stat().st_size}
        manifest['derived_sources']=list(existing.values())
    manifest["manifest_sha256"] = object_sha256(manifest)
    return manifest


def save_manifest(path, manifest):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix=".manifest_", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(manifest, stream, indent=2, allow_nan=False)
            stream.flush(); os.fsync(stream.fileno())
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.remove(temp)


def replay_manifest(manifest, root):
    manifest = copy.deepcopy(manifest)
    digest = manifest.pop("manifest_sha256")
    if object_sha256(manifest) != digest or manifest.get("frame_policy") != FRAME_POLICY:
        raise ValueError("Manifest integrity or frame policy mismatch")
    if manifest.get("schema") != "neptune-benchmark-v1" or manifest.get("implementation_sha256") != implementation_fingerprints():
        raise ValueError("Benchmark implementation changed; use its archived code baseline or create a new manifest")
    for source in manifest["sources"]+manifest.get('derived_sources',[]):
        path = managed_path(root, source["resolver_uri"])
        if path.stat().st_size != source["size_bytes"] or content_sha256(path) != source["sha256"]:
            raise ValueError(f"Media content changed: {source['resolver_uri']}")
    rebuilt = build_benchmark_manifest(manifest["initial_state"], manifest["plan"], root, manifest["render_state"])
    if rebuilt["frame_count"] != manifest["frame_count"]:
        raise ValueError("Benchmark frame count changed")
    return copy.deepcopy(rebuilt["render_state"])


def main():
    import argparse
    parser = argparse.ArgumentParser(description="Verify and replay an immutable Neptune benchmark; never writes the active project")
    parser.add_argument("manifest")
    parser.add_argument("--root", default=".", help="Managed media root")
    parser.add_argument("--state-output", help="Write replayed editable state to this separate JSON file")
    parser.add_argument("--render", help="Export the replayed state to this video path")
    args = parser.parse_args()
    manifest_path = Path(args.manifest).resolve()
    state_path = Path(args.state_output).resolve() if args.state_output else None
    render_path = Path(args.render).resolve() if args.render else None
    root = Path(args.root).resolve()
    if state_path and (state_path == root/"projects/default_project.json" or state_path == root/"projects/history.json"):
        parser.error("Choose a separate benchmark state path; active project/history are protected")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    state = replay_manifest(manifest, root)
    if state_path:
        save_manifest(state_path, state)
    if render_path:
        from export_engine import export_project
        old_directory = Path.cwd()
        try:
            os.chdir(root)
            export_project(state, str(render_path))
        finally:
            os.chdir(old_directory)
    print(json.dumps({"verified": True, "frames": manifest["frame_count"], "sources": len(manifest["sources"]),
                      "manifest_sha256": manifest["manifest_sha256"]}))


if __name__ == "__main__":
    main()
