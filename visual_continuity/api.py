"""Source-bound review endpoints; project apply uses the existing EditEngine API."""
import threading
from typing import Literal

from fastapi import APIRouter
from fastapi.responses import FileResponse, JSONResponse
from pydantic import Field

from editing_core.provenance import content_sha256
from .contracts import Strict, Prepare, Candidate, Acceptance
from .service import Continuity


class Revision(Strict):
    expected_revision: int = Field(ge=1)


def create_router(manager, root='data/visual_continuity', resolve=None, runtime=None):
    router = APIRouter(prefix='/api/visual-continuity', tags=['Visual continuity'])
    continuity = Continuity(manager, root, resolve, runtime)
    router.continuity = continuity
    lock = getattr(continuity, 'lock', None) or threading.RLock()

    def guarded(fn):
        try:
            with lock:
                return fn()
        except (ValueError, OSError, RuntimeError, KeyError) as exc:
            message = str(exc)[:1000]
            code = 409 if any(word in message.lower() for word in ('stale', 'changed', 'cancelled')) else 400
            return JSONResponse(status_code=code, content={'error': message})

    def record(rid):
        value = continuity.load(rid)
        continuity.fresh(value)
        return value

    def registered_file(rid, name):
        folder = continuity.directory(rid).resolve()
        path = (folder / name).resolve()
        if not path.is_relative_to(folder) or not path.is_file():
            raise ValueError('Registered review media is unavailable')
        return path

    @router.get('/capabilities')
    def capabilities():
        return guarded(continuity.capabilities)

    @router.get('/targets')
    def targets():
        return guarded(continuity.targets)

    @router.post('/reviews')
    def prepare(request: Prepare):
        return guarded(lambda: continuity.prepare(request))

    @router.get('/reviews/{rid}')
    def inspect(rid: str):
        return guarded(lambda: continuity.public(record(rid)))

    @router.post('/reviews/{rid}/candidate')
    def propose(rid: str, request: Candidate):
        return guarded(lambda: continuity.propose(rid, request))

    @router.post('/reviews/{rid}/motion')
    def render_motion(rid: str, request: Revision):
        return guarded(lambda: continuity.motion(rid, request.expected_revision))

    @router.get('/reviews/{rid}/motion')
    def motion_status(rid: str):
        return guarded(lambda: continuity.motion_status(rid))

    @router.post('/reviews/{rid}/cancel')
    def cancel(rid: str, request: Revision):
        return guarded(lambda: continuity.cancel(rid, request.expected_revision))

    @router.post('/reviews/{rid}/accept')
    def accept(rid: str, request: Acceptance):
        return guarded(lambda: continuity.accept(rid, request))

    @router.get('/reviews/{rid}/images/{iid}')
    def image(rid: str, iid: str):
        def read():
            value = record(rid)
            row = next((r for r in value['images'] if r['id'] == iid), None)
            if row is None:
                raise ValueError('Unknown registered image ID')
            path = registered_file(rid, row['file'])
            if content_sha256(path) != row['sha256']:
                raise ValueError('Continuity evidence pixels changed')
            return FileResponse(path, media_type='image/png', headers={'Cache-Control': 'no-store'})
        return guarded(read)

    @router.get('/reviews/{rid}/videos/{kind}')
    def video(rid: str, kind: Literal['original', 'proposed']):
        def read():
            status = continuity.motion_status(rid)
            receipt = status.get(kind, {}).get('receipt')
            if receipt is None or status[kind]['phase'] != 'completed':
                raise ValueError('Boundary video is not ready')
            path = registered_file(rid, kind + '.mp4')
            if content_sha256(path) != receipt['video_sha256']:
                raise ValueError('Continuity review video changed')
            return FileResponse(path, media_type='video/mp4', headers={'Cache-Control': 'no-store'})
        return guarded(read)

    @router.get('/reviews/{rid}/mask-context')
    def mask_context(rid: str):
        def read():
            from editing_core.adapters import legacy_state_to_timeline
            from temporal_masking.transition import owner_projection_hash
            value = record(rid)
            timeline = legacy_state_to_timeline(value['snapshot'])
            owner = timeline.item(value['request']['from_item_id'])[1]
            asset = timeline.media[owner.media_id]
            return {'owner_clip_id': owner.item_id, 'source_media_id': owner.media_id,
                    'source_sha256': value['sources'][asset.resolver_uri],
                    'projection_sha256': owner_projection_hash(timeline, owner),
                    'required_evidence': 'Actual existing mask manifest, identity, evidence hashes and every used source frame; this context does not generate or approve a mask'}
        return guarded(read)

    return router
