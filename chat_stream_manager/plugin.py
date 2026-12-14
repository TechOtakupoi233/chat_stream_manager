"""消息流批量清理插件入口。"""

from __future__ import annotations

import importlib
from pathlib import Path
from typing import Any, cast

from src.app.plugin_system.api.log_api import get_logger
from src.app.plugin_system.base import BasePlugin, register_plugin

from .config import ChatStreamCleanerConfig
from .router import StreamCleanerRouter
from .service import ChatStreamCleanerService

logger = get_logger("chat_stream_manager", display="消息流批量清理")

UI_SERVICE_NAME = "neo-mofox-webui:service:plugin_ui"
UI_PAGE_ID = "stream_manager"
UI_ASSETS = {
    "entry_html": "ui/index.html",
    "styles": ["ui/styles.css"],
    "scripts": ["ui/main.js"],
}

_PATH_GETTER_CANDIDATES = (
    ("src.app.plugin_system.api.plugin_api", "get_plugin_path"),
    ("src.app.plugin_system.api.plugin_api", "get_plugin_install_path"),
    ("src.core.managers.plugin_manager", "get_plugin_path"),
)


def _query_plugin_path(plugin_name: str) -> Path | None:
    """调用框架 API 查询插件的实际安装路径。

    以 ``.mfp`` / ``.zip`` 加载时返回压缩包文件路径，以文件夹加载时返回目录。
    """

    for module_name, attribute in _PATH_GETTER_CANDIDATES:
        try:
            module = importlib.import_module(module_name)
        except ImportError:
            continue
        getter = getattr(module, attribute, None)
        if not callable(getter):
            continue
        try:
            raw = getter(plugin_name)
        except Exception as exc:
            logger.error(
                f"调用 {module_name}.{attribute} 获取插件路径失败: {exc}",
                exc_info=True,
            )
            continue
        if raw:
            return Path(str(raw)).resolve()
    try:
        module = importlib.import_module("src.core.managers.plugin_manager")
        manager_getter = getattr(module, "get_plugin_manager", None)
        if callable(manager_getter):
            manager = manager_getter()
            for attribute in (
                "get_plugin_path",
                "get_plugin_dir",
                "get_plugin_directory",
            ):
                getter = getattr(manager, attribute, None)
                if not callable(getter):
                    continue
                try:
                    raw = getter(plugin_name)
                except Exception as exc:
                    logger.debug(
                        f"通过 plugin_manager.{attribute} 查询插件路径失败: {exc}"
                    )
                    continue
                if raw:
                    return Path(str(raw)).resolve()
            paths = getattr(manager, "_plugin_paths", None)
            if isinstance(paths, dict) and plugin_name in paths:
                return Path(str(paths[plugin_name])).resolve()
    except Exception:
        logger.error("通过 plugin_manager 查询插件路径失败", exc_info=True)
    return None


def _resolve_plugin_path(plugin_name: str) -> Path | None:
    """解析插件安装路径；无法查询时返回当前模块所在目录作为兜底。"""

    resolved = _query_plugin_path(plugin_name)
    if resolved is not None:
        return resolved
    fallback = Path(__file__).resolve().parent
    if fallback.is_dir():
        return fallback
    return None


def _resolve_ui_service() -> Any | None:
    """从框架服务 API 获取 WebUI 的 plugin_ui 服务。"""

    try:
        module = importlib.import_module("src.app.plugin_system.api.service_api")
    except ImportError:
        logger.error("无法导入 src.app.plugin_system.api.service_api", exc_info=True)
        return None
    get_service = getattr(module, "get_service", None)
    if not callable(get_service):
        return None
    try:
        return get_service(UI_SERVICE_NAME)
    except Exception as exc:
        logger.error(f"获取 WebUI plugin_ui 服务失败: {exc}", exc_info=True)
        return None


@register_plugin
class ChatStreamCleanerPlugin(BasePlugin):
    """在 WebUI 插件中心提供「消息流管理」页面。"""

    plugin_name = "chat_stream_manager"
    configs = [ChatStreamCleanerConfig]  # noqa: RUF012

    def __init__(self, config: ChatStreamCleanerConfig | None = None) -> None:
        """初始化插件与核心服务。"""

        resolved_config = config or ChatStreamCleanerConfig()
        super().__init__(resolved_config)
        self.cleaner_service = ChatStreamCleanerService(resolved_config)

    def get_components(self) -> list[type]:
        """返回插件的 Router 组件。"""

        return [StreamCleanerRouter]

    async def on_plugin_loaded(self) -> None:
        """向 WebUI 注册 HTML 模式的「消息流管理」页面。"""

        config = cast(ChatStreamCleanerConfig, self.config)
        ui_service = _resolve_ui_service()
        if ui_service is None:
            logger.warning(
                "未找到 neo-mofox-webui 的 plugin_ui 服务，"
                "已跳过「消息流管理」页面注册；HTTP API 仍可用"
            )
            return

        plugin_root = _resolve_plugin_path(self.plugin_name)
        if plugin_root is None or not plugin_root.is_dir():
            logger.error(
                "HTML 插件页面需以文件夹形态安装"
                "（<Neo-MoFox>/plugins/chat_stream_manager/），"
                f"当前路径不是目录（{plugin_root}），"
                "已跳过页面注册，HTTP API 仍可用"
            )
            return

        try:
            await ui_service.register_ui_page(
                plugin_name=self.plugin_name,
                page_id=UI_PAGE_ID,
                title=config.page_title,
                icon="delete_sweep",
                description="查看并批量彻底删除核心聊天流及其消息与动作历史（不影响其他插件的记忆与摘要）",
                order=config.page_order,
                mode="html",
                assets={
                    "entry_html": UI_ASSETS["entry_html"],
                    "styles": list(UI_ASSETS["styles"]),
                    "scripts": list(UI_ASSETS["scripts"]),
                },
            )
        except Exception as exc:
            logger.error(
                f"注册「消息流管理」页面失败（请确认以文件夹形态安装）: {exc}",
                exc_info=True,
            )
            return
        logger.info(f"已注册 WebUI 页面: {self.plugin_name}/{UI_PAGE_ID} (mode=html)")

    async def on_plugin_unloaded(self) -> None:
        """卸载时注销本插件注册的 WebUI 页面。"""

        ui_service = _resolve_ui_service()
        if ui_service is None:
            return
        try:
            await ui_service.unregister_plugin_pages(self.plugin_name)
        except Exception as exc:
            logger.warning(f"注销 WebUI 页面失败（已忽略）: {exc}")
            return
        logger.info(f"已注销 WebUI 页面: {self.plugin_name}")


__all__ = ["ChatStreamCleanerPlugin"]
