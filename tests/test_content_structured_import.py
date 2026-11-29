"""结构化批量导入（CSV/JSON）+ 内容保留策略 回归测试。"""

import pytest
from datetime import datetime, timedelta, timezone
from sqlalchemy import event
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.data.models import Base, ContentAIAnalysisRun, ContentImportCandidate, ImportBatch, SourceDocument
from app.services.document_parser import ContentParseError
from app.services.content_structured_import import (
    StructuredImportService,
    normalize_stem,
    parse_structured_file,
)


@pytest.fixture
def engine():
    eng = create_async_engine("sqlite+aiosqlite:///:memory:")

    @event.listens_for(eng.sync_engine, "connect")
    def _fk(dbapi_connection, _):
        dbapi_connection.execute("PRAGMA foreign_keys=ON")

    return eng


@pytest.fixture
def session_factory(engine):
    return async_sessionmaker(engine, expire_on_commit=False)


@pytest.fixture
def patch_global_session_factory(session_factory, monkeypatch):
    import app.data.database as db
    monkeypatch.setattr(db, "async_session_factory", session_factory)
    yield session_factory


@pytest.fixture
def patch_storage_root(tmp_path, monkeypatch):
    from app.config.settings import settings
    root = tmp_path / "runtime" / "content"
    monkeypatch.setattr(settings, "CONTENT_STORAGE_ROOT", str(root))
    return root


KNOWN_CODES = {"KP1.1", "KP2.3", "KP3.2"}


@pytest.fixture
def patch_known_codes(monkeypatch):
    async def _known(self):
        return KNOWN_CODES

    monkeypatch.setattr(StructuredImportService, "_load_known_codes", _known)


@pytest.fixture
def patch_no_existing_questions(monkeypatch):
    async def _empty(self):
        return set()

    monkeypatch.setattr(StructuredImportService, "_load_existing_stems", _empty)


def make_csv(rows):
    header = "stem,type,options,answer,analysis,knowledge_point_codes,difficulty,question_number\n"
    body = "".join(row + "\n" for row in rows)
    return (header + body).encode("utf-8")


VALID_CHOICE = [
    "求 lim(x->0) sin(x)/x 的值。,choice,A=1;B=0;C=-1;D=不存在,A,重要极限,KP1.1,2,1",
]
VALID_JUDGE = [
    "函数 f(x)=x^2 在 x=0 处取得极小值。,judge,,错,在 x=0 处 f'=0 但不变号,KP2.3,1,2",
]


