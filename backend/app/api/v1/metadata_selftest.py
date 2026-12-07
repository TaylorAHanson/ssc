"""Metadata Manager self-test API (``/api/v1/metadata/selftest``).

Super Admins only (capability ``metadata.self_test``), never a service principal, and
only while ``features.metadata_self_test`` is on. The test runs on its own thread;
``GET /runs/{id}`` is polled for progress. It acts as the caller: their forwarded token
creates and drops the scratch table and reads Unity Catalog, so the request must carry
one on a deployed app.
"""
import asyncio
import logging
from typing import List

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import PlainTextResponse
from sqlalchemy.orm import Session

from app.api import deps
from app.core.config import settings
from app.core.feature_flags import is_feature_enabled
from app.db.session import get_db
from app.models.user import User
from app.services.metadata import authz
from app.services.metadata.errors import MetadataError
from app.services.metadata.selftest import model, runner
from app.services.metadata.selftest.model import SelfTestDefaults, SelfTestOptions, SelfTestRun, SelfTestSummary

logger = logging.getLogger(__name__)


def _require_feature() -> None:
    if not is_feature_enabled("metadata_v2") or not is_feature_enabled("metadata_self_test"):
        raise HTTPException(status_code=404, detail="The Metadata Manager self-test is turned off")


router = APIRouter(dependencies=[Depends(_require_feature)])


def _caller(db: Session, user: User):
    if user.actor_type == "service_principal" or not user.can("metadata.self_test"):
        raise HTTPException(status_code=403, detail="Only Super Admins can run the Metadata Manager self-test.")
    return authz.actor_from_user(db, user)


def _errors(exc: MetadataError) -> HTTPException:
    return HTTPException(status_code=exc.status_code, detail=exc.message)


@router.get("/defaults", response_model=SelfTestDefaults)
async def get_defaults(db: Session = Depends(get_db), user: User = Depends(deps.get_current_user_or_principal)):
    def run() -> SelfTestDefaults:
        _caller(db, user)
        return runner.defaults(db)

    return await asyncio.to_thread(run)


@router.post("/runs", response_model=SelfTestRun)
async def start_run(
    body: SelfTestOptions, request: Request, db: Session = Depends(get_db),
    user: User = Depends(deps.get_current_user_or_principal),
):
    token = getattr(request.state, "token", None)

    def run() -> SelfTestRun:
        actor = _caller(db, user)
        try:
            return runner.start(db, actor=actor, options=body, obo_token=token)
        except MetadataError as exc:
            raise _errors(exc) from exc

    return await asyncio.to_thread(run)


@router.get("/runs", response_model=List[SelfTestSummary])
async def list_runs(db: Session = Depends(get_db), user: User = Depends(deps.get_current_user_or_principal)):
    def run() -> List[SelfTestSummary]:
        _caller(db, user)
        return model.list_runs(db)

    return await asyncio.to_thread(run)


@router.get("/runs/{run_id}", response_model=SelfTestRun)
async def get_run(run_id: str, db: Session = Depends(get_db),
                  user: User = Depends(deps.get_current_user_or_principal)):
    def run() -> SelfTestRun:
        _caller(db, user)
        found = model.load(db, run_id)
        if found is None:
            raise HTTPException(status_code=404, detail="That self-test doesn't exist.")
        return found

    return await asyncio.to_thread(run)


@router.post("/runs/{run_id}/recheck", response_model=SelfTestRun)
async def recheck(run_id: str, request: Request, db: Session = Depends(get_db),
                  user: User = Depends(deps.get_current_user_or_principal)):
    token = getattr(request.state, "token", None)

    def run() -> SelfTestRun:
        actor = _caller(db, user)
        try:
            return runner.recheck(db, run_id=run_id, actor=actor, obo_token=token)
        except MetadataError as exc:
            raise _errors(exc) from exc

    return await asyncio.to_thread(run)


@router.get("/runs/{run_id}/report.md", response_class=PlainTextResponse)
async def report(run_id: str, db: Session = Depends(get_db),
                 user: User = Depends(deps.get_current_user_or_principal)):
    def run() -> str:
        _caller(db, user)
        found = model.load(db, run_id)
        if found is None:
            raise HTTPException(status_code=404, detail="That self-test doesn't exist.")
        return model.to_markdown(found, brand=str(getattr(settings, "BRAND_NAME", "") or ""))

    text = await asyncio.to_thread(run)
    return PlainTextResponse(text, media_type="text/markdown; charset=utf-8", headers={
        "Content-Disposition": f'attachment; filename="metadata-self-test-{run_id}.md"',
    })
