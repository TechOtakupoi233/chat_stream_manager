"""测试用框架桩与包加载。

在单元测试环境模拟 Neo-MoFox 的最小接口（日志、BasePlugin、BaseRouter、
VerifiedDep 等），把插件目录以 ``chat_stream_cleaner`` 包名加载，从而在不依赖
完整框架的情况下验证业务逻辑、鉴权与生命周期代码。真实框架验收命令见 README。
"""

from __future__ import annotations

import sys
import types
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Request
from pydantic import BaseModel
from pydantic import Field as PydanticField

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = PLUGIN_ROOT.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

# 测试辅助模块目录（helpers.py）加入导入路径
TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))


# ---------------------------------------------------------------------------
# 构造 src 命名空间包
# ---------------------------------------------------------------------------


def _register_package(name: str) -> types.ModuleType:
    module = sys.modules.get(name)
    if module is None:
        module = types.ModuleType(name)
        module.__path__ = []  # type: ignore[attr-defined]
        sys.modules[name] = module
        if "." in name:
            parent_name, child = name.rsplit(".", 1)
            parent = _register_package(parent_name)
            setattr(parent, child, module)
    return module


for _package_name in (
    "src",
    "src.app",
    "src.app.plugin_system",
    "src.app.plugin_system.api",
    "src.app.plugin_system.api.log_api",
    "src.app.plugin_system.api.service_api",
    "src.app.plugin_system.base",
    "src.core",
    "src.core.utils",
    "src.core.utils.security",
    "src.core.models",
    "src.kernel",
):
    _register_package(_package_name)


# ---------------------------------------------------------------------------
# 日志桩（故意不提供 logger.exception，防止误用）
# ---------------------------------------------------------------------------

LOG_RECORDS: list[tuple[str, str, str]] = []


class FakeLogger:
    """记录日志调用的最小 Logger 实现。"""

    def __init__(self, name: str, display: str | None = None) -> None:
        self.name = name
        self.display = display

    def _record(self, level: str, message: Any, *_args: Any, **_kwargs: Any) -> None:
        LOG_RECORDS.append((level, self.name, str(message)))

    def debug(self, message: Any, *_args: Any, **_kwargs: Any) -> None:
        self._record("debug", message)

    def info(self, message: Any, *_args: Any, **_kwargs: Any) -> None:
        self._record("info", message)

    def warning(self, message: Any, *_args: Any, **_kwargs: Any) -> None:
        self._record("warning", message)

    def error(self, message: Any, *_args: Any, **_kwargs: Any) -> None:
        self._record("error", message)


def get_logger(name: str, display: str | None = None) -> FakeLogger:
    """返回记录式 Logger。"""

    return FakeLogger(name, display=display)


sys.modules["src.app.plugin_system.api.log_api"].get_logger = get_logger  # type: ignore[attr-defined]
sys.modules["src.app.plugin_system.api.log_api"].LOG_RECORDS = LOG_RECORDS  # type: ignore[attr-defined]
sys.modules["src.app.plugin_system.api.log_api"].FakeLogger = FakeLogger  # type: ignore[attr-defined]


# ---------------------------------------------------------------------------
# BaseConfig / BasePlugin / BaseRouter 桩
# ---------------------------------------------------------------------------

_base_module = sys.modules["src.app.plugin_system.base"]


class BaseConfig(BaseModel):
    """最小配置基类。"""


class BasePlugin:
    """最小插件基类。"""

    plugin_name = ""
    plugin_description = ""
    plugin_version = ""
    configs: list[type] = []

    def __init__(self, config: BaseModel | None = None) -> None:
        self.config = config

    def get_components(self) -> list[type]:
        return []


def register_plugin(cls: type) -> type:
    """装饰器桩：直接返回类。"""

    return cls


class BaseRouter:
    """最小路由基类：提供独立 FastAPI 应用用于测试。"""

    name = ""
    description = ""
    custom_route_path = ""
    cors_origins: list[str] = []

    def __init__(self, plugin: Any) -> None:
        self.plugin = plugin
        self.app = FastAPI()

    def register_endpoints(self) -> None:
        raise NotImplementedError


_base_module.BaseConfig = BaseConfig  # type: ignore[attr-defined]
_base_module.Field = PydanticField  # type: ignore[attr-defined]
_base_module.BasePlugin = BasePlugin  # type: ignore[attr-defined]
_base_module.BaseRouter = BaseRouter  # type: ignore[attr-defined]
_base_module.register_plugin = register_plugin  # type: ignore[attr-defined]


# ---------------------------------------------------------------------------
# service_api 桩
# ---------------------------------------------------------------------------

SERVICES: dict[str, Any] = {}


def get_service(name: str) -> Any | None:
    """按服务名返回测试注册的服务实例。"""

    return SERVICES.get(name)


sys.modules["src.app.plugin_system.api.service_api"].get_service = get_service  # type: ignore[attr-defined]


# ---------------------------------------------------------------------------
# VerifiedDep 桩
# ---------------------------------------------------------------------------

TEST_TOKEN = "test-token"


def _verify_dependency(request: Request) -> None:
    authorization = request.headers.get("authorization", "")
    api_key = request.headers.get("x-api-key", "")
    if authorization == f"Bearer {TEST_TOKEN}" or api_key == TEST_TOKEN:
        return None
    raise HTTPException(status_code=401, detail="未鉴权")


sys.modules["src.core.utils.security"].VerifiedDep = Depends(_verify_dependency)  # type: ignore[attr-defined]


# ---------------------------------------------------------------------------
# 通用异步 fixture
# ---------------------------------------------------------------------------

import pytest_asyncio  # noqa: E402
from helpers import CleanerEnv  # noqa: E402


@pytest_asyncio.fixture
async def cleaner_env():
    """提供初始化好的内存数据库与服务实例。"""

    environment = CleanerEnv()
    await environment.setup()
    try:
        yield environment
    finally:
        await environment.dispose()
