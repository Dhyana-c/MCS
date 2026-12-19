"""原生 Graph 与 MCS 门面共享的异常类型。"""

from __future__ import annotations


class MCSError(Exception):
    """所有 MCS 特定异常的基类。"""


class MemoryShuttingDown(RuntimeError):
    """记忆生命周期正在关闭；拒绝新工作而不是暴露数据库错误。"""
