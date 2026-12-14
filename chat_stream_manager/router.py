"""消息流批量清理 HTTP 路由。"""

from __future__ import annotations

from typing import Any, Protocol

from fastapi import Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from src.app.plugin_system.api.log_api import get_logger
from src.app.plugin_system.base import BaseRouter
from src.core.utils.security import VerifiedDep

from .config import ChatStreamCleanerConfig
from .service import (
    ChatStreamCleanerService,
    PluginDisabledError,
    StreamCleanerError,
)

logger = get_logger("chat_stream_manager.router", display="Chat Stream Cleaner Router")


class _CleanerPluginProtocol(Protocol):
    """Router 依赖的最小插件接口。"""

    config: ChatStreamCleanerConfig
    cleaner_service: ChatStreamCleanerService


class PreviewRequest(BaseModel):
    """删除前预览请求。"""

    stream_ids: list[str] = Field(
        default_factory=list, description="待预览的消息流 ID 列表"
    )


class BatchDeleteRequest(BaseModel):
    """批量删除请求。"""

    stream_ids: list[str] = Field(
        default_factory=list, description="待删除的消息流 ID 列表"
    )
    force: bool = Field(default=False, description="是否强制删除正在处理中的流")


def _ok(data: Any) -> dict[str, Any]:
    """构造 BaseResponse 成功信封。"""

    payload = data.model_dump(mode="json") if hasattr(data, "model_dump") else data
    return {"code": 200, "message": "ok", "data": payload}


def _error(status_code: int, message: str, code: int | None = None) -> JSONResponse:
    """构造 BaseResponse 错误信封，同时设置 HTTP 状态码。"""

    return JSONResponse(
        status_code=status_code,
        content={
            "code": code if code is not None else status_code,
            "message": message,
            "data": None,
        },
    )


class StreamCleanerRouter(BaseRouter):
    """向 WebUI 暴露消息流管理 API。"""

    name = "stream_manager"
    description = "消息流列表查询、删除预览与批量彻底删除"
    custom_route_path = "/webui/api/stream-manager"
    cors_origins = ["*"]  # noqa: RUF012

    @property
    def cleaner_plugin(self) -> _CleanerPluginProtocol:
        """返回带具体类型的插件实例。"""

        return self.plugin  # type: ignore[return-value]

    @staticmethod
    def _map_error(exc: Exception) -> JSONResponse:
        """把业务异常映射为统一信封错误响应。"""

        if isinstance(exc, PluginDisabledError):
            return _error(403, str(exc) or "插件已禁用")
        if isinstance(exc, StreamCleanerError):
            return _error(400, str(exc) or "请求参数错误")
        logger.error(f"消息流清理接口异常: {exc}", exc_info=exc)
        return _error(500, "服务器内部错误，请查看插件日志")

    def register_endpoints(self) -> None:
        """注册列表、预览与批量删除端点（全部挂载 VerifiedDep）。"""

        @self.app.get("/streams", dependencies=[VerifiedDep])
        async def list_streams(
            platform: str | None = Query(default=None, description="按平台过滤"),
            chat_type: str | None = Query(default=None, description="按聊天类型过滤"),
            keyword: str | None = Query(default=None, description="关键词搜索"),
        ) -> Any:
            """获取消息流列表及统计。"""

            try:
                data = await self.cleaner_plugin.cleaner_service.list_streams(
                    platform=platform,
                    chat_type=chat_type,
                    keyword=keyword,
                )
            except Exception as exc:
                return self._map_error(exc)
            return _ok(data)

        @self.app.post("/preview", dependencies=[VerifiedDep])
        async def preview_delete(payload: PreviewRequest) -> Any:
            """统计待删除消息流的影响面。"""

            try:
                data = await self.cleaner_plugin.cleaner_service.preview_delete(
                    payload.stream_ids
                )
            except Exception as exc:
                return self._map_error(exc)
            return _ok(data)

        @self.app.post("/batch-delete", dependencies=[VerifiedDep])
        async def batch_delete(payload: BatchDeleteRequest) -> Any:
            """批量彻底删除消息流。"""

            try:
                data = await self.cleaner_plugin.cleaner_service.batch_delete_streams(
                    payload.stream_ids,
                    force=payload.force,
                )
            except Exception as exc:
                return self._map_error(exc)
            return _ok(data)


__all__ = ["StreamCleanerRouter"]
