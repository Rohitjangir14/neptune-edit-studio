"""Explicit, verified masking dependency selection; no runtime installation."""
from __future__ import annotations
import json,os
from pathlib import Path
from editing_core.provenance import content_sha256

class DeploymentError(RuntimeError):pass

def dependency_root(repo,configured=None):
    repo=Path(repo).resolve()
    choice=configured or os.environ.get('NEPTUNE_MASKING_DEPENDENCIES')
    if choice:return Path(choice).resolve()
    selector=repo/'temporal_masking/dependency_bundle.json'
    if selector.is_file():
        descriptor=json.loads(selector.read_text(encoding='utf-8'))
        if descriptor.get('format')!='neptune-masking-dependency-selection-v1':raise DeploymentError('Unsupported dependency selection')
        chosen=(repo/descriptor['path']).resolve()
        if not chosen.is_relative_to(repo/'data'):raise DeploymentError('Managed masking dependency selection escapes data directory')
        if content_sha256(chosen/'bundle_manifest.json')!=descriptor['manifest_sha256']:raise DeploymentError('Selected masking bundle manifest changed')
        return chosen
    return repo/'data/masking_dependencies'

def verify_dependencies(root):
    """Read all execution bytes for managed bundles; legacy installs are explicit.

    The deployment repair uses normally inherited directories without modifying
    inaccessible files or their ACLs. A tampered/missing bundle fails closed.
    """
    root=Path(root).resolve();manifest=root/'bundle_manifest.json'
    try:
        if manifest.is_file():
            spec=json.loads(manifest.read_text(encoding='utf-8'))
            if spec.get('format')!='neptune-masking-dependency-bundle-v1':raise DeploymentError('Unsupported masking dependency bundle')
            files={}
            for relative,digest in spec['files'].items():
                path=(root/relative).resolve()
                if not path.is_relative_to(root) or content_sha256(path)!=digest:raise DeploymentError('Masking dependency bytes changed: '+relative)
                files[relative]=digest
            # Extra Python/extensions can override imports; do not ignore them.
            actual={p.relative_to(root).as_posix() for p in root.rglob('*') if p.is_file() and p.name!='bundle_manifest.json' and '__pycache__' not in p.parts and p.suffix not in ('.pyc','.pyo')}
            if actual!=set(files):raise DeploymentError('Masking dependency bundle file inventory changed')
            return {'mode':'verified_managed_bundle','manifest_sha256':content_sha256(manifest),'files':files,'packages':spec['packages']}
        files={p.relative_to(root).as_posix():content_sha256(p) for p in root.glob('*.dist-info/METADATA')}
        if len(files)<11:raise DeploymentError('Masking dependency installation is incomplete')
        return {'mode':'legacy_metadata_only','files':files}
    except (OSError,ValueError,KeyError) as exc:
        raise DeploymentError('Masking dependency deployment is unreadable or invalid. No model was launched. Verify or explicitly rebuild the offline bundle with scripts/setup_masking_dependencies.py: '+str(exc)) from exc