class TestStructuredImport:
    pytestmark = pytest.mark.asyncio

    async def test_preview_reports_valid_rows(
        self, patch_global_session_factory, patch_known_codes, patch_no_existing_questions
    ):
        svc = StructuredImportService()
        report = await svc.preview("q.csv", make_csv(VALID_CHOICE + VALID_JUDGE))
        assert report["total_rows"] == 2
        assert report["valid_rows"] == 2
        assert report["supported_rows"] == 2  # choice 和 judge 都属于自动判分题型
        assert report["errors"] == []

    async def test_missing_answer_rejected(
        self, patch_global_session_factory, patch_known_codes, patch_no_existing_questions
    ):
        svc = StructuredImportService()
        rows = VALID_CHOICE + ["求 lim(x->1) (x^2-1)/(x-1) 的极限。,numeric_fill,,,kp 提示留空,KP1.1,3,3"]
        report = await svc.preview("q.csv", make_csv(rows))
        # numeric_fill 缺答案 → 该行报错
        assert report["invalid_rows"] == 1
        assert any(e["field"] == "answer" for e in report["errors"])

    async def test_unknown_kp_code_rejected(
        self, patch_global_session_factory, patch_known_codes, patch_no_existing_questions
    ):
        svc = StructuredImportService()
        rows = VALID_CHOICE + ["另一道极限题。,choice,A=1;B=2;C=3;D=4,A,,KP9.9,2,2"]
        report = await svc.preview("q.csv", make_csv(rows))
        assert report["invalid_rows"] == 1
        assert any("KP9.9" in e["message"] for e in report["errors"])

    async def test_in_batch_duplicate_rejected(
        self, patch_global_session_factory, patch_known_codes, patch_no_existing_questions
    ):
        svc = StructuredImportService()
        report = await svc.preview("q.csv", make_csv(VALID_CHOICE * 2))
        assert report["valid_rows"] == 1
        assert report["invalid_rows"] == 1
        assert any("重复" in e["message"] for e in report["errors"])

    async def test_create_import_persists_candidates(
        self, engine, session_factory, patch_global_session_factory,
        patch_storage_root, patch_known_codes, patch_no_existing_questions,
    ):
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        svc = StructuredImportService()
        batch, report, created = await svc.create_import(
            admin_user_id="admin-1",
            filename="q.csv",
            content=make_csv(VALID_CHOICE + VALID_JUDGE),
            idempotency_key="batch-1",
        )
        assert created is True
        assert batch.status == "parsed"
        assert batch.parser_name == "structured"
        assert report["valid_rows"] == 2
        # 源文件存档
        assert batch.stats["parser_mode"] == "structured"
        # 直接查询校验候选字段
        from sqlalchemy import select
        async with session_factory() as db:
            cands = (
                await db.execute(
                    select(ContentImportCandidate)
                    .where(ContentImportCandidate.import_batch_id == batch.id)
                    .order_by(ContentImportCandidate.candidate_index)
                )
            ).scalars().all()
            assert len(cands) == 2
            choice_cand, judge_cand = cands
            assert choice_cand.supported is True
            assert judge_cand.supported is True  # judge 属于自动判分题型
            assert choice_cand.options and choice_cand.options[0]["id"] == "A"
            assert choice_cand.original_answer == "A"
            assert judge_cand.original_answer == "错"
            assert choice_cand.suggested_knowledge_point_codes == ["KP1.1"]
            assert choice_cand.detected_question_type == "choice"

    async def test_create_import_idempotent(
        self, engine, session_factory, patch_global_session_factory,
        patch_storage_root, patch_known_codes, patch_no_existing_questions,
    ):
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        svc = StructuredImportService()
        batch1, _, created1 = await svc.create_import(
            admin_user_id="admin-1", filename="q.csv",
            content=make_csv(VALID_CHOICE), idempotency_key="key-x",
        )
        batch2, _, created2 = await svc.create_import(
            admin_user_id="admin-1", filename="q.csv",
            content=make_csv(VALID_CHOICE), idempotency_key="key-x",
        )
        assert created1 is True and created2 is False
        assert batch2.id == batch1.id

    async def test_json_format_supported(
        self, patch_global_session_factory, patch_known_codes, patch_no_existing_questions
    ):
        import json
        svc = StructuredImportService()
        data = [{
            "stem": "判断：0 的导数存在。",
            "type": "judge",
            "answer": "对",
            "knowledge_point_codes": ["KP2.3"],
        }]
        report = await svc.preview("q.json", json.dumps(data, ensure_ascii=False).encode("utf-8"))
        assert report["valid_rows"] == 1

    async def test_rejects_unsupported_file_type(self):
        with pytest.raises(ContentParseError):
            parse_structured_file("q.pdf", b"%PDF-1.4 fake")


