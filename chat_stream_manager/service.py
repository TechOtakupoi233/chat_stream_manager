"""消息流批量清理核心业务逻辑（与 FastAPI 解耦）。

安全边界（硬性约束）：

- 只操作核心 ``chat_streams`` / ``messages`` / ``action_records`` 三张表
  与核心 ``StreamManager`` 内存缓存；
- 对 ``person_info`` 只做只读查询以解析展示名；
- 不读取、不修改、不删除任何其他插件的数据表、向量库、文件或摘要。
"""

from __future__ import annotations

import importlib
import inspect
import math
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy import delete as sql_delete
from sqlalchemy import func, select
from src.app.plugin_system.api.log_api import get_logger

from .config import ChatStreamCleanerConfig

logger = get_logger("chat_stream_manager.service", display="Chat Stream Cleaner")

_PERSON_NAME_ATTRS = ("nickname", "remark", "cardname", "person_name", "alias", "name")
_MILLISECOND_THRESHOLD = 1e12


class StreamCleanerError(ValueError):
    """带 HTTP 语义的业务错误（默认 400）。"""

    status_code = 400
    code = 400


class PluginDisabledError(StreamCleanerError):
    """插件在配置中关闭时拒绝删除（403）。"""

    status_code = 403
    code = 403


# ---------------------------------------------------------------------------
# Pydantic 数据模型
# ---------------------------------------------------------------------------


class StreamItem(BaseModel):
    """单条聊天流的列表展示数据。"""

    stream_id: str
    display_name: str
    platform: str = ""
    chat_type: str = ""
    person_id: str | None = None
    group_id: str | None = None
    group_name: str | None = None
    message_count: int = 0
    action_record_count: int = 0
    last_active_time: str | None = None
    last_active_time_ts: float | None = None
    is_processing: bool = False
    unread_count: int = 0


class StreamListData(BaseModel):
    """消息流列表响应数据。"""

    items: list[StreamItem] = Field(default_factory=list)
    total: int = 0
    platforms: list[str] = Field(default_factory=list)
    chat_types: list[str] = Field(default_factory=list)


class PreviewItem(BaseModel):
    """删除预览中的单条流信息。"""

    stream_id: str
    display_name: str
    platform: str | None = None
    chat_type: str | None = None
    exists: bool = False
    message_count: int = 0
    action_record_count: int = 0
    is_processing: bool = False


class DeletePreviewData(BaseModel):
    """删除前的影响面统计预览。"""

    requested_count: int = 0
    total_streams: int = 0
    total_messages: int = 0
    total_action_records: int = 0
    processing_stream_ids: list[str] = Field(default_factory=list)
    missing_stream_ids: list[str] = Field(default_factory=list)
    streams: list[PreviewItem] = Field(default_factory=list)


class DeletedItem(BaseModel):
    """成功删除的流明细。"""

    stream_id: str
    display_name: str
    platform: str = ""
    chat_type: str = ""
    deleted_messages: int = 0
    deleted_action_records: int = 0


class SkippedItem(BaseModel):
    """被跳过的流及原因。"""

    stream_id: str
    reason: str


class FailedItem(BaseModel):
    """删除失败的流及错误信息。"""

    stream_id: str
    error: str


class BatchDeleteSummary(BaseModel):
    """批量删除汇总。"""

    requested_count: int = 0
    deleted_count: int = 0
    skipped_count: int = 0
    failed_count: int = 0
    total_deleted_messages: int = 0
    total_deleted_action_records: int = 0


class BatchDeleteResult(BaseModel):
    """批量删除结果。"""

    deleted: list[DeletedItem] = Field(default_factory=list)
    skipped: list[SkippedItem] = Field(default_factory=list)
    failed: list[FailedItem] = Field(default_factory=list)
    summary: BatchDeleteSummary = Field(default_factory=BatchDeleteSummary)


# ---------------------------------------------------------------------------
# 框架依赖装载（延迟导入，便于单测注入）
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class FrameworkDeps:
    """核心数据库模型与事务/缓存工具。"""

    chat_streams: Any
    messages: Any
    action_records: Any
    person_info: Any
    get_db_session: Callable[[], Any]
    invalidate_model_cache: Callable[[Any], Any]


