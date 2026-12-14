"""核心服务单元测试：三表删除、缓存失效、保护逻辑与跨表隔离。"""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from helpers import (
    ActionRecords,
    ChatStreams,
    CleanerEnv,
    Messages,
    OtherPluginData,
    PersonInfo,
    seed_basic,
)
from sqlalchemy import event, select

from chat_stream_manager.config import ChatStreamCleanerConfig
from chat_stream_manager.service import (
    ChatStreamCleanerService,
    PluginDisabledError,
    StreamCleanerError,
    normalize_time,
)


async def _seed(env: CleanerEnv) -> None:
    rows = seed_basic([])
    await env.add(*rows)


# ---------------------------------------------------------------------------
# 列表查询
# ---------------------------------------------------------------------------


async def test_list_streams_aggregates_counts_display_names_and_live_state() -> None:
    """列表应带上消息/动作计数、展示名、排序与内存态。"""

    live = {
        "s1": SimpleNamespace(is_chatter_processing=True, unread_messages=["u1", "u2"]),
    }
    env = CleanerEnv(live=live)
    await env.setup()
    try:
        await _seed(env)
        data = await env.service.list_streams()

        assert data.total == 2
        assert data.platforms == ["dsh", "qq"]
        assert data.chat_types == ["group", "private"]

        first, second = data.items
        # 按 last_active_time DESC 排序
        assert first.stream_id == "s1"
        assert first.display_name == "小明"
        assert first.platform == "qq"
        assert first.chat_type == "private"
        assert first.message_count == 3
        assert first.action_record_count == 2
        assert first.is_processing is True
        assert first.unread_count == 2
        assert first.last_active_time_ts == 2000.0
        assert first.last_active_time is not None

        assert second.stream_id == "s2"
        assert second.display_name == "开发群"
        assert second.platform == "dsh"
        assert second.chat_type == "group"
        assert second.message_count == 2
        assert second.action_record_count == 1
        assert second.is_processing is False
        assert second.unread_count == 0
    finally:
        await env.dispose()


async def test_list_streams_filters() -> None:
    """平台、类型与关键词过滤应生效。"""

    env = CleanerEnv()
    await env.setup()
    try:
        await _seed(env)

        by_platform = await env.service.list_streams(platform="dsh")
        assert [item.stream_id for item in by_platform.items] == ["s2"]
        # 可选项仍基于全集
        assert by_platform.platforms == ["dsh", "qq"]
        assert by_platform.chat_types == ["group", "private"]

        by_type = await env.service.list_streams(chat_type="private")
        assert [item.stream_id for item in by_type.items] == ["s1"]

        by_group_name = await env.service.list_streams(keyword="开发群")
        assert [item.stream_id for item in by_group_name.items] == ["s2"]

        by_person = await env.service.list_streams(keyword="P1")
        assert [item.stream_id for item in by_person.items] == ["s1"]

        by_platform_keyword = await env.service.list_streams(keyword="qq")
        assert [item.stream_id for item in by_platform_keyword.items] == ["s1"]

        no_match = await env.service.list_streams(keyword="不存在的关键词")
        assert no_match.total == 0
        assert no_match.items == []
    finally:
        await env.dispose()


async def test_list_streams_uses_fixed_number_of_queries() -> None:
    """列表聚合必须是固定条数 SQL，不随流数量增长（禁止 N+1）。"""

    env = CleanerEnv()
    await env.setup()
    try:
        await _seed(env)
        statements: list[str] = []

        def _before_cursor_execute(
            _conn: object,
            _cursor: object,
            statement: str,
            _parameters: object,
            _context: object,
            _executemany: bool,
        ) -> None:
            statements.append(statement)

        event.listen(
            env.engine.sync_engine, "before_cursor_execute", _before_cursor_execute
        )
        try:
            await env.service.list_streams()
        finally:
            event.remove(
                env.engine.sync_engine, "before_cursor_execute", _before_cursor_execute
            )
        select_count = sum(
            1 for sql in statements if sql.lstrip().upper().startswith("SELECT")
        )
        assert select_count <= 5
    finally:
        await env.dispose()


# ---------------------------------------------------------------------------
# 删除预览
# ---------------------------------------------------------------------------


async def test_preview_delete_reports_totals_and_processing() -> None:
    """预览应汇总流/消息/动作数量、处理中流与不存在的流。"""

    live = {
        "s1": SimpleNamespace(is_chatter_processing=True, unread_messages=[]),
    }
    env = CleanerEnv(live=live)
    await env.setup()
    try:
        await _seed(env)
        preview = await env.service.preview_delete(["s1", "s2", "missing", "s1"])

        assert preview.requested_count == 3
        assert preview.total_streams == 2
        assert preview.total_messages == 5
        assert preview.total_action_records == 3
        assert preview.processing_stream_ids == ["s1"]
        assert preview.missing_stream_ids == ["missing"]
        assert len(preview.streams) == 3

        by_id = {item.stream_id: item for item in preview.streams}
        assert by_id["s1"].exists is True
        assert by_id["s1"].display_name == "小明"
        assert by_id["s1"].message_count == 3
        assert by_id["s1"].action_record_count == 2
        assert by_id["s1"].is_processing is True
        assert by_id["s2"].display_name == "开发群"
        assert by_id["missing"].exists is False
        assert by_id["missing"].display_name == "missing"
    finally:
        await env.dispose()


