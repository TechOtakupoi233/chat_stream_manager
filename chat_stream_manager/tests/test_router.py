"""HTTP 路由测试：鉴权、BaseResponse 信封与参数校验。"""

from __future__ import annotations

from typing import Any

from conftest import TEST_TOKEN
from fastapi.testclient import TestClient
from helpers import ChatStreams, CleanerEnv, seed_basic

from chat_stream_manager.config import ChatStreamCleanerConfig
from chat_stream_manager.router import StreamCleanerRouter

AUTH_HEADERS = {"Authorization": f"Bearer {TEST_TOKEN}"}


class _PluginStub:
    """Router 所需的最小插件对象。"""

    def __init__(self, config: ChatStreamCleanerConfig, service: Any) -> None:
        self.config = config
        self.cleaner_service = service


def _make_client(env: CleanerEnv) -> tuple[StreamCleanerRouter, TestClient]:
    router = StreamCleanerRouter(_PluginStub(env.config, env.service))
    router.register_endpoints()
    return router, TestClient(router.app)


async def _seed(env: CleanerEnv) -> None:
    await env.add(*seed_basic([]))


def test_router_metadata() -> None:
    """路由名、前缀与 CORS 配置应符合设计。"""

    env = CleanerEnv()
    router = StreamCleanerRouter(_PluginStub(env.config, env.service))
    assert router.name == "stream_manager"
    assert router.custom_route_path == "/webui/api/stream-manager"
    assert router.cors_origins == ["*"]


async def test_all_endpoints_require_verified_dependency() -> None:
    """三个端点都必须挂载 VerifiedDep，未鉴权请求一律被拒绝。"""

    env = CleanerEnv()
    await env.setup()
    try:
        await _seed(env)
        router, client = _make_client(env)

        # 所有端点均挂载了依赖
        paths = {getattr(route, "path", "") for route in router.app.routes}
        assert {"/streams", "/preview", "/batch-delete"} <= paths
        for route in router.app.routes:
            if getattr(route, "path", "") in {"/streams", "/preview", "/batch-delete"}:
                assert len(route.dependant.dependencies) >= 1

        assert client.get("/streams").status_code == 401
        assert client.post("/preview", json={"stream_ids": ["s1"]}).status_code == 401
        assert (
            client.post(
                "/batch-delete", json={"stream_ids": ["s1"], "force": False}
            ).status_code
            == 401
        )
        # 未鉴权未产生删除
        assert await env.count(ChatStreams, "s1") == 1
    finally:
        await env.dispose()


async def test_success_responses_use_base_response_envelope() -> None:
    """成功响应严格符合 {code, message, data} 信封。"""

    env = CleanerEnv()
    await env.setup()
    try:
        await _seed(env)
        _, client = _make_client(env)

        listed = client.get("/streams", headers=AUTH_HEADERS)
        assert listed.status_code == 200
        body = listed.json()
        assert body["code"] == 200
        assert body["message"] == "ok"
        assert set(body["data"].keys()) >= {"items", "total", "platforms", "chat_types"}
        assert body["data"]["total"] == 2

        preview = client.post(
            "/preview", json={"stream_ids": ["s1", "s2"]}, headers=AUTH_HEADERS
        )
        assert preview.status_code == 200
        preview_body = preview.json()
        assert preview_body["code"] == 200
        assert preview_body["data"]["total_streams"] == 2
        assert preview_body["data"]["total_messages"] == 5
        assert preview_body["data"]["total_action_records"] == 3

        deleted = client.post(
            "/batch-delete",
            json={"stream_ids": ["s1"], "force": False},
            headers=AUTH_HEADERS,
        )
        assert deleted.status_code == 200
        deleted_body = deleted.json()
        assert deleted_body["code"] == 200
        assert deleted_body["data"]["summary"]["deleted_count"] == 1
        assert deleted_body["data"]["summary"]["total_deleted_messages"] == 3
    finally:
        await env.dispose()


async def test_disabled_plugin_returns_403_envelope() -> None:
    """enabled=False 时批量删除返回 403 与非 200 信封。"""

    env = CleanerEnv(config=ChatStreamCleanerConfig(enabled=False))
    await env.setup()
    try:
        await _seed(env)
        _, client = _make_client(env)
        response = client.post(
            "/batch-delete",
            json={"stream_ids": ["s1"]},
            headers=AUTH_HEADERS,
        )
        assert response.status_code == 403
        body = response.json()
        assert body["code"] == 403
        assert body["data"] is None
        assert body["message"]
    finally:
        await env.dispose()


async def test_invalid_stream_ids_return_400_envelope() -> None:
    """空数组与超长数组返回 400 校验错误信封。"""

    env = CleanerEnv(config=ChatStreamCleanerConfig(max_batch_size=2))
    await env.setup()
    try:
        await _seed(env)
        _, client = _make_client(env)

        for path in ("/preview", "/batch-delete"):
            empty = client.post(path, json={"stream_ids": []}, headers=AUTH_HEADERS)
            assert empty.status_code == 400
            empty_body = empty.json()
            assert empty_body["code"] == 400
            assert empty_body["data"] is None
            assert empty_body["message"]

            too_many = client.post(
                path,
                json={"stream_ids": ["s1", "s2", "s3"]},
                headers=AUTH_HEADERS,
            )
            assert too_many.status_code == 400
            assert too_many.json()["code"] == 400
    finally:
        await env.dispose()


async def test_malformed_body_returns_422() -> None:
    """请求体结构不合法（stream_ids 不是数组）由 FastAPI 返回 422。"""

    env = CleanerEnv()
    await env.setup()
    try:
        _, client = _make_client(env)
        response = client.post(
            "/preview",
            json={"stream_ids": "not-a-list"},
            headers=AUTH_HEADERS,
        )
        assert response.status_code == 422
    finally:
        await env.dispose()
