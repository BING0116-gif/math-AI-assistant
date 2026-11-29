"""内容导入保留策略（存储治理）。

导入链路的数据只增不减会长期吃磁盘：原始 PDF（每批 MB 级）是最大头，
AI 分析运行的大 payload（analysis_json/verifier_json）次之。本模块提供
幂等的清理动作，由 APScheduler 每日调用：

- 源文件清理：failed 批次或「全部候选已拒绝」的 parsed 批次，超过
  CONTENT_RETENTION_DAYS 后删除磁盘源文件；DB 元数据（sha256/页码/审计）
  全部保留，SourceDocument.status 置 file_purged。已发布/进行中的批次不动。
- 分析运行瘦身：created_at 超过保留期的 run，每个 candidate 保留最新
  CONTENT_ANALYSIS_RUN_KEEP 次 + 已被人工采纳（approved）的 run；其余 run
  截断 analysis_json/verifier_json 大 payload，保留 gate/attempt/处置等审计
  骨架。parent_run_id 自引用 RESTRICT 使旧 run 无法物理删除，截断是当前
  schema 下唯一安全的瘦身方式。
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import select

from app.config.settings import settings
from app.data.database import get_db_session
from app.data.models import ContentAIAnalysisRun, ContentImportCandidate, ImportBatch, SourceDocument

logger = logging.getLogger(__name__)


def _now() -> datetime:
    return datetime.now(timezone.utc)


async def cleanup_expired_import_assets() -> dict:
    """执行一轮内容导入资产清理；返回统计供日志/指标使用。幂等可重复执行。"""
    retention_days = max(1, settings.CONTENT_RETENTION_DAYS)
    keep_runs = max(1, settings.CONTENT_ANALYSIS_RUN_KEEP)
    threshold = _now() - timedelta(days=retention_days)
    summary = {"source_files_purged": 0, "analysis_runs_truncated": 0, "skipped_missing_files": 0}

    # 1) 可清理批次：failed / 全部候选已拒绝的 parsed 批次，且超过保留期
    async with get_db_session() as db:
        batches = (
            await db.execute(
                select(ImportBatch, SourceDocument)
                .join(SourceDocument, ImportBatch.source_document_id == SourceDocument.id)
                .where(ImportBatch.created_at < threshold)
                .where(ImportBatch.status.in_(("failed", "parsed")))
                .where(SourceDocument.status == "active")
                .where(SourceDocument.mime_type == "application/pdf")
            )
        ).all()
        for batch, doc in batches:
            if batch.status == "parsed":
                # parsed 批次只有全部候选被拒绝才可清理
                statuses = (
                    await db.execute(
                        select(ContentImportCandidate.status).where(
                            ContentImportCandidate.import_batch_id == batch.id
                        )
                    )
                ).scalars().all()
                if statuses and any(s != "rejected" for s in statuses):
                    continue
            path = Path(settings.CONTENT_STORAGE_ROOT) / doc.storage_key
            if not path.is_file():
                summary["skipped_missing_files"] += 1
                continue
            try:
                path.unlink()
            except OSError as exc:
                logger.warning("清理源文件失败 %s: %s", path, exc)
                continue
            doc.status = "file_purged"
            summary["source_files_purged"] += 1
        await db.commit()

    # 2) 过期分析运行瘦身：保留每个 candidate 最新 KEEP 次 + approved；其余截断大 payload
    async with get_db_session() as db:
        candidates = (
            await db.execute(
                select(ContentAIAnalysisRun.candidate_id)
                .where(ContentAIAnalysisRun.created_at < threshold)
                .where(ContentAIAnalysisRun.analysis_json.is_not(None))
                .distinct()
            )
        ).scalars().all()
        for candidate_id in candidates:
            runs = (
                await db.execute(
                    select(ContentAIAnalysisRun)
                    .where(ContentAIAnalysisRun.candidate_id == candidate_id)
                    .order_by(ContentAIAnalysisRun.attempt_no.desc())
                )
            ).scalars().all()
            keep_ids = {
                run.id
                for run in runs[:keep_runs]
                if run.analysis_json is not None or run.verifier_json is not None
            }
            keep_ids |= {
                run.id for run in runs if run.human_disposition == "approved"
            }
            for run in runs:
                if run.id in keep_ids:
                    continue
                if run.analysis_json is None and run.verifier_json is None:
                    continue
                run.analysis_json = None
                run.verifier_json = None
                summary["analysis_runs_truncated"] += 1
        await db.commit()

    if summary["source_files_purged"] or summary["analysis_runs_truncated"]:
        logger.info("内容导入保留策略执行: %s", summary)
    return summary
