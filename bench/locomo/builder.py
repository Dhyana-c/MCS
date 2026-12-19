"""LoCoMo 对话式原生 Graph 建图。

每会话调用一次 ``mcs.ingest``，``work_id=sample_id`` 将原文抽取事件和显式会话事件
放进同一个对话 universe。事件保留自己的原文时间证据；``timestamp`` 只描述显式会话时间，
不用于推断抽取事件的发生日期。来源按 ``sample_id/session_N`` 记录，供检索指标和原文回溯。

每对话使用独立的原生 SQLite db（``locomo_{sample_id}``）。默认跳过已有库；``force=True``
只删除已确认的原生库后重建，旧插件库必须显式迁移，绝不原地删除或双写。
"""

from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Any

from bench.locomo.data import LoCoMoDoc, LoCoMoSession
from bench.multihop_rag.builder import _make_mcs
from mcs.entities.decisions import IngestInput
from mcs.utils.timestamps import timestamp_sort_value

logger = logging.getLogger(__name__)

DEFAULT_DB_DIR = Path(__file__).resolve().parent / "outputs" / "graphs"
PILOT_SAMPLE_ID = "conv-26"  # 试点对话（194 题，~5M token 验证全链路）


def format_session_text(session: LoCoMoSession) -> str:
    """会话拼接为 ``[会话时间] 说话者: 文本`` 逐行格式（peer-to-peer）。

    带图轮次追加 `` [shared image: {caption}]``（caption 按 ``dia_id`` 从 V2 变体移植；
    死链轮无 caption 则只保留原文）。时间锚点 ``[...]`` 就在每行里，供 ③b LLM 抽叙事
    事件时解析相对时间（依赖配套 change ``work-event-anchor-resolution``）。
    """
    lines: list[str] = []
    for t in session.turns:
        line = f"[{session.display_time}] {t.speaker}: {t.text}"
        if t.caption:
            line += f" [shared image: {t.caption}]"
        lines.append(line)
    return "\n".join(lines)


def ingest_doc_sessions(mcs: Any, doc: LoCoMoDoc) -> list[int]:
    """按时序写入所有会话，返回每次原生提取的事件数。

    ``work_id`` 选择对话 universe，``chunk_id=session_N`` 保留会话级来源，
    ``timestamp`` 是调用方明确提供的会话时间，而不是抽取事件的时间仲裁依据。
    """
    counts: list[int] = []
    for session in doc.sessions:
        text = format_session_text(session)
        ctx = mcs.ingest(
            IngestInput(
                content=text,
                timestamp=session.timestamp_iso,
                work_id=doc.sample_id,
            ),
            doc_id=doc.sample_id,
            chunk_id=session.chunk_id,
            section_title=doc.sample_id,
        )
        native = getattr(ctx, "native_result", None)
        counts.append(len(native.event_ids) if native is not None else 0)
    # Native Graph commits source, claims and events in one synchronous transaction.
    return counts


def build_locomo_graph(
    doc: LoCoMoDoc,
    llm: str = "deepseek",
    db_dir: str | Path = DEFAULT_DB_DIR,
    *,
    token_budget: int = 8000,
    record_path: str | Path | None = None,
    rerank: bool = True,
    force: bool = False,
) -> dict:
    """为单个对话建图（每对话独立 db，断点续跑）。

    Args:
        doc: 对话（``sample_id`` 即 canonical universe id）。
        llm: LLM 后端名（``deepseek`` / ``claude`` / ``ollama``）。
        db_dir: db 输出目录；产出 ``locomo_{sample_id}.db`` + ``.llm_calls.jsonl``。
        force: True 强制重建（覆盖既有 db）。
    """
    db_dir = Path(db_dir)
    db_path = db_dir / f"locomo_{doc.sample_id}.db"
    if db_path.exists() and not force:
        logger.info("跳过（db 已存在）：%s", db_path)
        return {"sample_id": doc.sample_id, "skipped": True,
                "sessions": len(doc.sessions), "db": str(db_path)}

    db_dir.mkdir(parents=True, exist_ok=True)
    rec = (str(record_path) if record_path is not None
           else str(db_path.with_suffix(".llm_calls.jsonl")))
    if force and db_path.exists():
        from mcs.stores.graph_store import storage_layout

        if storage_layout(db_path) == "plugin":
            raise ValueError("Refusing to delete a legacy plugin database; migrate it explicitly")
        db_path.unlink()
        for suffix in ("-wal", "-shm"):
            Path(str(db_path) + suffix).unlink(missing_ok=True)
        Path(rec).unlink(missing_ok=True)
    mcs = _make_mcs(llm, str(db_path), token_budget=token_budget,
                    record_path=rec, rerank=rerank)
    t0 = time.time()
    try:
        counts = ingest_doc_sessions(mcs, doc)
        stats = {
            "sample_id": doc.sample_id, "skipped": False,
            "sessions": len(doc.sessions),
            "narrative_events_total": sum(counts),
            "wall_s": round(time.time() - t0, 1),
            "db": str(db_path),
        }
    finally:
        mcs.shutdown()
    logger.info("建图完成：%s", stats)
    return stats


def build_all_graphs(
    docs: list[LoCoMoDoc],
    llm: str = "deepseek",
    db_dir: str | Path = DEFAULT_DB_DIR,
    *,
    sample_ids: set[str] | None = None,
    **kwargs: Any,
) -> list[dict]:
    """批量建图。``sample_ids`` 非空时只建子集；试点对话 ``conv-26`` 排最前。"""
    if sample_ids:
        ordered = [d for d in docs if d.sample_id in sample_ids]
        ordered.sort(key=lambda d: (d.sample_id != PILOT_SAMPLE_ID, d.sample_id))
    else:
        ordered = list(docs)
    return [build_locomo_graph(d, llm, db_dir, **kwargs) for d in ordered]


def selfcheck_graph(mcs: Any, sample_id: str) -> dict:
    """建图后自检：对话事件数、时间可排序比例和 universe 归属。

    - ``narrative_events``：对话 universe 的提取事件与显式会话事件总数。
    - ``ingest_events``：``__reality__`` universe 的事件数；显式 work_id 下应为 0。
    - ``sortable_ratio``：叙事事件 ``narr_timestamp`` 可排序占比（ISO / 数字年）；
      依赖配套 change ``work-event-anchor-resolution``（T0）——未落地前相对时间
      （"yesterday"）垫底不可排，此 ratio 如实反映缺口。**注意误报盲区**：
      ``"8 May, 2023"`` 这类非 ISO 会被数字年解析取首整数 8 当"年"——判"可排"但
      排序错乱，故同时返回 ``timestamp_samples`` 供人工核对实际形态。
    - ``universe_ok``：叙事事件全在对话 universe（未被错挂 ``__reality__``）。
    """
    events = list(mcs.store.rows("SELECT * FROM active_events"))
    narrative = [event for event in events if event["universe"] == sample_id]
    ingest = [event for event in events if event["universe"] == "__reality__"]
    sortable = 0
    samples: list[str] = []
    for event in narrative:
        timestamp = event["raw"] or ""
        if event["start"] is not None or timestamp_sort_value(timestamp) != float("-inf"):
            sortable += 1
        if len(samples) < 5:
            samples.append(str(timestamp))
    return {
        "sample_id": sample_id,
        "narrative_events": len(narrative),
        "ingest_events": len(ingest),
        "sortable_ratio": round(sortable / len(narrative), 3) if narrative else 0.0,
        "timestamp_samples": samples,
        "universe_ok": all(event["universe"] == sample_id for event in narrative),
    }
