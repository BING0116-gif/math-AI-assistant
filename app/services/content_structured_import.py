"""结构化题目批量导入服务（CSV / JSON）。

把结构化题目行直接落为 ContentImportCandidate，跳过 PDF 解析任务，
完整复用既有审核 → AI 分析 → 发布管线。

不变量：
- 上传文件本身作为 SourceDocument 存档，provenance 不断链。
- 知识点 code 必须属于系统已知集合；自动判分题型答案必填。
- 逐行校验失败只影响该行并写入报告，不阻塞合法行（dry-run 可先看全量报告）。
- 去重：批内归一化题干哈希 + 与正式 Question 表归一化题干精确匹配；
  向量语义查重沿用 question_dedup，仅在发布前链路使用，不在导入侧阻塞。
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import logging
import re
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import select

from app.config.settings import settings
from app.data.database import get_db_session
from app.data.models import ContentImportCandidate, ImportBatch, Question, SourceDocument
from app.services.document_parser import ContentParseError, INVALID_PDF, PARSE_FAILED
from app.services.content_import import AUTO_GRADING_TYPES, SUPPORTED_TYPES

logger = logging.getLogger(__name__)

# CSV 列名（大小写不敏感）
COLUMN_ALIASES = {
    "stem": ("stem", "题干", "题目", "题干内容"),
    "type": ("type", "题型", "question_type"),
    "options": ("options", "选项"),
    "answer": ("answer", "答案", "标准答案"),
    "analysis": ("analysis", "解析", "详细解析", "solution"),
    "knowledge_point_codes": ("knowledge_point_codes", "知识点", "知识点编码", "kp_codes"),
    "difficulty": ("difficulty", "难度"),
    "question_number": ("question_number", "题号", "source_note"),
}

JUDGE_ANSWER_VALUES = {"对", "错", "正确", "错误", "t", "f", "true", "false", "a", "b", "√", "×"}

_WS_RE = re.compile(r"\s+")


def normalize_stem(text: str) -> str:
    """归一化题干：去首尾与压缩空白、全角空格。用于确定性查重。"""
    return _WS_RE.sub(" ", (text or "").replace("\u3000", " ")).strip().lower()


def _map_columns(header: List[str]) -> Dict[str, str]:
    """把表头映射到标准列名；返回 {标准名: 实际表头}。"""
    mapping: Dict[str, str] = {}
    lowered = {h.strip().lower(): h for h in header}
    for canonical, aliases in COLUMN_ALIASES.items():
        for alias in aliases:
            if alias.lower() in lowered:
                mapping[canonical] = lowered[alias.lower()]
                break
    return mapping


def _parse_csv(content: bytes) -> List[Dict[str, Any]]:
    text = content.decode("utf-8-sig")
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        raise ContentParseError(PARSE_FAILED, "CSV 缺少表头行")
    mapping = _map_columns(reader.fieldnames)
    missing = [c for c in ("stem", "type", "answer", "knowledge_point_codes") if c not in mapping]
    if missing:
        raise ContentParseError(
            PARSE_FAILED,
            f"CSV 缺少必填列: {', '.join(missing)}（表头需包含 stem/type/answer/knowledge_point_codes）",
        )
    rows: List[Dict[str, Any]] = []
    for raw in reader:
        row = {key: (raw.get(actual) or "").strip() for key, actual in mapping.items()}
        if any(row.values()):
            rows.append(row)
    return rows


def _parse_json_file(content: bytes) -> List[Dict[str, Any]]:
    try:
        data = json.loads(content.decode("utf-8-sig"))
    except json.JSONDecodeError as e:
        raise ContentParseError(PARSE_FAILED, f"JSON 解析失败: {e}") from e
    if not isinstance(data, list) or not all(isinstance(item, dict) for item in data):
        raise ContentParseError(PARSE_FAILED, "JSON 顶层必须是对象数组")
    return data


def parse_structured_file(filename: str, content: bytes) -> List[Dict[str, Any]]:
    """按扩展名解析 CSV / JSON 题目行；超限抛 INVALID_PDF 稳定错误。"""
    name = (filename or "").strip().lower()
    if not content:
        raise ContentParseError(INVALID_PDF, "文件内容为空")
    if len(content) > settings.CONTENT_MAX_UPLOAD_BYTES:
        raise ContentParseError(
            INVALID_PDF,
            f"文件超过大小上限 {settings.CONTENT_MAX_UPLOAD_BYTES // (1024 * 1024)}MB",
        )
    if name.endswith(".csv"):
        rows = _parse_csv(content)
    elif name.endswith(".json"):
        rows = _parse_json_file(content)
    else:
        raise ContentParseError(INVALID_PDF, "结构化导入仅支持 .csv / .json 文件")
    if not rows:
        raise ContentParseError(PARSE_FAILED, "文件中没有题目行")
    if len(rows) > settings.CONTENT_MAX_STRUCTURED_ROWS:
        raise ContentParseError(
            INVALID_PDF,
            f"单次导入最多 {settings.CONTENT_MAX_STRUCTURED_ROWS} 行，当前 {len(rows)} 行；请分批导入",
        )
    return rows


def _parse_options(raw: str) -> Tuple[Optional[List[Dict[str, str]]], Optional[str]]:
    """解析选项：JSON 数组或 "A=文本;B=文本" 形式。返回 (options, error)。"""
    text = (raw or "").strip()
    if not text:
        return None, None
    if text.startswith("["):
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            return None, "options JSON 无法解析"
        if not isinstance(data, list):
            return None, "options JSON 必须是数组"
        parsed = []
        for item in data:
            if not isinstance(item, dict):
                return None, "options 数组元素必须是对象"
            opt_id = str(item.get("id") or item.get("label") or "").strip()
            opt_text = str(item.get("text") or item.get("content") or "").strip()
            if not opt_id or not opt_text:
                return None, "options 元素缺少 id/text"
            parsed.append({"id": opt_id.upper(), "text": opt_text})
        return parsed, None
    parts = [p.strip() for p in re.split(r"[;；\n]", text) if p.strip()]
    parsed = []
    for part in parts:
        m = re.match(r"^([A-Da-d])\s*[=：:]\s*(.+)$", part)
        if not m:
            return None, f"选项格式无法解析: {part[:40]}（应为 A=文本 或 JSON 数组）"
        parsed.append({"id": m.group(1).upper(), "text": m.group(2).strip()})
    if len(parsed) < 2:
        return None, "选择题至少需要两个选项"
    return parsed, None


def _validate_answer(qtype: str, answer: str) -> Optional[str]:
    if not answer:
        return None  # 必填校验在调用方按题型判断
    if qtype == "judge":
        if answer.strip().lower() not in JUDGE_ANSWER_VALUES and answer.strip() not in {"对", "错", "正确", "错误", "√", "×"}:
            return f"判断题答案无法识别: {answer[:20]}（支持 对/错/正确/错误/T/F）"
    return None


def validate_row(
    idx: int,
    row: Dict[str, Any],
    known_codes: set,
    seen_stems: Dict[str, int],
    existing_stems: set,
) -> Tuple[List[Dict[str, str]], List[str], Optional[Dict[str, Any]]]:
    """校验单行。返回 (errors, warnings, candidate_fields)；errors 非空时该行拒绝。"""
    errors: List[Dict[str, str]] = []
    warnings: List[str] = []

    stem = str(row.get("stem") or "").strip()
    qtype = str(row.get("type") or row.get("question_type") or "").strip().lower()
    answer = str(row.get("answer") or "").strip()
    analysis = str(row.get("analysis") or "").strip()
    difficulty_raw = str(row.get("difficulty") or "").strip()
    question_number = str(row.get("question_number") or "").strip()

    if not stem:
        errors.append({"row": idx, "field": "stem", "message": "题干为空"})
    if len(stem) < 5:
        if stem:
            errors.append({"row": idx, "field": "stem", "message": "题干过短（<5 字符）"})
    if not qtype:
        errors.append({"row": idx, "field": "type", "message": "题型为空"})
    elif qtype not in SUPPORTED_TYPES:
        errors.append({
            "row": idx,
            "field": "type",
            "message": f"未知题型: {qtype}（支持: {', '.join(sorted(SUPPORTED_TYPES))}）",
        })

    options: Optional[List[Dict[str, str]]] = None
    options_raw = row.get("options")
    if isinstance(options_raw, list):
        # JSON 行的选项已是数组，直接规范化
        options = []
        for item in options_raw:
            if not isinstance(item, dict):
                errors.append({"row": idx, "field": "options", "message": "options 数组元素必须是对象"})
                break
            opt_id = str(item.get("id") or item.get("label") or "").strip().upper()
            opt_text = str(item.get("text") or item.get("content") or "").strip()
            if not opt_id or not opt_text:
                errors.append({"row": idx, "field": "options", "message": "options 元素缺少 id/text"})
                break
            options.append({"id": opt_id, "text": opt_text})
    elif qtype == "choice":
        options, opt_err = _parse_options(str(options_raw or ""))
        if opt_err:
            errors.append({"row": idx, "field": "options", "message": opt_err})
        elif options is not None and {o["id"] for o in options} != {"A", "B", "C", "D"}:
            errors.append({"row": idx, "field": "options", "message": "选择题选项必须覆盖 A/B/C/D"})

    if qtype in AUTO_GRADING_TYPES and not answer:
        errors.append({"row": idx, "field": "answer", "message": f"{qtype} 题型必须提供标准答案"})
    ans_err = _validate_answer(qtype, answer)
    if ans_err:
        errors.append({"row": idx, "field": "answer", "message": ans_err})

    kp_val = row.get("knowledge_point_codes") or row.get("kp_codes") or ""
    if isinstance(kp_val, list):
        codes = [str(c).strip() for c in kp_val if str(c).strip()]
    else:
        codes = [c for c in re.split(r"[,;，；\s]+", str(kp_val)) if c]
    if not codes:
        errors.append({"row": idx, "field": "knowledge_point_codes", "message": "知识点编码为空"})
    else:
        unknown = [c for c in codes if c not in known_codes]
        if unknown:
            errors.append({
                "row": idx,
                "field": "knowledge_point_codes",
                "message": f"未知知识点编码: {', '.join(unknown)}",
            })

    suggested_difficulty: Optional[int] = None
    if difficulty_raw:
        try:
            suggested_difficulty = int(difficulty_raw)
            if not 1 <= suggested_difficulty <= 5:
                raise ValueError
        except ValueError:
            errors.append({"row": idx, "field": "difficulty", "message": f"难度必须是 1-5 的整数: {difficulty_raw[:10]}"})

    # 批内 / 既有题库查重（确定性：归一化题干精确匹配）
    if stem and not errors:
        normalized = normalize_stem(stem)
        if normalized in seen_stems:
            errors.append({
                "row": idx,
                "field": "stem",
                "message": f"与本文件第 {seen_stems[normalized]} 行题目重复",
            })
        elif normalized in existing_stems:
            errors.append({"row": idx, "field": "stem", "message": "与题库中既有题目重复"})
        else:
            seen_stems[normalized] = idx

    if errors:
        return errors, warnings, None

    fields = {
        "stem": stem,
        "question_type": qtype,
        "options": options,
        "answer": answer,
        "analysis": analysis,
        "knowledge_point_codes": codes,
        "difficulty": suggested_difficulty,
        "question_number": question_number,
    }
    return errors, warnings, fields


class StructuredImportService:
    """CSV / JSON 题目批量导入。"""

    async def _load_known_codes(self) -> set:
        from app.data.models import KnowledgePoint

        async with get_db_session() as db:
            rows = (await db.execute(select(KnowledgePoint.code))).scalars().all()
            return {c for c in rows if c}

    async def _load_existing_stems(self) -> set:
        """题库现有归一化题干。题库增长后应改为哈希列/向量查重。"""
        async with get_db_session() as db:
            rows = (await db.execute(select(Question.stem))).scalars().all()
            return {normalize_stem(s) for s in rows if s}

    def _store_source_file(self, content: bytes, filename: str) -> str:
        root = Path(settings.CONTENT_STORAGE_ROOT)
        originals = root / "originals"
        originals.mkdir(parents=True, exist_ok=True)
        ext = ".csv" if filename.lower().endswith(".csv") else ".json"
        name = f"{uuid.uuid4().hex}{ext}"
        (originals / name).write_bytes(content)
        return f"originals/{name}"

    def _validate_all(
        self,
        rows: List[Dict[str, Any]],
        known_codes: set,
        existing_stems: set,
    ) -> Tuple[List[Dict[str, Any]], List[Dict[str, str]], List[str]]:
        seen_stems: Dict[str, int] = {}
        all_errors: List[Dict[str, str]] = []
        valid_fields: List[Dict[str, Any]] = []
        for idx, row in enumerate(rows, start=1):
            errors, warnings, fields = validate_row(idx, row, known_codes, seen_stems, existing_stems)
            all_errors.extend(errors)
            if fields is not None:
                fields["row"] = idx
                fields["warnings"] = warnings
                valid_fields.append(fields)
        return valid_fields, all_errors, []

    async def preview(
        self,
        filename: str,
        content: bytes,
    ) -> Dict[str, Any]:
        """dry-run：只校验并返回报告，不落库。"""
        rows = parse_structured_file(filename, content)
        known_codes = await self._load_known_codes()
        existing_stems = await self._load_existing_stems()
        valid_fields, errors, _ = self._validate_all(rows, known_codes, existing_stems)
        return {
            "total_rows": len(rows),
            "valid_rows": len(valid_fields),
            "invalid_rows": len(rows) - len(valid_fields),
            "errors": errors[:100],
            "errors_truncated": len(errors) > 100,
            "supported_rows": sum(1 for f in valid_fields if f["question_type"] in AUTO_GRADING_TYPES),
        }

    async def create_import(
        self,
        admin_user_id: str,
        filename: str,
        content: bytes,
        idempotency_key: Optional[str] = None,
    ) -> Tuple[ImportBatch, Dict[str, Any], bool]:
        """结构化导入：文件存档为 SourceDocument，校验通过的行直接落候选题。

        幂等：同一 admin + idempotency_key 返回既有批次（created=False）。
        """
        if idempotency_key:
            async with get_db_session() as db:
                existing = (
                    await db.execute(
                        select(ImportBatch)
                        .where(
                            ImportBatch.created_by == admin_user_id,
                            ImportBatch.idempotency_key == idempotency_key,
                        )
                        .limit(1)
                    )
                ).scalar_one_or_none()
                if existing is not None:
                    return existing, {}, False

        rows = parse_structured_file(filename, content)
        known_codes = await self._load_known_codes()
        existing_stems = await self._load_existing_stems()
        valid_fields, errors, _ = self._validate_all(rows, known_codes, existing_stems)
        if not valid_fields:
            raise ContentParseError(
                PARSE_FAILED,
                f"没有一行通过校验（共 {len(rows)} 行，{len(errors)} 个错误）。请先根据错误报告修正文件。",
            )

        sha256 = hashlib.sha256(content).hexdigest()
        storage_key = self._store_source_file(content, filename)
        mime = "text/csv" if filename.lower().endswith(".csv") else "application/json"

        async with get_db_session() as db:
            source_doc = SourceDocument(
                original_filename=filename or "questions.csv",
                storage_key=storage_key,
                sha256=sha256,
                mime_type=mime,
                size_bytes=len(content),
                created_by=admin_user_id,
                status="active",
            )
            db.add(source_doc)
            await db.flush()
            batch = ImportBatch(
                source_document_id=source_doc.id,
                status="parsed",
                parser_name="structured",
                parser_version="v1",
                created_by=admin_user_id,
                idempotency_key=idempotency_key,
                completed_at=None,
                stats={},
            )
            db.add(batch)
            await db.flush()
            for idx, fields in enumerate(valid_fields, start=1):
                supported = fields["question_type"] in AUTO_GRADING_TYPES
                db.add(ContentImportCandidate(
                    import_batch_id=batch.id,
                    candidate_index=idx,
                    source_question_number=fields["question_number"] or str(idx),
                    raw_parsed_content=fields["stem"],
                    stem=fields["stem"],
                    options=fields["options"],
                    original_answer=fields["answer"],
                    original_solution=fields["analysis"] or "",
                    detected_question_type=fields["question_type"],
                    supported=supported,
                    warnings=list(fields["warnings"]) + ([] if supported else ["structured_import_unsupported_type"]),
                    suggested_knowledge_point_codes=fields["knowledge_point_codes"],
                    suggested_difficulty=fields["difficulty"],
                    status="parsed",
                ))
            batch.stats = {
                "total_candidates": len(valid_fields),
                "invalid_rows": len(errors),
                "errors_sample": errors[:20],
                "supported_count": sum(1 for f in valid_fields if f["question_type"] in AUTO_GRADING_TYPES),
                "parser_mode": "structured",
                "requested_parser_mode": "structured",
            }
            await db.commit()
            await db.refresh(batch)
            report = {
                "total_rows": len(rows),
                "valid_rows": len(valid_fields),
                "invalid_rows": len(errors),
                "errors": errors[:100],
                "errors_truncated": len(errors) > 100,
                "supported_rows": batch.stats["supported_count"],
            }
            return batch, report, True
