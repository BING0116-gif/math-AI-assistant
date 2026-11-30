"""Admin operations for knowledge catalog points (MVP).

Intentionally scoped: list/manage points and prerequisites in existing catalog
versions without schema changes or version publish workflow changes.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime, timezone

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.data.models import Chapter, Course, KnowledgeGraphVersion, KnowledgePoint


ALLOWED_POINT_STATUSES = {"active", "inactive"}


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


async def list_admin_courses(session: AsyncSession) -> list[dict]:
    courses = list(
        (
            await session.execute(
                select(Course)
                .options(selectinload(Course.versions))
                .where(Course.status == "active")
                .order_by(Course.name)
            )
        )
        .scalars()
        .all()
    )
    result: list[dict] = []
    for course in courses:
        versions = sorted(course.versions or [], key=lambda v: (v.created_at or _utcnow(), v.version))
        default_version = next((v for v in versions if v.id == course.default_version_id), None)
        result.append(
            {
                "id": course.id,
                "code": course.code,
                "name": course.name,
                "subject": course.subject,
                "status": course.status,
                "default_version_id": course.default_version_id,
                "default_version": version_summary(default_version) if default_version else None,
                "versions": [version_summary(v) for v in versions],
            }
        )
    return result


def version_summary(version: KnowledgeGraphVersion | None) -> dict | None:
    if version is None:
        return None
    return {
        "id": version.id,
        "version": version.version,
        "name": version.name,
        "status": version.status,
        "published_at": version.published_at,
    }


async def get_manage_version(session: AsyncSession, course_id: str, version_id: str | None = None) -> KnowledgeGraphVersion:
    course = await session.get(Course, course_id)
    if course is None or course.status != "active":
        raise HTTPException(status_code=404, detail="未找到课程")
    resolved_version_id = version_id or course.default_version_id
    if not resolved_version_id:
        raise HTTPException(status_code=400, detail="该课程尚未配置可管理的版本")
    version = await session.get(KnowledgeGraphVersion, resolved_version_id)
    if version is None or version.course_id != course.id:
        raise HTTPException(status_code=404, detail="未找到知识图谱版本")
    return version


async def get_admin_course_catalog(session: AsyncSession, course_id: str, version_id: str | None = None) -> dict:
    course = await session.get(Course, course_id)
    if course is None or course.status != "active":
        raise HTTPException(status_code=404, detail="未找到课程")
    version = await get_manage_version(session, course_id, version_id)
    chapters = list(
        (
            await session.execute(
                select(Chapter)
                .where(Chapter.course_id == course.id, Chapter.version_id == version.id)
                .order_by(Chapter.sort_order, Chapter.code)
            )
        )
        .scalars()
        .all()
    )
    points = list(
        (
            await session.execute(
                select(KnowledgePoint)
                .where(KnowledgePoint.course_id == course.id, KnowledgePoint.version_id == version.id)
                .order_by(KnowledgePoint.sort_order, KnowledgePoint.code)
            )
        )
        .scalars()
        .all()
    )
    points_by_chapter: dict[str, list[dict]] = {}
    for point in points:
        points_by_chapter.setdefault(point.chapter_id, []).append(point_to_admin_dict(point))

    chapter_nodes = [
        {
            "id": chapter.id,
            "code": chapter.code,
            "name": chapter.name,
            "description": chapter.description or "",
            "sort_order": chapter.sort_order,
            "level": chapter.level,
            "status": chapter.status,
            "parent_id": chapter.parent_id,
            "knowledge_points": points_by_chapter.get(chapter.id, []),
        }
        for chapter in chapters
    ]
    return {
        "course": {
            "id": course.id,
            "code": course.code,
            "name": course.name,
            "subject": course.subject,
            "default_version_id": course.default_version_id,
        },
        "version": version_summary(version),
        "chapters": chapter_nodes,
        "point_options": [
            {"id": p.id, "code": p.code, "name": p.name, "chapter_id": p.chapter_id, "status": p.status}
            for p in points
        ],
    }


def point_to_admin_dict(point: KnowledgePoint) -> dict:
    return {
        "id": point.id,
        "code": point.code,
        "name": point.name,
        "description": point.description or "",
        "chapter_id": point.chapter_id,
        "course_id": point.course_id,
        "version_id": point.version_id,
        "aliases": list(point.aliases or []),
        "learning_objectives": list(point.learning_objectives or []),
        "common_errors": list(point.common_errors or []),
        "key_concepts": list(point.key_concepts or []),
        "key_formulas": list(point.key_formulas or []),
        "exam_focuses": list(point.exam_focuses or []),
        "prerequisites": list(point.prerequisites or []),
        "related": list(point.related or []),
        "difficulty": point.difficulty,
        "importance": point.importance,
        "sort_order": point.sort_order,
        "status": point.status,
        "updated_at": point.updated_at,
    }


def _normalize_code_list(values: Iterable[str] | None, *, field_name: str, max_items: int = 100) -> list[str]:
    if values is None:
        return []
    if not isinstance(values, list):
        raise HTTPException(status_code=422, detail=f"{field_name} 格式不正确，应为字符串数组")
    normalized: list[str] = []
    seen: set[str] = set()
    for raw in values:
        if not isinstance(raw, str):
            raise HTTPException(status_code=422, detail=f"{field_name} 中包含非字符串值")
        code = raw.strip()
        if not code:
            continue
        if len(code) > 100:
            raise HTTPException(status_code=422, detail=f"{field_name} 中存在过长的知识点编码")
        if code in seen:
            continue
        seen.add(code)
        normalized.append(code)
    if len(normalized) > max_items:
        raise HTTPException(status_code=422, detail=f"{field_name} 数量不能超过 {max_items} 个")
    return normalized


def _validate_prerequisite_graph(version_points: list[KnowledgePoint], target_code: str, new_prerequisites: list[str]) -> None:
    codes = {p.code for p in version_points}
    if target_code in new_prerequisites:
        raise HTTPException(status_code=422, detail="先修关系不能包含当前知识点自身")
    unknown = [code for code in new_prerequisites if code not in codes]
    if unknown:
        raise HTTPException(status_code=422, detail=f"先修知识点不存在：{', '.join(unknown)}")

    graph: dict[str, list[str]] = {}
    for point in version_points:
        prereqs = list(point.prerequisites or [])
        if point.code == target_code:
            prereqs = list(new_prerequisites)
        graph[point.code] = [code for code in prereqs if code in codes]

    visiting: set[str] = set()
    visited: set[str] = set()

    def visit(code: str) -> None:
        if code in visited:
            return
        if code in visiting:
            raise HTTPException(status_code=422, detail="先修关系存在循环依赖，请调整后重试")
        visiting.add(code)
        for dep in graph.get(code, []):
            visit(dep)
        visiting.remove(code)
        visited.add(code)

    for code in graph:
        visit(code)


async def update_knowledge_point(session: AsyncSession, point_id: str, payload: dict) -> dict:
    point = await session.get(KnowledgePoint, point_id)
    if point is None:
        raise HTTPException(status_code=404, detail="未找到知识点")

    # Load version scope for ownership/prereq validation.
    version = await session.get(KnowledgeGraphVersion, point.version_id)
    course = await session.get(Course, point.course_id)
    chapter = await session.get(Chapter, point.chapter_id)
    if version is None or course is None or chapter is None:
        raise HTTPException(status_code=400, detail="知识点归属信息不完整，无法编辑")
    if version.course_id != course.id or chapter.course_id != course.id or chapter.version_id != version.id:
        raise HTTPException(status_code=400, detail="知识点归属校验失败，拒绝保存")

    if "name" in payload:
        name = payload.get("name")
        if not isinstance(name, str) or not name.strip():
            raise HTTPException(status_code=422, detail="知识点名称不能为空")
        name = name.strip()
        if len(name) > 200:
            raise HTTPException(status_code=422, detail="知识点名称不能超过 200 个字符")
        point.name = name

    if "description" in payload:
        description = payload.get("description")
        if description is None:
            description = ""
        if not isinstance(description, str):
            raise HTTPException(status_code=422, detail="知识点描述格式不正确")
        point.description = description.strip()

    if "sort_order" in payload:
        sort_order = payload.get("sort_order")
        if sort_order is None or isinstance(sort_order, bool):
            raise HTTPException(status_code=422, detail="排序值必须是整数")
        try:
            sort_order_int = int(sort_order)
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=422, detail="排序值必须是整数") from exc
        if sort_order_int < -9999 or sort_order_int > 99999:
            raise HTTPException(status_code=422, detail="排序值超出允许范围")
        point.sort_order = sort_order_int

    if "difficulty" in payload and payload.get("difficulty") is not None:
        difficulty = payload.get("difficulty")
        try:
            difficulty_int = int(difficulty)
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=422, detail="难度必须是 1-5 的整数") from exc
        if difficulty_int < 1 or difficulty_int > 5:
            raise HTTPException(status_code=422, detail="难度必须在 1 到 5 之间")
        point.difficulty = difficulty_int

    if "importance" in payload and payload.get("importance") is not None:
        importance = payload.get("importance")
        try:
            importance_float = float(importance)
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=422, detail="重要度必须是 0 到 1 之间的数字") from exc
        if importance_float < 0 or importance_float > 1:
            raise HTTPException(status_code=422, detail="重要度必须在 0 到 1 之间")
        point.importance = importance_float

    if "status" in payload and payload.get("status") is not None:
        status = payload.get("status")
        if not isinstance(status, str) or status not in ALLOWED_POINT_STATUSES:
            raise HTTPException(status_code=422, detail="知识点状态仅支持启用(active)或停用(inactive)")
        point.status = status

    if "prerequisites" in payload:
        prerequisites = _normalize_code_list(payload.get("prerequisites"), field_name="先修关系")
        version_points = list(
            (
                await session.execute(
                    select(KnowledgePoint).where(KnowledgePoint.version_id == point.version_id)
                )
            )
            .scalars()
            .all()
        )
        _validate_prerequisite_graph(version_points, point.code, prerequisites)
        point.prerequisites = prerequisites

    point.updated_at = _utcnow()
    await session.flush()
    return point_to_admin_dict(point)
