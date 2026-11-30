"""App-facing workflow; applying remains the existing canonical EditPlan endpoint."""
from fastapi import APIRouter
from fastapi.responses import FileResponse, JSONResponse
from pydantic import Field
from color_vnext.contracts import Strict
from .contracts import Actor, RunRequest
from .service import Director
from editing_core.provenance import content_sha256
from project_manager import PersistenceError
from editing_core.write_safety import persistence_response


class Revision(Strict):
    expected_revision: int = Field(ge=1)


class Submission(Revision):
    actor: Actor
    response: dict


class Acceptance(Revision):
    actor: Actor
    assessment: str = Field(min_length=30, max_length=5000)
    full_motion_reviewed: bool = False
    motion_receipt_sha256: str | None = None


class HumanSelection(Revision):
    actor: Actor
    label: str = Field(pattern='^[A-F]$')
    assessment: str = Field(min_length=30, max_length=5000)


def create_router(manager, root='data/creative_director', color_root='data/color_vnext',
                  resolve=None, provider=None, runtime=None):
    router = APIRouter(prefix='/api/creative-director', tags=['Creative Director'])
    director = Director(manager, root, color_root, resolve, provider, runtime)
    router.director = director

    def run(fn):
        try:
            return fn()
        except PersistenceError as exc:
            return persistence_response(exc)
        except (ValueError, OSError, RuntimeError, KeyError) as exc:
            message = str(exc)
            return JSONResponse(status_code=409 if 'Stale' in message or 'changed' in message else 400,
                                content={'error': message[:1000]})

    @router.get('/capabilities')
    def capabilities():
        return director.capabilities()

    @router.get('/targets')
    def targets():
        return run(director.targets)

    @router.post('/runs')
    def create(request: RunRequest):
        return run(lambda: director.create(request))

    @router.get('/runs/{rid}')
    def inspect(rid: str):
        return run(lambda: director.public(director.load(rid)))

    @router.post('/runs/{rid}/advance')
    def advance(rid: str, request: Revision):
        return run(lambda: director.advance(rid, request.expected_revision))

    @router.post('/runs/{rid}/submit')
    def submit(rid: str, request: Submission):
        return run(lambda: director.submit(rid, request.expected_revision, request.response, request.actor))

    @router.post('/runs/{rid}/cancel')
    def cancel(rid: str, request: Revision):
        return run(lambda: director.cancel(rid, request.expected_revision))

    @router.post('/runs/{rid}/choose')
    def choose(rid: str, request: HumanSelection):
        return run(lambda: director.choose(rid, request.expected_revision, request.label,
                                           request.actor, request.assessment))

    @router.post('/runs/{rid}/motion')
    def motion(rid: str, request: Revision):
        return run(lambda: director.motion(rid, request.expected_revision))

    @router.get('/runs/{rid}/motion')
    def motion_status(rid: str):
        return run(lambda: director.motion_status(rid))

    @router.get('/runs/{rid}/motion/video')
    def motion_video(rid: str):
        def read():
            status = director.motion_status(rid)
            if 'receipt' not in status:
                raise ValueError('Motion review is not ready')
            return FileResponse(status['receipt']['video'], media_type='video/mp4')
        return run(read)

    @router.post('/runs/{rid}/plan')
    def plan(rid: str, request: Acceptance):
        return run(lambda: director.plan(rid, request.expected_revision, request.actor,
                                        request.assessment, request.full_motion_reviewed, request.motion_receipt_sha256))

    @router.get('/runs/{rid}/images/{iid}')
    def image(rid: str, iid: str):
        def read():
            value = director.load(rid)
            if iid not in value['images']:
                raise ValueError('Unknown image ID')
            row = value['images'][iid]
            path = director.directory(rid) / (iid + '.png')
            if content_sha256(path) != row['sha256']:
                raise ValueError('Evidence image changed')
            return FileResponse(path, media_type='image/png', headers={'Cache-Control': 'no-store'})
        return run(read)
    from .reel_api import install
    install(router, director)
    return router
