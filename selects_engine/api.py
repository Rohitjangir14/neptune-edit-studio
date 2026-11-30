"""FastAPI router for Neptune Multi-Source Selects Engine V1.

Endpoints for planning and applying multi-source video selects reels.
"""
from __future__ import annotations

import os
from typing import Any, Dict, List, Optional
from fastapi import APIRouter
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from project_manager import PersistenceError
from editing_core.write_safety import persistence_response

from editing_core.actions import EditPlan
from editing_core.engine import EditEngine, PlanApplyError, PlanConflictError
from .session import MultiSourceSelectsSession
from .models import SelectsBudget


class SelectsPlanRequest(BaseModel):
    sources: List[str] = Field(..., min_length=1, description="List of source video file paths or filenames")
    target_duration_us: int = Field(default=30_000_000, ge=1_000_000)
    clear_existing: bool = Field(default=True, description="Whether to clear initial timeline track")
    expected_revision: Optional[int] = None
    transcripts: Optional[Dict[str, List[Dict[str, Any]]]] = None


def create_selects_router(project_manager, resolve_video_path: Optional[callable] = None) -> APIRouter:
    router = APIRouter()
    engine = EditEngine()

    def _resolve(src: str) -> str:
        if resolve_video_path:
            return resolve_video_path(src)
        if os.path.isabs(src):
            return src
        return os.path.abspath(src)

    @router.post("/api/selects/plan")
    async def plan_selects(payload: SelectsPlanRequest):
        try:
            state = project_manager.get_state()
            exp_rev = payload.expected_revision if payload.expected_revision is not None else int(state.get("revision", 1))

            budget = SelectsBudget(target_duration_us=payload.target_duration_us)
            session = MultiSourceSelectsSession(budget=budget)

            # Resolve paths
            resolved_sources = [_resolve(s) for s in payload.sources]

            from editing_core.adapters import legacy_state_to_timeline
            current_timeline = legacy_state_to_timeline(state) if state.get("video") else None

            report, plan, sequence = session.run(
                sources=resolved_sources,
                transcripts=payload.transcripts,
                expected_revision=exp_rev,
                current_timeline=current_timeline,
                clear_existing=payload.clear_existing,
                path_resolver=_resolve,
            )

            return {
                "status": "success",
                "report": report.model_dump(mode="json"),
                "plan": plan.model_dump(mode="json"),
                "sequence": sequence.model_dump(mode="json"),
            }
        except Exception as exc:
            return JSONResponse(
                status_code=400,
                content={
                    "status": "error",
                    "error": {
                        "code": getattr(exc, "code", "selects_planning_failed"),
                        "message": str(exc),
                    },
                },
            )

    @router.post("/api/selects/apply")
    async def apply_selects(payload: Dict[str, Any]):
        try:
            if "plan" in payload:
                plan = EditPlan.model_validate(payload["plan"])
            else:
                # Plan and apply directly
                plan_req = SelectsPlanRequest.model_validate(payload)
                state = project_manager.get_state()
                exp_rev = plan_req.expected_revision if plan_req.expected_revision is not None else int(state.get("revision", 1))

                budget = SelectsBudget(target_duration_us=plan_req.target_duration_us)
                session = MultiSourceSelectsSession(budget=budget)
                resolved_sources = [_resolve(s) for s in plan_req.sources]

                from editing_core.adapters import legacy_state_to_timeline
                current_timeline = legacy_state_to_timeline(state) if state.get("video") else None

                _, plan, _ = session.run(
                    sources=resolved_sources,
                    transcripts=plan_req.transcripts,
                    expected_revision=exp_rev,
                    current_timeline=current_timeline,
                    clear_existing=plan_req.clear_existing,
                    path_resolver=_resolve,
                )

            desc = payload.get("description", "Apply Multi-Source Selects Reel")
            result = engine.apply_plan(project_manager, plan, desc)
            return result
        except PersistenceError as exc:
            return persistence_response(exc)
        except PlanConflictError as exc:
            return JSONResponse(
                status_code=409,
                content={
                    "status": "error",
                    "error": {"code": exc.code, "message": str(exc), "details": exc.details},
                },
            )
        except (PlanApplyError, Exception) as exc:
            return JSONResponse(
                status_code=400,
                content={
                    "status": "error",
                    "error": {
                        "code": getattr(exc, "code", "apply_failed"),
                        "message": str(exc),
                        "details": getattr(exc, "details", {}),
                    },
                },
            )

    return router
