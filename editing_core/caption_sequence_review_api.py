"""Section recommendations and reviewed plans, on the existing writer/runtime."""
from fastapi import APIRouter
from fastapi.responses import JSONResponse
from pydantic import Field, StrictInt
from typography_intelligence.contracts import Strict
from .caption_sequence_review import KEY, SequenceBrief, SectionDecision, prepare_review, plan_review


class Prepare(Strict):
    expected_revision: StrictInt = Field(ge=1)
    brief: SequenceBrief = Field(default_factory=SequenceBrief)


class Propose(Prepare):
    evidence_sha256: str = Field(pattern=r'^[a-f0-9]{64}$')
    decisions: list[SectionDecision] = Field(min_length=1, max_length=201)


class Apply(Propose):
    reviewed_plan_sha256: str = Field(pattern=r'^[a-f0-9]{64}$')


class Preview(Propose):
    time_us: StrictInt = Field(ge=0)


class TypeHandoff(Strict):
    expected_revision: StrictInt = Field(ge=1)
    section_id: str = Field(min_length=1, max_length=80)


def create_sequence_review_router(manager, runtime_factory=None, type_store=None):
    if runtime_factory is None:
        from performance_pipeline.runtime import shared_runtime
        runtime_factory = shared_runtime
    router = APIRouter(prefix='/sequence-review')

    def current(revision):
        state = manager.get_state()
        if state['revision'] != revision:
            raise ValueError('stale_revision')
        return state

    def failure(exc):
        return JSONResponse(status_code=409 if str(exc) == 'stale_revision' else 400, content={'error': str(exc)})

    def proposed(request):
        state = current(request.expected_revision)
        result, candidate = plan_review(state, runtime_factory(), request.brief,
            request.decisions, request.evidence_sha256)
        current(request.expected_revision)
        return result, candidate

    @router.post('/prepare')
    def prepare(request: Prepare):
        try:
            evidence, _ = prepare_review(current(request.expected_revision), runtime_factory(), request.brief)
            current(request.expected_revision)
            return evidence
        except (ValueError, KeyError, OSError, RuntimeError) as exc:
            return failure(exc)

    @router.post('/plan')
    def plan(request: Propose):
        try:
            return proposed(request)[0]
        except (ValueError, KeyError, OSError, RuntimeError) as exc:
            return failure(exc)

    @router.post('/preview')
    def preview(request: Preview):
        try:
            _, candidate = proposed(request)
            class CandidateManager:
                def get_state(self):
                    current(request.expected_revision)
                    return candidate
            from .api import render_composition_preview
            return render_composition_preview(CandidateManager(), request.time_us,
                revision=request.expected_revision, include_captions=True)
        except (ValueError, KeyError, OSError, RuntimeError) as exc:
            return failure(exc)

    @router.post('/apply')
    def apply(request: Apply):
        try:
            result, _ = proposed(request)
            if result['reviewed_plan_sha256'] != request.reviewed_plan_sha256:
                raise ValueError('The reviewed sequence plan changed; review it again')
            from .actions import EditPlan
            from .engine import EditEngine
            return EditEngine().apply_plan(manager, EditPlan.model_validate(result['plan']))
        except (ValueError, KeyError, OSError, RuntimeError) as exc:
            return failure(exc)

    @router.post('/type-evidence')
    def type_evidence(request: TypeHandoff):
        try:
            state = current(request.expected_revision)
            raw = state.get('canonical_timeline', {}).get('project_settings', {}).get(KEY)
            if not raw:
                raise ValueError('Save and review the sequence decision first')
            evidence, snapshot = prepare_review(state, runtime_factory(), raw['brief'])
            if evidence['saved_review_status'] != 'current':
                raise ValueError('Sequence review is stale; review the current edit again')
            choice = next((d for d in raw['decisions'] if d['section_id'] == request.section_id), None)
            section = next((s for s in evidence['sections'] if s['section_id'] == request.section_id), None)
            if not choice or not section or choice['treatment'] not in ('creative_type', 'captions_and_type'):
                raise ValueError('Select a saved creative Type decision')
            from typography_intelligence.evidence import EvidenceStore
            store = type_store or EvidenceStore('data/typography_jobs')
            brief = (f"{raw['brief']['purpose']}; audience: {raw['brief']['audience']}; platform: {raw['brief']['platform']}. "
                f"{raw['brief']['instructions']}\n{choice['rationale']}\n"
                'Preserve existing captions/text. Evaluate a no-text alternative. '
                'Customer-reviewed protected regions: ' + str(choice['regions']))
            job = store.prepare(state, [[section['start_us'], section['end_us']]], brief[:3000],
                raw['brief']['language'], [choice['approved_copy']],native_text=True,
                protected_regions=[{'start_us':section['start_us'],'end_us':section['end_us'],**region} for region in choice['regions']])
            current(request.expected_revision)
            if not runtime_factory().valid_media(snapshot):
                raise ValueError('Sequence sources changed during Type preparation')
            return {'job': job, 'url': '/static/typography.html?job_id='+job['job_id'],
                'note': 'Existing Type exploration, semantic/frame review, readability and apply gates still apply. No creative layer has been added.'}
        except (ValueError, KeyError, OSError, RuntimeError) as exc:
            return failure(exc)

    return router