def load_framework_deps() -> FrameworkDeps:
    """从 Neo-MoFox 核心装载数据库模型与工具（仅核心三表 + person_info）。"""

    from src.core.models.sql_alchemy import (
        ActionRecords,
        ChatStreams,
        Messages,
        PersonInfo,
    )
    from src.kernel.db import get_db_session, invalidate_model_cache

    return FrameworkDeps(
        chat_streams=ChatStreams,
        messages=Messages,
        action_records=ActionRecords,
        person_info=PersonInfo,
        get_db_session=get_db_session,
        invalidate_model_cache=invalidate_model_cache,
    )


_STREAM_MANAGER_CANDIDATES = (
    ("src.core.managers.stream_manager", "get_stream_manager"),
    ("src.core.managers", "get_stream_manager"),
    ("src.core.stream_manager", "get_stream_manager"),
    ("src.core.utils.stream_manager", "get_stream_manager"),
)


def load_stream_manager() -> Any | None:
    """按多个候选路径解析核心 ``StreamManager`` 单例；失败返回 ``None``。"""

    for module_name, attribute in _STREAM_MANAGER_CANDIDATES:
        try:
            module = importlib.import_module(module_name)
        except ImportError:
            continue
        getter = getattr(module, attribute, None)
        if not callable(getter):
            continue
        try:
            return getter()
        except Exception as exc:
            logger.error(
                f"获取 StreamManager 失败（{module_name}）: {exc}", exc_info=True
            )
            return None
    return None


# ---------------------------------------------------------------------------
# 通用小工具
# ---------------------------------------------------------------------------


def _row_value(row: Any, attribute: str, default: Any = None) -> Any:
    """兼容 ORM 对象与字典读取字段。"""

    if row is None:
        return default
    if isinstance(row, dict):
        return row.get(attribute, default)
    return getattr(row, attribute, default)


def _row_text(row: Any, attribute: str) -> str:
    """读取字段并转为去空白字符串；空值返回空串。"""

    value = _row_value(row, attribute, None)
    if value is None:
        return ""
    return str(value).strip()


def _optional_text(row: Any, attribute: str) -> str | None:
    """读取可选字符串字段。"""

    text = _row_text(row, attribute)
    return text or None


def normalize_time(raw: Any) -> tuple[str | None, float | None]:
    """把时间字段规范化为 (ISO 字符串, epoch 秒)。

    兼容 ``datetime``、epoch 秒/毫秒（数字或数字字符串）与 ISO 8601 字符串。
    无法解析的值返回 ``(None, None)``，不抛异常。
    """

    if raw is None or isinstance(raw, bool):
        return None, None
    if isinstance(raw, datetime):
        moment = raw if raw.tzinfo is not None else raw.replace(tzinfo=UTC)
        return moment.isoformat(), moment.timestamp()
    if isinstance(raw, (int, float)):
        value = float(raw)
        if not math.isfinite(value) or value <= 0:
            return None, None
        if value > _MILLISECOND_THRESHOLD:
            value /= 1000.0
        try:
            moment = datetime.fromtimestamp(value, tz=UTC)
        except (OverflowError, OSError, ValueError):
            return None, None
        return moment.isoformat(), value
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return None, None
        try:
            numeric = float(text)
        except ValueError:
            numeric = None
        if numeric is not None:
            return normalize_time(numeric)
        try:
            moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return None, None
        return normalize_time(moment)
    return None, None


# ---------------------------------------------------------------------------
# 核心服务
# ---------------------------------------------------------------------------