async def test_preview_and_batch_validate_batch_limits() -> None:
    """空数组与超过上限的批量应被拒绝。"""

    env = CleanerEnv(config=ChatStreamCleanerConfig(max_batch_size=2))
    await env.setup()
    try:
        await _seed(env)
        with pytest.raises(StreamCleanerError) as exc_info:
            await env.service.preview_delete([])
        assert exc_info.value.status_code == 400

        with pytest.raises(StreamCleanerError):
            await env.service.preview_delete(["s1", "s2", "s3"])

        with pytest.raises(StreamCleanerError):
            await env.service.batch_delete_streams(["s1", "s2", "s3"])
    finally:
        await env.dispose()


# ---------------------------------------------------------------------------
# 批量彻底删除
# ---------------------------------------------------------------------------


async def test_batch_delete_removes_only_target_stream_across_three_tables() -> None:
    """只删除目标流的三表记录，其他流、人物信息与其他插件表不受影响。"""

    env = CleanerEnv()
    await env.setup()
    try:
        await _seed(env)
        result = await env.service.batch_delete_streams(["s1"])

        assert result.summary.requested_count == 1
        assert result.summary.deleted_count == 1
        assert result.summary.skipped_count == 0
        assert result.summary.failed_count == 0
        assert result.summary.total_deleted_messages == 3
        assert result.summary.total_deleted_action_records == 2
        assert len(result.deleted) == 1

        deleted = result.deleted[0]
        assert deleted.stream_id == "s1"
        assert deleted.display_name == "小明"
        assert deleted.platform == "qq"
        assert deleted.chat_type == "private"
        assert deleted.deleted_messages == 3
        assert deleted.deleted_action_records == 2

        # 目标流三表清零
        assert await env.count(ChatStreams, "s1") == 0
        assert await env.count(Messages, "s1") == 0
        assert await env.count(ActionRecords, "s1") == 0

        # 非目标流不受影响
        assert await env.count(ChatStreams, "s2") == 1
        assert await env.count(Messages, "s2") == 2
        assert await env.count(ActionRecords, "s2") == 1

        # 人物信息与其他插件数据丝毫不受影响
        assert await env.count(PersonInfo) == 2
        assert await env.count(OtherPluginData) == 2
        others = await env.all(OtherPluginData)
        assert {row.stream_id for row in others} == {"s1", "s2"}

        # 删除后立即查询数据库看不到目标流
        async with env.session_factory() as session:
            streams = (await session.execute(select(ChatStreams))).scalars().all()
            assert [row.stream_id for row in streams] == ["s2"]

        # 核心三表查询缓存失效
        assert Messages in env.invalidated_models
        assert ActionRecords in env.invalidated_models
        assert ChatStreams in env.invalidated_models

        # 精准按 stream_id 清理两层内存缓存
        assert env.stream_manager.clear_calls == ["s1"]
        assert env.stream_manager.cache_invalidate_calls == ["s1"]
    finally:
        await env.dispose()


async def test_delete_action_records_false_keeps_action_records() -> None:
    """关闭 action_records 删除时只删 messages 与 chat_streams。"""

    env = CleanerEnv(config=ChatStreamCleanerConfig(delete_action_records=False))
    await env.setup()
    try:
        await _seed(env)
        result = await env.service.batch_delete_streams(["s1"])

        assert result.deleted[0].deleted_messages == 3
        assert result.deleted[0].deleted_action_records == 0
        assert result.summary.total_deleted_action_records == 0
        assert await env.count(Messages, "s1") == 0
        assert await env.count(ChatStreams, "s1") == 0
        # 动作记录保留，且其他流的动作记录不变
        assert await env.count(ActionRecords, "s1") == 2
        assert await env.count(ActionRecords, "s2") == 1
        # 缓存仍被正确失效
        assert ActionRecords in env.invalidated_models
    finally:
        await env.dispose()


async def test_processing_stream_skipped_and_force_overrides() -> None:
    """处理中的流默认跳过，force=True 时允许删除。"""

    live = {
        "s1": SimpleNamespace(is_chatter_processing=True, unread_messages=[]),
    }
    env = CleanerEnv(live=live)
    await env.setup()
    try:
        await _seed(env)
        blocked = await env.service.batch_delete_streams(["s1"])
        assert blocked.deleted == []
        assert len(blocked.skipped) == 1
        assert blocked.skipped[0].stream_id == "s1"
        assert blocked.skipped[0].reason == "chatter_processing"
        assert await env.count(ChatStreams, "s1") == 1
        assert await env.count(Messages, "s1") == 3

        forced = await env.service.batch_delete_streams(["s1"], force=True)
        assert forced.summary.deleted_count == 1
        assert forced.summary.skipped_count == 0
        assert await env.count(ChatStreams, "s1") == 0
        assert env.stream_manager.clear_calls == ["s1"]
    finally:
        await env.dispose()


