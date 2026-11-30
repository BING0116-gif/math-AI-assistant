from contextlib import asynccontextmanager

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api import admin_knowledge_api
from app.data.models import Base, Chapter, Course, KnowledgePoint
from app.services.knowledge_catalog import get_published_course_tree
from app.services.knowledge_seed import seed_phase_one_calculus


@pytest_asyncio.fixture
async def engine():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")

    @event.listens_for(engine.sync_engine, "connect")
    def enable_foreign_keys(dbapi_connection, _):
        dbapi_connection.execute("PRAGMA foreign_keys=ON")

    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    try:
        yield engine
    finally:
        await engine.dispose()


@pytest_asyncio.fixture
async def db_session(engine):
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    async with session_factory() as session:
        yield session
        await session.rollback()


@pytest_asyncio.fixture
async def seeded_catalog(db_session):
    course = await seed_phase_one_calculus(db_session)
    await db_session.commit()
    await db_session.refresh(course)
    return course


def _build_test_app(engine, *, role="admin", user_id="admin-1"):
    app = FastAPI()
    app.include_router(admin_knowledge_api.router)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    @asynccontextmanager
    async def override_get_db_session():
        async with session_factory() as session:
            try:
                yield session
                await session.commit()
            except Exception:
                await session.rollback()
                raise

    @app.middleware("http")
    async def inject_user(request, call_next):
        request.state.current_user = type("User", (), {"id": user_id, "role": role})()
        return await call_next(request)

    # admin_knowledge_api imports get_db_session directly; patch the symbol it uses.
    app.state._override_get_db_session = override_get_db_session
    return app, override_get_db_session


@pytest_asyncio.fixture
async def client(engine, monkeypatch):
    app, override_get_db_session = _build_test_app(engine, role="admin")
    monkeypatch.setattr(admin_knowledge_api, "get_db_session", override_get_db_session)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


def _tree_points(chapters):
    for chapter in chapters:
        yield from chapter["knowledge_points"]
        yield from _tree_points(chapter["children"])


async def _first_published_point(db_session, course_id):
    course = await db_session.get(Course, course_id)
    version_id = course.default_version_id
    return (
        await db_session.execute(
            select(KnowledgePoint)
            .join(Chapter, Chapter.id == KnowledgePoint.chapter_id)
            .where(
                KnowledgePoint.course_id == course_id,
                KnowledgePoint.version_id == version_id,
                KnowledgePoint.status == "active",
                Chapter.status == "published",
            )
            .order_by(KnowledgePoint.sort_order, KnowledgePoint.id)
        )
    ).scalars().first()


async def _any_two_other_points(db_session, course_id, exclude_point_id):
    course = await db_session.get(Course, course_id)
    rows = (
        await db_session.execute(
            select(KnowledgePoint)
            .where(
                KnowledgePoint.course_id == course_id,
                KnowledgePoint.version_id == course.default_version_id,
                KnowledgePoint.id != exclude_point_id,
            )
            .order_by(KnowledgePoint.sort_order, KnowledgePoint.id)
        )
    ).scalars().all()
    return rows[0], rows[1]


@pytest.mark.asyncio
async def test_admin_courses_requires_admin_role(engine, seeded_catalog, monkeypatch):
    app, override_get_db_session = _build_test_app(engine, role="student", user_id="stu-1")
    monkeypatch.setattr(admin_knowledge_api, "get_db_session", override_get_db_session)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        resp = await ac.get("/api/admin/knowledge/courses")
    assert resp.status_code == 403
    assert "管理员" in (resp.json().get("detail") or "")


@pytest.mark.asyncio
async def test_list_courses_and_catalog_for_admin(client, seeded_catalog):
    resp = await client.get("/api/admin/knowledge/courses")
    assert resp.status_code == 200
    body = resp.json()
    assert body["code"] == 0
    courses = body["data"]["courses"]
    assert any(c["id"] == seeded_catalog.id for c in courses)

    resp = await client.get(f"/api/admin/knowledge/courses/{seeded_catalog.id}/catalog")
    assert resp.status_code == 200
    catalog = resp.json()["data"]
    assert catalog["course"]["id"] == seeded_catalog.id
    assert catalog["version"]["status"] == "published"
    assert catalog["chapters"]
    assert catalog["chapters"][0]["knowledge_points"]
    assert catalog["point_options"]


