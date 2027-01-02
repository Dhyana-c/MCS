"""时间戳字符串的可比较排序值。

原生 ``Graph`` 的事件排序在 SQLite 中按 ``events.start`` 完成，不经过本模块；这里的函数
只服务于仍按文本时间戳排序的调用方（如 bench 构建脚本）。
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any

__all__ = ["timestamp_sort_value", "event_sort_key"]

_FIRST_INT = re.compile(r"\d+")


def timestamp_sort_value(timestamp: str | None) -> float:
    """把时间戳字符串转为可比较的数值。

    - ISO 8601 → epoch 秒：naive（无时区）视为本地时间；aware 按自带时区换算为绝对时间；
    - 非 ISO 字符串 → 取其中首个整数（"200 年" → 200、"2043年1月" → 2043），只保证年粒度；
    - 空值或无数字的非法值返回 ``float("-inf")``，倒排后排在末尾。

    epoch 秒与整数年是两把尺子，只能在同一类时间戳内部比较。
    """
    if not timestamp:
        return float("-inf")
    try:
        dt = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
    except ValueError:
        m = _FIRST_INT.search(timestamp)
        if m:
            return float(m.group())  # 数字年最小解析（"200 年" → 200.0）
        return float("-inf")
    return dt.timestamp()


def event_sort_key(node: Any) -> tuple[float, str]:
    """事件节点时间排序键 ``(epoch 秒, id)``——id 作次级键保排序确定性。

    读 ``node.extensions.event_meta.timestamp``（遗留节点形状，原生事件表不使用该字段）；
    配合 ``sort(reverse=True)`` 即时间倒排、无 / 非法时间戳垫底。
    """
    meta = (getattr(node, "extensions", None) or {}).get("event_meta", {})
    ts = meta.get("timestamp", "") if isinstance(meta, dict) else ""
    return (timestamp_sort_value(ts), node.id)
