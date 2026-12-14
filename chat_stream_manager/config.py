"""消息流批量清理插件配置。"""

from __future__ import annotations

from typing import ClassVar

from src.app.plugin_system.base import BaseConfig, Field


class ChatStreamCleanerConfig(BaseConfig):
    """删除策略与安全上限配置。"""

    name: ClassVar[str] = "config"
    description: ClassVar[str] = "消息流批量清理插件的删除策略与安全上限"

    enabled: bool = Field(
        default=True,
        description="插件总开关；为 false 时批量删除接口返回 403，仅保留查看与预览",
    )
    delete_action_records: bool = Field(
        default=True,
        description="删除消息流时是否一并删除 action_records 表中该流的动作记录",
    )
    block_if_processing: bool = Field(
        default=True,
        description="流正在处理中（is_chatter_processing=True）时默认拒绝删除；"
        "请求显式携带 force=true 可覆盖",
    )
    max_batch_size: int = Field(
        default=50,
        ge=1,
        le=200,
        description="单次批量删除的最大流数量（1..200）",
    )
    page_title: str = Field(
        default="消息流管理",
        description="插件中心侧边栏展示的页面标题",
    )
    page_order: int = Field(
        default=60,
        description="插件中心侧边栏排序权重",
    )