class ChatStreamCleanerService:
    """消息流列表查询、删除预览与批量彻底删除。"""

    def __init__(
        self,
        config: ChatStreamCleanerConfig,
        *,
        deps: FrameworkDeps | None = None,
        stream_manager: Any | None = None,
        stream_manager_loader: Callable[[], Any | None] | None = None,
    ) -> None:
        """初始化服务；依赖可注入以便单测。"""

        self._config = config
        self._deps = deps
        self._stream_manager = stream_manager
        self._stream_manager_resolved = stream_manager is not None
        self._stream_manager_loader = stream_manager_loader or load_stream_manager

    @property
    def config(self) -> ChatStreamCleanerConfig:
        """返回当前配置。"""

        return self._config

    # -- 依赖 ------------------------------------------------------------

    def _require_deps(self) -> FrameworkDeps:
        """延迟装载核心数据库依赖并缓存。"""

        if self._deps is None:
            self._deps = load_framework_deps()
        return self._deps

    def _get_stream_manager(self) -> Any | None:
        """延迟解析 StreamManager 单例（只解析一次，失败按 None 处理）。"""

        if not self._stream_manager_resolved:
            self._stream_manager = self._stream_manager_loader()
            self._stream_manager_resolved = True
        return self._stream_manager

    async def _get_live_stream(self, stream_manager: Any, stream_id: str) -> Any | None:
        """只读获取 StreamManager 中的内存对象。"""

        if stream_manager is None:
            return None
        getter = getattr(stream_manager, "get_stream", None)
        if callable(getter):
            try:
                live = getter(stream_id)
                if inspect.isawaitable(live):
                    live = await live
                return live
            except Exception as exc:
                logger.warning(
                    f"读取 StreamManager 内存流失败: stream_id={stream_id!r}: {exc}"
                )
                return None
        for attr in ("_streams", "_stream_cache", "streams"):
            mapping = getattr(stream_manager, attr, None)
            if isinstance(mapping, dict):
                return mapping.get(stream_id)
        return None

    async def _live_state(self, stream_id: str) -> tuple[bool, int]:
        """返回 (是否处理中, 未读消息数)。"""

        live = await self._get_live_stream(self._get_stream_manager(), stream_id)
        if live is None:
            return False, 0
        processing = bool(_row_value(live, "is_chatter_processing", False))
        unread_raw = _row_value(live, "unread_messages", ())
        try:
            unread = len(unread_raw) if unread_raw is not None else 0
        except TypeError:
            unread = 0
        return processing, max(int(unread), 0)

    # -- 展示名 ----------------------------------------------------------

    @staticmethod
    def _display_name(stream_row: Any, person_row: Any = None) -> str:
        """解析展示名：群聊优先 group_name / group_id，私聊取人物昵称/备注。"""

        stream_id = _row_text(stream_row, "stream_id")
        chat_type = _row_text(stream_row, "chat_type").lower()
        group_name = _row_text(stream_row, "group_name")
        group_id = _row_text(stream_row, "group_id")
        person_id = _row_text(stream_row, "person_id")
        if chat_type == "group" or (group_id and not person_id):
            return group_name or group_id or stream_id or "未命名聊天流"
        if person_row is not None:
            for attribute in _PERSON_NAME_ATTRS:
                value = _row_value(person_row, attribute, None)
                if isinstance(value, str) and value.strip():
                    return value.strip()
        return person_id or stream_id or "未命名聊天流"

    async def _fetch_person_map(
        self,
        session: Any,
        deps: FrameworkDeps,
        person_ids: set[str],
    ) -> dict[str, Any]:
        """按 person_id 批量读取人物信息（只读）。"""

        if not person_ids:
            return {}
        person_col = getattr(deps.person_info, "person_id", None)
        if person_col is None:
            return {}
        rows = (
            (
                await session.execute(
                    select(deps.person_info).where(person_col.in_(person_ids))
                )
            )
            .scalars()
            .all()
        )
        result: dict[str, Any] = {}
        for row in rows:
            person_id = _row_text(row, "person_id")
            if person_id:
                result[person_id] = row
        return result

    async def _fetch_single_person(
        self,
        session: Any,
        deps: FrameworkDeps,
        person_id: str,
    ) -> Any | None:
        """读取单个人物信息（只读）。"""

        person_col = getattr(deps.person_info, "person_id", None)
        if not person_id or person_col is None:
            return None
        return (
            (
                await session.execute(
                    select(deps.person_info).where(person_col == person_id)
                )
            )
            .scalars()
            .first()
        )

    # -- 列表查询 --------------------------------------------------------

    async def list_streams(
        self,
        platform: str | None = None,
        chat_type: str | None = None,
        keyword: str | None = None,
    ) -> StreamListData:
        """查询聊天流列表及统计（SQL 聚合一并查询，避免 N+1）。"""

        deps = self._require_deps()
        async with deps.get_db_session() as session:
            stream_rows = (
                (
                    await session.execute(
                        select(deps.chat_streams).order_by(
                            deps.chat_streams.last_active_time.desc()
                        )
                    )
                )
                .scalars()
                .all()
            )
            message_rows = (
                await session.execute(
                    select(deps.messages.stream_id, func.count()).group_by(
                        deps.messages.stream_id
                    )
                )
            ).all()
            action_rows = (
                await session.execute(
                    select(deps.action_records.stream_id, func.count()).group_by(
                        deps.action_records.stream_id
                    )
                )
            ).all()
            person_ids = {
                person_id
                for row in stream_rows
                if (person_id := _optional_text(row, "person_id")) is not None
            }
            persons = await self._fetch_person_map(session, deps, person_ids)

        message_counts = {
            str(stream_id): int(count or 0)
            for stream_id, count in message_rows
            if stream_id is not None
        }
        action_counts = {
            str(stream_id): int(count or 0)
            for stream_id, count in action_rows
            if stream_id is not None
        }

        all_items: list[StreamItem] = []
        for row in stream_rows:
            stream_id = _row_text(row, "stream_id")
            if not stream_id:
                continue
            person_id = _optional_text(row, "person_id")
            person_row = persons.get(person_id) if person_id else None
            is_processing, unread_count = await self._live_state(stream_id)
            time_text, time_ts = normalize_time(
                _row_value(row, "last_active_time", None)
            )
            all_items.append(
                StreamItem(
                    stream_id=stream_id,
                    display_name=self._display_name(row, person_row),
                    platform=_row_text(row, "platform"),
                    chat_type=_row_text(row, "chat_type"),
                    person_id=person_id,
                    group_id=_optional_text(row, "group_id"),
                    group_name=_optional_text(row, "group_name"),
                    message_count=message_counts.get(stream_id, 0),
                    action_record_count=action_counts.get(stream_id, 0),
                    last_active_time=time_text,
                    last_active_time_ts=time_ts,
                    is_processing=is_processing,
                    unread_count=unread_count,
                )
            )

        platforms = sorted({item.platform for item in all_items if item.platform})
        chat_types = sorted({item.chat_type for item in all_items if item.chat_type})

        wanted_platform = (platform or "").strip()
        wanted_chat_type = (chat_type or "").strip()
        wanted_keyword = (keyword or "").strip().casefold()

        filtered: list[StreamItem] = []
        for item in all_items:
            if wanted_platform and item.platform != wanted_platform:
                continue
            if wanted_chat_type and item.chat_type != wanted_chat_type:
                continue
            if wanted_keyword:
                haystack = " ".join(
                    part
                    for part in (
                        item.stream_id,
                        item.display_name,
                        item.group_name or "",
                        item.group_id or "",
                        item.person_id or "",
                        item.platform,
                    )
                    if part
                ).casefold()
                if wanted_keyword not in haystack:
                    continue
            filtered.append(item)

        return StreamListData(
            items=filtered,
            total=len(filtered),
            platforms=platforms,
            chat_types=chat_types,
        )

    # -- 删除预览 --------------------------------------------------------

    async def preview_delete(self, stream_ids: list[str]) -> DeletePreviewData:
        """统计待删除流的影响面（只读，不执行任何修改）。"""

        ids = self._normalize_stream_ids(stream_ids)
        deps = self._require_deps()
        async with deps.get_db_session() as session:
            rows = (
                (
                    await session.execute(
                        select(deps.chat_streams).where(
                            deps.chat_streams.stream_id.in_(ids)
                        )
                    )
                )
                .scalars()
                .all()
            )
            message_rows = (
                await session.execute(
                    select(deps.messages.stream_id, func.count())
                    .where(deps.messages.stream_id.in_(ids))
                    .group_by(deps.messages.stream_id)
                )
            ).all()
            action_rows = (
                await session.execute(
                    select(deps.action_records.stream_id, func.count())
                    .where(deps.action_records.stream_id.in_(ids))
                    .group_by(deps.action_records.stream_id)
                )
            ).all()
            person_ids = {
                person_id
                for row in rows
                if (person_id := _optional_text(row, "person_id")) is not None
            }
            persons = await self._fetch_person_map(session, deps, person_ids)

        message_counts = {
            str(sid): int(count or 0) for sid, count in message_rows if sid is not None
        }
        action_counts = {
            str(sid): int(count or 0) for sid, count in action_rows if sid is not None
        }
        rows_by_id = {_row_text(row, "stream_id"): row for row in rows}

        items: list[PreviewItem] = []
        processing_ids: list[str] = []
        missing_ids: list[str] = []
        total_messages = 0
        total_actions = 0
        for stream_id in ids:
            row = rows_by_id.get(stream_id)
            if row is None:
                missing_ids.append(stream_id)
                items.append(PreviewItem(stream_id=stream_id, display_name=stream_id))
                continue
            person_id = _optional_text(row, "person_id")
            person_row = persons.get(person_id) if person_id else None
            is_processing, _ = await self._live_state(stream_id)
            message_count = message_counts.get(stream_id, 0)
            action_count = action_counts.get(stream_id, 0)
            total_messages += message_count
            total_actions += action_count
            if is_processing:
                processing_ids.append(stream_id)
            items.append(
                PreviewItem(
                    stream_id=stream_id,
                    display_name=self._display_name(row, person_row),
                    platform=_row_text(row, "platform") or None,
                    chat_type=_row_text(row, "chat_type") or None,
                    exists=True,
                    message_count=message_count,
                    action_record_count=action_count,
                    is_processing=is_processing,
                )
            )

        return DeletePreviewData(
            requested_count=len(ids),
            total_streams=len(rows_by_id),
            total_messages=total_messages,
            total_action_records=total_actions,
            processing_stream_ids=processing_ids,
            missing_stream_ids=missing_ids,
            streams=items,
        )

    # -- 批量彻底删除 ----------------------------------------------------

    async def batch_delete_streams(
        self,
        stream_ids: list[str],
        *,
        force: bool = False,
    ) -> BatchDeleteResult:
        """批量彻底删除核心三表中目标流的数据并清理核心缓存。"""

        if not self._config.enabled:
            raise PluginDisabledError(
                "插件已在配置中关闭（chat_stream_manager.enabled = false）"
            )
        ids = self._normalize_stream_ids(stream_ids)
        deps = self._require_deps()
        stream_manager = self._get_stream_manager()

        deleted: list[DeletedItem] = []
        skipped: list[SkippedItem] = []
        failed: list[FailedItem] = []

        for stream_id in ids:
            try:
                outcome = await self._delete_one(
                    deps,
                    stream_manager,
                    stream_id,
                    force=force,
                )
            except Exception as exc:
                logger.error(
                    f"删除消息流失败: stream_id={stream_id!r}: {exc}",
                    exc_info=True,
                )
                failed.append(
                    FailedItem(
                        stream_id=stream_id,
                        error=str(exc) or exc.__class__.__name__,
                    )
                )
                continue
            if outcome is None:
                skipped.append(SkippedItem(stream_id=stream_id, reason="not_found"))
            elif isinstance(outcome, str):
                skipped.append(SkippedItem(stream_id=stream_id, reason=outcome))
            else:
                deleted.append(outcome)

        self._invalidate_model_cache(deps)

        return BatchDeleteResult(
            deleted=deleted,
            skipped=skipped,
            failed=failed,
            summary=BatchDeleteSummary(
                requested_count=len(ids),
                deleted_count=len(deleted),
                skipped_count=len(skipped),
                failed_count=len(failed),
                total_deleted_messages=sum(item.deleted_messages for item in deleted),
                total_deleted_action_records=sum(
                    item.deleted_action_records for item in deleted
                ),
            ),
        )

    async def _delete_one(
        self,
        deps: FrameworkDeps,
        stream_manager: Any | None,
        stream_id: str,
        *,
        force: bool,
    ) -> DeletedItem | str | None:
        """删除单个流；返回 DeletedItem、跳过原因或 None（不存在）。"""

        async with deps.get_db_session() as session:
            try:
                row = (
                    (
                        await session.execute(
                            select(deps.chat_streams).where(
                                deps.chat_streams.stream_id == stream_id
                            )
                        )
                    )
                    .scalars()
                    .first()
                )
                if row is None:
                    return None

                if self._config.block_if_processing and not force:
                    is_processing, _ = await self._live_state(stream_id)
                    if is_processing:
                        return "chatter_processing"

                person_id = _optional_text(row, "person_id")
                person_row = None
                if person_id and _row_text(row, "chat_type").lower() != "group":
                    person_row = await self._fetch_single_person(
                        session, deps, person_id
                    )
                display_name = self._display_name(row, person_row)
                platform = _row_text(row, "platform")
                chat_type = _row_text(row, "chat_type")

                message_result = await session.execute(
                    sql_delete(deps.messages).where(
                        deps.messages.stream_id == stream_id
                    )
                )
                deleted_messages = max(
                    int(getattr(message_result, "rowcount", 0) or 0), 0
                )
                deleted_actions = 0
                if self._config.delete_action_records:
                    action_result = await session.execute(
                        sql_delete(deps.action_records).where(
                            deps.action_records.stream_id == stream_id
                        )
                    )
                    deleted_actions = max(
                        int(getattr(action_result, "rowcount", 0) or 0), 0
                    )
                stream_result = await session.execute(
                    sql_delete(deps.chat_streams).where(
                        deps.chat_streams.stream_id == stream_id
                    )
                )
                await session.commit()
                if int(getattr(stream_result, "rowcount", 0) or 0) <= 0:
                    return None
            except Exception:
                try:
                    await session.rollback()
                except Exception:
                    logger.error(
                        f"回滚删除消息流事务失败: stream_id={stream_id!r}",
                        exc_info=True,
                    )
                raise

        self._clear_stream_manager_cache(stream_manager, stream_id)
        logger.info(
            "删除消息流: "
            f"stream_id={stream_id!r}, platform={platform!r}, chat_type={chat_type!r}, "
            f"deleted_messages={deleted_messages}, "
            f"deleted_action_records={deleted_actions}, force={force}"
        )
        return DeletedItem(
            stream_id=stream_id,
            display_name=display_name,
            platform=platform,
            chat_type=chat_type,
            deleted_messages=deleted_messages,
            deleted_action_records=deleted_actions,
        )

    # -- 缓存失效 --------------------------------------------------------

    @staticmethod
    def _clear_stream_manager_cache(stream_manager: Any | None, stream_id: str) -> None:
        """按 stream_id 精准清理内存流与 get_stream_info 的 alru_cache。"""

        if stream_manager is None:
            return
        clear_cache = getattr(stream_manager, "clear_cache", None)
        if callable(clear_cache):
            try:
                clear_cache(stream_id)
            except Exception as exc:
                logger.error(
                    f"清理 StreamManager 缓存失败: stream_id={stream_id!r}: {exc}",
                    exc_info=True,
                )
        get_stream_info = getattr(stream_manager, "get_stream_info", None)
        cache_invalidate = getattr(get_stream_info, "cache_invalidate", None)
        if callable(cache_invalidate):
            try:
                cache_invalidate(stream_id)
            except Exception as exc:
                logger.error(
                    f"失效 get_stream_info 缓存失败: stream_id={stream_id!r}: {exc}",
                    exc_info=True,
                )

    def _invalidate_model_cache(self, deps: FrameworkDeps) -> None:
        """失效核心三表的查询缓存（只涉及三张允许触碰的表）。"""

        for model in (deps.messages, deps.action_records, deps.chat_streams):
            try:
                deps.invalidate_model_cache(model)
            except Exception as exc:
                model_name = getattr(model, "__name__", model)
                logger.error(
                    f"失效模型查询缓存失败: model={model_name!r}: {exc}",
                    exc_info=True,
                )

    # -- 参数校验 --------------------------------------------------------

    def _normalize_stream_ids(self, stream_ids: Any) -> list[str]:
        """去空、去重并校验批量上限。"""

        if stream_ids is None or isinstance(stream_ids, (str, bytes)):
            raise StreamCleanerError("stream_ids 必须是字符串数组")
        try:
            raw_items = list(stream_ids)
        except TypeError as exc:
            raise StreamCleanerError("stream_ids 必须是字符串数组") from exc
        ordered: list[str] = []
        seen: set[str] = set()
        for raw in raw_items:
            if not isinstance(raw, str):
                raise StreamCleanerError("stream_ids 必须全部为字符串")
            stream_id = raw.strip()
            if not stream_id or stream_id in seen:
                continue
            seen.add(stream_id)
            ordered.append(stream_id)
        if not ordered:
            raise StreamCleanerError("stream_ids 不能为空")
        if len(ordered) > self._config.max_batch_size:
            max_batch = self._config.max_batch_size
            raise StreamCleanerError(
                f"单次最多处理 {max_batch} 条消息流，当前 {len(ordered)} 条"
            )
        return ordered


__all__ = [
    "BatchDeleteResult",
    "BatchDeleteSummary",
    "ChatStreamCleanerService",
    "DeletedItem",
    "DeletePreviewData",
    "FailedItem",
    "FrameworkDeps",
    "PluginDisabledError",
    "PreviewItem",
    "SkippedItem",
    "StreamCleanerError",
    "StreamItem",
    "StreamListData",
    "load_framework_deps",
    "load_stream_manager",
    "normalize_time",
]
