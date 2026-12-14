"""插件生命周期、页面注册/降级与静态规范测试。"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

import chat_stream_cleaner.plugin as plugin_module
from chat_stream_cleaner.config import ChatStreamCleanerConfig
from chat_stream_cleaner.plugin import ChatStreamCleanerPlugin
from chat_stream_cleaner.router import StreamCleanerRouter

PLUGIN_ROOT = Path(__file__).resolve().parents[1]


class _FakeUIService:
    """记录页面注册/注销调用的 PluginUI 服务 double。"""

    def __init__(self) -> None:
        self.registered: list[dict[str, Any]] = []
        self.unregistered: list[str] = []
        self.fail_register = False
        self.fail_unregister = False

    async def register_ui_page(self, **kwargs: Any) -> None:
        if self.fail_register:
            raise RuntimeError("register boom")
        self.registered.append(kwargs)

    async def unregister_plugin_pages(self, plugin_name: str) -> None:
        if self.fail_unregister:
            raise RuntimeError("unregister boom")
        self.unregistered.append(plugin_name)


def _log_messages(level: str | None = None) -> list[str]:
    log_api = sys.modules["src.app.plugin_system.api.log_api"]
    records = log_api.LOG_RECORDS  # type: ignore[attr-defined]
    return [message for lvl, _name, message in records if level is None or lvl == level]


# ---------------------------------------------------------------------------
# 清单、配置与静态约束
# ---------------------------------------------------------------------------


def test_manifest_declares_webui_dependency_and_router() -> None:
    """manifest 需声明 WebUI 依赖、plugin_ui 组件与 router。"""

    manifest = json.loads((PLUGIN_ROOT / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["name"] == "chat_stream_cleaner"
    assert manifest["display_name"] == "消息流批量清理"
    assert manifest["version"] == "0.1.0"
    assert manifest["entry_point"] == "plugin.py"
    assert manifest["min_core_version"] == "1.3.0-alpha.1"
    assert manifest["dependencies"]["plugins"] == ["neo-mofox-webui"]
    assert manifest["dependencies"]["components"] == [
        "neo-mofox-webui:service:plugin_ui"
    ]
    router_components = [
        item for item in manifest["include"] if item["component_type"] == "router"
    ]
    assert len(router_components) == 1
    assert router_components[0]["component_name"] == "stream_cleaner"


def test_config_defaults_and_validation() -> None:
    """配置默认值符合设计，非法上限被拒绝。"""

    config = ChatStreamCleanerConfig()
    assert config.enabled is True
    assert config.delete_action_records is True
    assert config.block_if_processing is True
    assert config.max_batch_size == 50
    assert config.page_title == "消息流管理"

    with pytest.raises(ValidationError):
        ChatStreamCleanerConfig(max_batch_size=0)
    with pytest.raises(ValidationError):
        ChatStreamCleanerConfig(max_batch_size=201)


def test_source_avoids_forbidden_framework_patterns() -> None:
    """禁止 logger.exception 与裸 asyncio.create_task。"""

    for filename in ("plugin.py", "router.py", "service.py", "config.py"):
        source = (PLUGIN_ROOT / filename).read_text(encoding="utf-8")
        assert "logger.exception" not in source
        assert "asyncio.create_task" not in source


def test_ui_assets_pass_static_validation_rules() -> None:
    """entry_html 不含禁止标签，资源路径合法且大小合规。"""

    assets = {
        "entry_html": "ui/index.html",
        "styles": ["ui/styles.css"],
        "scripts": ["ui/main.js"],
    }
    paths = [assets["entry_html"], *assets["styles"], *assets["scripts"]]
    for relative in paths:
        assert ".." not in relative
        path = PLUGIN_ROOT / relative
        assert path.is_file(), f"缺少静态资源: {relative}"
        assert path.stat().st_size <= 5 * 1024 * 1024
        assert path.suffix in {".html", ".css", ".js"}

    entry_html = (PLUGIN_ROOT / assets["entry_html"]).read_text(encoding="utf-8")
    lowered = entry_html.lower()
    assert "<iframe" not in lowered
    assert "<object" not in lowered
    assert "<embed" not in lowered

    # 脚本必须通过 open Shadow Root 定位挂载点
    main_js = (PLUGIN_ROOT / "ui/main.js").read_text(encoding="utf-8")
    assert "shadowRoot" in main_js
    assert 'querySelector(".html-sandbox-host")' in main_js


# ---------------------------------------------------------------------------
# 生命周期
# ---------------------------------------------------------------------------


async def test_plugin_load_registers_html_page_with_assets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """正常文件夹安装下注册 html 页面并传入正确资源。"""

    ui = _FakeUIService()
    monkeypatch.setattr(plugin_module, "_resolve_ui_service", lambda: ui)
    monkeypatch.setattr(
        plugin_module, "_resolve_plugin_path", lambda _name: PLUGIN_ROOT
    )
    plugin = ChatStreamCleanerPlugin()

    await plugin.on_plugin_loaded()

    assert len(ui.registered) == 1
    kwargs = ui.registered[0]
    assert kwargs["plugin_name"] == "chat_stream_cleaner"
    assert kwargs["page_id"] == "stream-manager"
    assert kwargs["title"] == "消息流管理"
    assert kwargs["icon"] == "delete_sweep"
    assert kwargs["order"] == 60
    assert kwargs["mode"] == "html"
    assert "不影响其他插件的记忆与摘要" in kwargs["description"]
    assert kwargs["assets"] == {
        "entry_html": "ui/index.html",
        "styles": ["ui/styles.css"],
        "scripts": ["ui/main.js"],
    }
    for relative in [
        kwargs["assets"]["entry_html"],
        *kwargs["assets"]["styles"],
        *kwargs["assets"]["scripts"],
    ]:
        assert (PLUGIN_ROOT / relative).is_file()


async def test_plugin_unload_unregisters_pages(monkeypatch: pytest.MonkeyPatch) -> None:
    """卸载时调用 unregister_plugin_pages。"""

    ui = _FakeUIService()
    monkeypatch.setattr(plugin_module, "_resolve_ui_service", lambda: ui)
    plugin = ChatStreamCleanerPlugin()

    await plugin.on_plugin_unloaded()

    assert ui.unregistered == ["chat_stream_cleaner"]


async def test_plugin_load_degrades_when_webui_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """WebUI 未加载时只记录 warning，不抛异常。"""

    log_api = sys.modules["src.app.plugin_system.api.log_api"]
    log_api.LOG_RECORDS.clear()  # type: ignore[attr-defined]
    monkeypatch.setattr(plugin_module, "_resolve_ui_service", lambda: None)
    plugin = ChatStreamCleanerPlugin()

    await plugin.on_plugin_loaded()

    warnings = _log_messages("warning")
    assert any(
        "plugin_ui" in message or "neo-mofox-webui" in message for message in warnings
    )


async def test_plugin_load_degrades_when_path_is_mfp_file(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """被误打包成 .mfp（非目录）时跳过页面注册且不抛异常。"""

    ui = _FakeUIService()
    fake_mfp = tmp_path / "chat_stream_cleaner.mfp"
    fake_mfp.write_text("not a directory", encoding="utf-8")
    log_api = sys.modules["src.app.plugin_system.api.log_api"]
    log_api.LOG_RECORDS.clear()  # type: ignore[attr-defined]
    monkeypatch.setattr(plugin_module, "_resolve_ui_service", lambda: ui)
    monkeypatch.setattr(plugin_module, "_resolve_plugin_path", lambda _name: fake_mfp)
    plugin = ChatStreamCleanerPlugin()

    await plugin.on_plugin_loaded()

    assert ui.registered == []
    errors = _log_messages("error")
    assert any("文件夹" in message or "不是目录" in message for message in errors)


async def test_plugin_load_handles_register_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """register_ui_page 抛异常时记录错误但不打断插件加载。"""

    ui = _FakeUIService()
    ui.fail_register = True
    monkeypatch.setattr(plugin_module, "_resolve_ui_service", lambda: ui)
    monkeypatch.setattr(
        plugin_module, "_resolve_plugin_path", lambda _name: PLUGIN_ROOT
    )
    log_api = sys.modules["src.app.plugin_system.api.log_api"]
    log_api.LOG_RECORDS.clear()  # type: ignore[attr-defined]
    plugin = ChatStreamCleanerPlugin()

    await plugin.on_plugin_loaded()

    errors = _log_messages("error")
    assert any("注册" in message for message in errors)


async def test_plugin_unload_handles_unregister_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """unregister_plugin_pages 抛异常时只记录 warning，保证幂等卸载。"""

    ui = _FakeUIService()
    ui.fail_unregister = True
    monkeypatch.setattr(plugin_module, "_resolve_ui_service", lambda: ui)
    plugin = ChatStreamCleanerPlugin()

    await plugin.on_plugin_unloaded()


def test_plugin_components_and_metadata() -> None:
    """插件元数据与组件列表正确。"""

    plugin = ChatStreamCleanerPlugin()
    assert plugin.plugin_name == "chat_stream_cleaner"
    assert plugin.plugin_version == "0.1.0"
    assert plugin.get_components() == [StreamCleanerRouter]
