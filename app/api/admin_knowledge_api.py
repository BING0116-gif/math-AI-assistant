"""Admin API for knowledge point management MVP (list/edit/prerequisites/status)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

from app.data.database import get_db_session
from app.security.access_control import require_admin_role
from app.services.knowledge_admin_service import (
    get_admin_course_catalog,
    list_admin_courses,
    update_knowledge_point,
)

router = APIRouter(prefix="/api/admin/knowledge", tags=["知识库管理"])


class KnowledgePointUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None)
    sort_order: int | None = None
    difficulty: int | None = Field(default=None, ge=1, le=5)
    importance: float | None = Field(default=None, ge=0, le=1)
    status: str | None = Field(default=None, description="active 或 inactive")
    prerequisites: list[str] | None = None


@router.get("/courses")
async def list_courses(request: Request):
    require_admin_role(request)
    async with get_db_session() as session:
        courses = await list_admin_courses(session)
    return {"code": 0, "data": {"courses": courses}}


@router.get("/courses/{course_id}/catalog")
async def get_course_catalog(
    request: Request,
    course_id: str,
    version_id: str | None = Query(default=None, max_length=40),
):
    require_admin_role(request)
    async with get_db_session() as session:
        catalog = await get_admin_course_catalog(session, course_id, version_id)
    return {"code": 0, "data": catalog}


@router.patch("/points/{point_id}")
async def patch_knowledge_point(request: Request, point_id: str, body: KnowledgePointUpdateRequest):
    require_admin_role(request)
    payload = body.model_dump(exclude_unset=True)
    if not payload:
        raise HTTPException(status_code=422, detail="请至少提供一个需要更新的字段")
    async with get_db_session() as session:
        updated = await update_knowledge_point(session, point_id, payload)
    return {"code": 0, "message": "知识点已保存", "data": updated}
