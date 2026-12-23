"""Failure diagnosis and human-in-the-loop self-healing API routes."""
from __future__ import annotations

from fastapi import APIRouter, BackgroundTasks, Body
from pydantic import BaseModel

from ..ai_connection import AiConnection
from ..security import AuthContext, require_project
from ..services.healing import apply_proposal, diagnose_run, list_proposals, reject_proposal

router = APIRouter()


class DiagnoseRequest(BaseModel):
    useAi: bool = True
    llm: AiConnection | None = None


class ApplyProposalRequest(BaseModel):
    runVerification: bool = True
    environmentId: str | None = None


@router.post("/api/runs/{run_id}/diagnose")
def diagnose_failed_run(
    run_id: str,
    body: DiagnoseRequest | None = Body(default=None),
    auth: AuthContext = require_project("qa", token_scope="write"),
):
    req = body or DiagnoseRequest()
    items = diagnose_run(run_id, auth.project_id, user_id=auth.user_id, use_ai=req.useAi, llm=req.llm)
    return {"runId": run_id, "items": items}


@router.get("/api/healing/proposals")
def get_healing_proposals(
    runId: str | None = None,
    limit: int = 50,
    auth: AuthContext = require_project("viewer", token_scope="read"),
):
    return {"items": list_proposals(auth.project_id, run_id=runId, limit=limit)}


@router.post("/api/healing/proposals/{proposal_id}/apply")
def apply_healing_proposal(
    proposal_id: str,
    body: ApplyProposalRequest,
    background_tasks: BackgroundTasks,
    auth: AuthContext = require_project("qa", token_scope="write"),
):
    return apply_proposal(
        proposal_id,
        auth.project_id,
        user_id=auth.user_id,
        run_verification=body.runVerification,
        environment_id=body.environmentId,
        background_tasks=background_tasks,
    )


@router.post("/api/healing/proposals/{proposal_id}/reject")
def reject_healing_proposal(
    proposal_id: str,
    auth: AuthContext = require_project("qa", token_scope="write"),
):
    return reject_proposal(proposal_id, auth.project_id)
