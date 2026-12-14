"""消息流批量清理插件。"""

from __future__ import annotations

from typing import Any


def __getattr__(name: str) -> Any:
    """按需懒导出插件类，避免 ``__init__`` 与 ``plugin`` 循环导入。

    Neo-MoFox 的 ``PluginManager`` 按 ``entry_point`` 加载插件时，会先把空的
    ``chat_stream_manager.plugin`` 注册进 ``sys.modules`` 再执行模块文件；
    若本文件顶层反向导入 ``.plugin``，会读到尚未完成初始化的半成品模块。
    """

    if name == "ChatStreamCleanerPlugin":
        from .plugin import ChatStreamCleanerPlugin

        return ChatStreamCleanerPlugin
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = ["ChatStreamCleanerPlugin"]