@pytest.mark.asyncio
async def test_update_knowledge_point_persists_and_visible_to_student_catalog(client, db_session, seeded_catalog):
    point = await _first_published_point(db_session, seeded_catalog.id)
    assert point is not None
    other = (
        await db_session.execute(
            select(KnowledgePoint).where(
                KnowledgePoint.course_id == seeded_catalog.id,
                KnowledgePoint.version_id == point.version_id,
                KnowledgePoint.id != point.id,
            )
        )
    ).scalars().first()
    assert other is not None

    payload = {
        "name": "函数定义（管理员已更新）",
        "description": "用于演示的知识点描述更新",
        "sort_order": point.sort_order + 10,
        "difficulty": 4,
        "importance": 0.9,
        "status": "active",
        "prerequisites": [other.code],
    }
    resp = await client.patch(f"/api/admin/knowledge/points/{point.id}", json=payload)
    assert resp.status_code == 200
    body = resp.json()
    assert body["code"] == 0
    assert body["data"]["name"] == payload["name"]
    assert body["data"]["description"] == payload["description"]
    assert body["data"]["prerequisites"] == [other.code]
    assert "保存" in (body.get("message") or "")

    await db_session.refresh(point)
    assert point.name == payload["name"]
    assert point.prerequisites == [other.code]

    tree = await get_published_course_tree(db_session, seeded_catalog.id)
    visible = next(kp for kp in _tree_points(tree["chapters"]) if kp["id"] == point.id)
    assert visible["name"] == payload["name"]
    assert visible["prerequisites"] == [other.code]


@pytest.mark.asyncio
async def test_update_knowledge_point_inactive_hides_from_student_catalog(client, db_session, seeded_catalog):
    point = await _first_published_point(db_session, seeded_catalog.id)
    assert point is not None
    resp = await client.patch(f"/api/admin/knowledge/points/{point.id}", json={"status": "inactive"})
    assert resp.status_code == 200
    await db_session.refresh(point)
    assert point.status == "inactive"

    tree = await get_published_course_tree(db_session, seeded_catalog.id)
    visible_ids = {kp["id"] for kp in _tree_points(tree["chapters"])}
    assert point.id not in visible_ids


@pytest.mark.asyncio
async def test_rejects_nonexistent_and_cyclic_prerequisites(client, db_session, seeded_catalog):
    point = await _first_published_point(db_session, seeded_catalog.id)
    assert point is not None
    a, b = await _any_two_other_points(db_session, seeded_catalog.id, point.id)

    resp = await client.patch(
        f"/api/admin/knowledge/points/{point.id}",
        json={"prerequisites": ["not-exists-code"]},
    )
    assert resp.status_code == 422
    assert "不存在" in (resp.json().get("detail") or "")

    # Remove seed dependencies so only the final edge closes this cycle.
    for node in (point, a, b):
        resp = await client.patch(f"/api/admin/knowledge/points/{node.id}", json={"prerequisites": []})
        assert resp.status_code == 200

    # Create A -> point -> B -> A.
    resp = await client.patch(f"/api/admin/knowledge/points/{a.id}", json={"prerequisites": [point.code]})
    assert resp.status_code == 200
    resp = await client.patch(f"/api/admin/knowledge/points/{b.id}", json={"prerequisites": [a.code]})
    assert resp.status_code == 200
    resp = await client.patch(f"/api/admin/knowledge/points/{point.id}", json={"prerequisites": [b.code]})
    assert resp.status_code == 422
    assert "循环" in (resp.json().get("detail") or "")


@pytest.mark.asyncio
async def test_rejects_invalid_fields_and_empty_payload(client, db_session, seeded_catalog):
    point = await _first_published_point(db_session, seeded_catalog.id)
    assert point is not None

    resp = await client.patch(f"/api/admin/knowledge/points/{point.id}", json={})
    assert resp.status_code == 422

    resp = await client.patch(f"/api/admin/knowledge/points/{point.id}", json={"name": "   "})
    assert resp.status_code == 422
    assert "不能为空" in (resp.json().get("detail") or "")

    resp = await client.patch(f"/api/admin/knowledge/points/{point.id}", json={"difficulty": 9})
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_rejects_unknown_course_and_point(client, seeded_catalog):
    resp = await client.get("/api/admin/knowledge/courses/not-a-course/catalog")
    assert resp.status_code == 404

    resp = await client.patch("/api/admin/knowledge/points/not-a-point", json={"name": "x"})
    assert resp.status_code == 404