class TestRetention:
    pytestmark = pytest.mark.asyncio

    async def _seed(self, engine, session_factory):
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    async def test_failed_batch_source_file_purged(
        self, engine, session_factory, patch_global_session_factory, patch_storage_root, monkeypatch
    ):
        from app.config.settings import settings
        from app.services.content_retention import cleanup_expired_import_assets
        from pathlib import Path
        await self._seed(engine, session_factory)
        old = datetime.now(timezone.utc) - timedelta(days=400)

        src = Path(settings.CONTENT_STORAGE_ROOT) / "originals" / "old.pdf"
        src.parent.mkdir(parents=True, exist_ok=True)
        src.write_bytes(b"%PDF-1.4 old")
        async with session_factory() as db:
            doc = SourceDocument(
                original_filename="old.pdf", storage_key="originals/old.pdf",
                sha256="a" * 64, mime_type="application/pdf", size_bytes=12,
                created_by="admin-1", status="active",
            )
            db.add(doc)
            await db.flush()
            db.add(ImportBatch(
                source_document_id=doc.id, status="failed", parser_name="quick",
                parser_version="", created_by="admin-1", created_at=old,
            ))
            await db.commit()
            doc_id = doc.id

        summary = await cleanup_expired_import_assets()
        assert summary["source_files_purged"] == 1
        assert not src.exists()
        async with session_factory() as db:
            fresh = await db.get(SourceDocument, doc_id)
        assert fresh.status == "file_purged"  # 元数据与审计骨架保留

    async def test_parsed_batch_with_active_candidates_not_purged(
        self, engine, session_factory, patch_global_session_factory, patch_storage_root
    ):
        from app.config.settings import settings
        from app.services.content_retention import cleanup_expired_import_assets
        from pathlib import Path
        await self._seed(engine, session_factory)
        old = datetime.now(timezone.utc) - timedelta(days=400)
        src = Path(settings.CONTENT_STORAGE_ROOT) / "originals" / "live.pdf"
        src.parent.mkdir(parents=True, exist_ok=True)
        src.write_bytes(b"%PDF-1.4 live")
        async with session_factory() as db:
            doc = SourceDocument(
                original_filename="live.pdf", storage_key="originals/live.pdf",
                sha256="b" * 64, mime_type="application/pdf", size_bytes=12,
                created_by="admin-1", status="active",
            )
            db.add(doc)
            await db.flush()
            batch = ImportBatch(
                source_document_id=doc.id, status="parsed", parser_name="quick",
                parser_version="", created_by="admin-1", created_at=old,
            )
            db.add(batch)
            await db.flush()
            db.add(ContentImportCandidate(
                import_batch_id=batch.id, candidate_index=1,
                raw_parsed_content="题干", stem="题干", status="parsed",
            ))
            await db.commit()

        summary = await cleanup_expired_import_assets()
        assert summary["source_files_purged"] == 0
        assert src.exists()

    async def test_old_analysis_runs_truncated_keep_latest_and_approved(
        self, engine, session_factory, patch_global_session_factory, patch_storage_root,
        monkeypatch,
    ):
        from app.config.settings import settings
        from app.services.content_retention import cleanup_expired_import_assets
        await self._seed(engine, session_factory)
        monkeypatch.setattr(settings, "CONTENT_ANALYSIS_RUN_KEEP", 3)
        old = datetime.now(timezone.utc) - timedelta(days=400)

        async with session_factory() as db:
            doc = SourceDocument(
                original_filename="s.pdf", storage_key="originals/s.pdf",
                sha256="c" * 64, mime_type="application/pdf", size_bytes=12,
                created_by="admin-1", status="active",
            )
            db.add(doc)
            await db.flush()
            batch = ImportBatch(
                source_document_id=doc.id, status="parsed", parser_name="structured",
                parser_version="", created_by="admin-1", created_at=old,
            )
            db.add(batch)
            await db.flush()
            cand = ContentImportCandidate(
                import_batch_id=batch.id, candidate_index=1,
                raw_parsed_content="题干", stem="题干", status="parsed",
            )
            db.add(cand)
            await db.flush()
            # 5 次旧运行：attempt 1..5；attempt 2 被人工 approved
            run_ids = []
            for i in range(1, 6):
                run = ContentAIAnalysisRun(
                    candidate_id=cand.id, provider="deepseek", status="pass",
                    gate="PASS" if i > 1 else "DOUBTFUL",
                    analysis_json={"analysis": f"v{i}" * 100},
                    attempt_no=i,
                    human_disposition="approved" if i == 2 else None,
                    created_at=old,
                )
                db.add(run)
                await db.flush()
                run_ids.append(run.id)
            await db.commit()

        summary = await cleanup_expired_import_assets()
        assert summary["analysis_runs_truncated"] == 1  # 保留最新 3 次(4,5) + approved(2)，attempt 1 被截断
        async with session_factory() as db:
            r1 = await db.get(ContentAIAnalysisRun, run_ids[0])
            r2 = await db.get(ContentAIAnalysisRun, run_ids[1])
            r5 = await db.get(ContentAIAnalysisRun, run_ids[4])
        assert r1.analysis_json is None   # 老且未采纳 → 截断
        assert r2.analysis_json is not None  # approved → 保留
        assert r5.analysis_json is not None  # 最新 3 次 → 保留
        # 审计骨架仍在
        assert r1.gate == "DOUBTFUL" and r1.attempt_no == 1
