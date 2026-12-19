"""Retired legacy prompt experiment.

The old ``extract_concepts`` / ``register_prompt`` plugin path no longer exists.
This entry point deliberately refuses to run an experiment whose two arms would
no longer differ only by the historical prompt.
"""

from __future__ import annotations


def main() -> None:
    raise SystemExit(
        "该旧插件提示词 A/B 已退役，未执行任何写入。"
        "原生 Graph 使用 mcs.core.ingest.EXTRACT，统一校验实体、事实、事件与原文证据；"
        "请基于原生提取结果新建对照实验，不要恢复 prompt override。"
    )


if __name__ == "__main__":
    main()
