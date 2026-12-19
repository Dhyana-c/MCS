#!/usr/bin/env python
"""Retired legacy cross-document plugin entry point.

Native Graph never auto-links entities merely because names or aliases match.
Use read-only diagnostics for candidates and evidence-backed Graph revisions for
actual corrections; legacy databases must be migrated first.
"""

from __future__ import annotations


def main() -> None:
    raise SystemExit(
        "旧 cross_doc_linker 已删除，未执行任何写入。"
        "旧库请先运行 `python -m mcs migrate --source OLD --target NEW`；"
        "原生诊断使用 mcs.diagnostics.graph_quality.diagnose_from_db，"
        "同名实体修正必须经 Graph.revisions.propose 提供来源证据，不能按名称自动连边。"
    )


if __name__ == "__main__":
    main()
