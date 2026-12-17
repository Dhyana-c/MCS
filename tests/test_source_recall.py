"""agent-source-recall 测试：document_chunks 加 content 列 + 旧库迁移 + record_ingested 记原文。

read_source 工具回溯的端到端验证靠 locomo v11 重建图（真 ingest 走 record_ingested →
read_source 查 content）；本文件聚焦 source_tracking 存储层（迁移 + 记原文）。
"""

from __future__ import annotations

import sqlite3

from mcs.plugins.preprocess.source_tracking import IdempotencyCheckPlugin, SourceTrackingPlugin


def _fake_storage(conn) -> object:
    """带 conn 的假 storage（SourceTrackingPlugin 经 ``getattr(storage, "conn")`` 取）。"""
    return type("_S", (), {"conn": conn})()


def test_migrate_content_column_adds_to_legacy_db():
    """旧库 document_chunks 无 content 列 → _migrate_content_column ALTER 补上（幂等）。"""
    conn = sqlite3.connect(":memory:")
    conn.execute(
        "CREATE TABLE document_chunks (doc_id TEXT, chunk_id TEXT, content_hash TEXT, "
        "PRIMARY KEY (doc_id, chunk_id))"
    )
    plugin = SourceTrackingPlugin()
    plugin.storage = _fake_storage(conn)
    plugin._migrate_content_column()
    cols = {row[1] for row in conn.execute("PRAGMA table_info(document_chunks)")}
    assert "content" in cols
    # 幂等：已有列时再调不报错、不重复加
    plugin._migrate_content_column()
    cols2 = [row[1] for row in conn.execute("PRAGMA table_info(document_chunks)")]
    assert cols2.count("content") == 1


def test_record_ingested_stores_content():
    """record_ingested 把原文 text 写入 document_chunks.content（agent-source-recall 核心）。

    呼应 locomo cat4-3 失败根因：原文精确措辞（"amazing / awesome mom"）必须落 content，
    供 read_source 回溯——extract_concepts 归纳成 lean fact 会丢这部分。
    """
    conn = sqlite3.connect(":memory:")
    conn.execute(
        "CREATE TABLE document_chunks (doc_id TEXT, chunk_id TEXT, content_hash TEXT, "
        "content TEXT, PRIMARY KEY (doc_id, chunk_id))"
    )
    plugin = IdempotencyCheckPlugin()
    plugin.storage = _fake_storage(conn)
    plugin.record_ingested(
        "conv-26", "session_3", "hash_abc",
        "[1:14 pm 25 May] Jessica: Sarah is doing something amazing, she'll be an awesome mom!",
    )
    row = conn.execute(
        "SELECT content_hash, content FROM document_chunks WHERE doc_id=? AND chunk_id=?",
        ("conv-26", "session_3"),
    ).fetchone()
    assert row[0] == "hash_abc"
    assert "amazing" in row[1] and "awesome mom" in row[1]  # 原文精确措辞如实存