async def test_block_if_processing_false_allows_delete_without_force() -> None:
    """关闭处理中保护后，无需 force 也能删除处理中的流。"""

    live = {
        "s1": SimpleNamespace(is_chatter_processing=True, unread_messages=[]),
    }
    env = CleanerEnv(
        config=ChatStreamCleanerConfig(block_if_processing=False),
        live=live,
    )
    await env.setup()
    try:
        await _seed(env)
        result = await env.service.batch_delete_streams(["s1"])
        assert result.summary.deleted_count == 1
        assert result.skipped == []
    finally:
        await env.dispose()


async def test_missing_stream_is_skipped_and_duplicates_are_removed() -> None:
    """重复 ID 去重；不存在的 ID 记入 skipped 而不是报错。"""

    env = CleanerEnv()
    await env.setup()
    try:
        await _seed(env)
        result = await env.service.batch_delete_streams(["s1", "s1", "nope"])

        assert result.summary.requested_count == 2
        assert result.summary.deleted_count == 1
        assert result.summary.skipped_count == 1
        assert result.summary.failed_count == 0
        assert result.deleted[0].stream_id == "s1"
        assert result.skipped[0].stream_id == "nope"
        assert result.skipped[0].reason == "not_found"
    finally:
        await env.dispose()


async def test_disabled_plugin_rejects_delete_but_allows_reads() -> None:
    """enabled=False 时删除接口拒绝（403 语义），列表仍可用。"""

    env = CleanerEnv(config=ChatStreamCleanerConfig(enabled=False))
    await env.setup()
    try:
        await _seed(env)
        with pytest.raises(PluginDisabledError) as exc_info:
            await env.service.batch_delete_streams(["s1"])
        assert exc_info.value.status_code == 403
        assert await env.count(ChatStreams, "s1") == 1

        # 只读接口不受影响
        data = await env.service.list_streams()
        assert data.total == 2
        preview = await env.service.preview_delete(["s1"])
        assert preview.total_streams == 1
    finally:
        await env.dispose()


async def test_single_failure_does_not_block_other_streams(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """单条流失败只记入 failed，不影响同批其余流。"""

    env = CleanerEnv()
    await env.setup()
    try:
        await _seed(env)
        original = env.service._delete_one

        async def flaky(deps, stream_manager, stream_id, *, force):
            if stream_id == "s1":
                raise RuntimeError("boom")
            return await original(deps, stream_manager, stream_id, force=force)

        monkeypatch.setattr(env.service, "_delete_one", flaky)
        result = await env.service.batch_delete_streams(["s1", "s2"])

        assert result.summary.deleted_count == 1
        assert result.summary.failed_count == 1
        assert result.deleted[0].stream_id == "s2"
        assert result.failed[0].stream_id == "s1"
        assert result.failed[0].error == "boom"
        assert await env.count(ChatStreams, "s1") == 1
        assert await env.count(ChatStreams, "s2") == 0
    finally:
        await env.dispose()


async def test_service_uses_injected_stream_manager_loader() -> None:
    """懒加载 StreamManager 失败时不阻塞 DB 删除。"""

    env = CleanerEnv(stream_manager=None)
    await env.setup()
    try:
        await _seed(env)
        service = ChatStreamCleanerService(
            ChatStreamCleanerConfig(),
            deps=env.deps,
            stream_manager_loader=lambda: None,
        )
        result = await service.batch_delete_streams(["s1"])
        assert result.summary.deleted_count == 1
        assert await env.count(ChatStreams, "s1") == 0
    finally:
        await env.dispose()


# ---------------------------------------------------------------------------
# 时间规范化
# ---------------------------------------------------------------------------


def test_normalize_time_handles_common_shapes() -> None:
    """时间字段兼容 datetime、epoch 秒/毫秒与 ISO 字符串。"""

    moment = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)
    assert normalize_time(moment)[1] == moment.timestamp()
    assert normalize_time(2000.0)[1] == 2000.0
    assert normalize_time(int(moment.timestamp() * 1000))[1] == moment.timestamp()
    assert normalize_time("2026-12-14T12:00:00Z")[1] == moment.timestamp()
    assert normalize_time("2000")[1] == 2000.0
    assert normalize_time(None) == (None, None)
    assert normalize_time("not-a-time") == (None, None)
    assert normalize_time(float("nan")) == (None, None)
    assert normalize_time(0) == (None, None)
