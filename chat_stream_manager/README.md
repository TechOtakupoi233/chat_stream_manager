# 消息流批量清理（chat_stream_manager）

一个独立、安全、零侵入的 Neo-MoFox 插件：在 `neo-mofox-webui` 的「插件中心」侧边栏增加 **「消息流管理」** 页面，用于查看、筛选并批量彻底删除核心聊天流及其历史消息与动作记录。

## 功能

- 展示所有聊天流：平台、类型、显示名、`stream_id`（可复制）、消息数、动作记录数、最后活跃时间、处理中/未读状态
- 筛选与搜索：按平台、聊天类型过滤；按名称 / `stream_id` / 平台 / 群号搜索（防抖 200ms）
- 编辑模式多选：全选当前过滤结果 / 取消全选 / 清空选择；浏览态默认不显示复选框，避免误操作
- 二次确认：删除前展示待清理流清单、合计消息数、动作记录数、处理中流提示，支持「强制删除正在处理中的流」
- 批量彻底删除：返回逐项明细（已删 / 跳过 / 失败）与汇总，并刷新列表

## 数据安全边界（硬性）

本插件**只**操作 Neo-MoFox 核心的三张聊天流相关表与核心内存缓存：

| 操作 | 对象 |
| --- | --- |
| 删除 | `chat_streams`、`messages`、`action_records`（可按配置保留 `action_records`） |
| 只读 | `person_info`（仅用于解析私聊展示名） |
| 清理内存 | `StreamManager.clear_cache(stream_id)`、`get_stream_info.cache_invalidate(stream_id)`、核心模型查询缓存 |

**严禁且不会触碰**：

- `booku_memory` 等任何记忆插件的表、向量库、文件；
- `dsh_adapter` 的 `session_summaries.json`、`session_ownership.json` 等摘要与状态数据；
- `person_info`、`images` / `image_descriptions` / `voices` / `voice_descriptions` / `videos` / `video_descriptions` 等跨流共享表；
- Neo-MoFox 核心源码与 `neo-mofox-webui` 本体。

## 安装（必须使用文件夹形态）

> **重要**：WebUI 的 `mode="html"` 页面注册要求插件以**文件夹**形式安装。
> `neo-mofox-webui` 的 `PluginUIService` 会检查 `get_plugin_path(plugin_name)` 是否为真实目录；若插件被加载为 `.mfp` / `.zip`，注册页面会失败。

```text
<Neo-MoFox>/
└── plugins/
    └── chat_stream_manager/      # 本目录（包含 manifest.json、plugin.py、ui/ 等）
```

步骤：

1. 将本仓库中的 `chat_stream_manager/` 整个目录复制到 `<Neo-MoFox>/plugins/chat_stream_manager/`：

   ```bash
   git clone <repo-url> /tmp/chat_stream_manager
   cp -r /tmp/chat_stream_manager/chat_stream_manager <Neo-MoFox>/plugins/chat_stream_manager
   ```

2. 重启 Neo-MoFox（或重载插件）。
3. 打开 WebUI：**插件中心 → 消息流管理**（页面路由：`/plugins/chat_stream_manager/stream_manager`）。

若误将插件打包为 `.mfp` 加载，插件会在日志中打印明确提示并**跳过页面注册**，HTTP API 仍可用，不影响其他功能。

## 配置

配置项直接位于插件配置对象（`ChatStreamCleanerConfig`）顶层：

| 字段 | 类型 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `enabled` | bool | `true` | 插件总开关；为 `false` 时删除接口返回 403，查看与预览仍可用 |
| `delete_action_records` | bool | `true` | 删流时是否一并删除 `action_records` 中该流的动作记录 |
| `block_if_processing` | bool | `true` | 流处于 `is_chatter_processing=True` 时默认跳过；请求带 `force=true` 可覆盖 |
| `max_batch_size` | int | `50` | 单次批量删除最大流数量（1..200） |
| `page_title` | str | `"消息流管理"` | 插件中心侧边栏标题 |
| `page_order` | int | `60` | 侧边栏排序权重 |

## HTTP API

- 前缀：`/webui/api/stream-manager`
- 鉴权：所有端点挂载 `VerifiedDep`（`from src.core.utils.security import VerifiedDep`），复用 WebUI 原生 Bearer Token / `X-API-Key`
- 响应信封（兼容 `sys.request` 拦截器）：

  ```json
  { "code": 200, "message": "ok", "data": { ... } }
  ```

  出错时返回对应 HTTP 状态码，响应体同样为信封（`data: null`、`message` 为可读错误）。

| 方法 | 路径 | 用途 | 参数 |
| --- | --- | --- | --- |
| GET | `/streams` | 消息流列表及统计 | Query: `platform?`, `chat_type?`, `keyword?` |
| POST | `/preview` | 删除前影响面统计 | `{"stream_ids": ["..."]}` |
| POST | `/batch-delete` | 批量彻底删除 | `{"stream_ids": ["..."], "force": false}` |

`batch-delete` 返回示例：

```json
{
  "deleted": [
    {
      "stream_id": "...",
      "display_name": "...",
      "platform": "dsh",
      "chat_type": "private",
      "deleted_messages": 42,
      "deleted_action_records": 5
    }
  ],
  "skipped": [{ "stream_id": "...", "reason": "chatter_processing" }],
  "failed": [{ "stream_id": "...", "error": "..." }],
  "summary": {
    "requested_count": 3,
    "deleted_count": 2,
    "skipped_count": 1,
    "failed_count": 0,
    "total_deleted_messages": 98,
    "total_deleted_action_records": 11
  }
}
```

跳过原因：`not_found`（流不存在）、`chatter_processing`（正在处理中，未开启 force）。

## 实现要点

- **删除方式**：在单个数据库事务中按 `stream_id` 批量 `DELETE`：
  1. `delete(Messages).where(stream_id == sid)`
  2. 若 `delete_action_records`：`delete(ActionRecords).where(stream_id == sid)`
  3. `delete(ChatStreams).where(stream_id == sid)`
  4. `commit()`

  不使用 `StreamManager.delete_stream()`（不删 `ActionRecords`、逐条删 `Messages`、缓存失效不完整）。
- **双层缓存失效**：
  - `invalidate_model_cache(Messages / ActionRecords / ChatStreams)`
  - `StreamManager.clear_cache(stream_id)`（仅按单个 `stream_id`，**绝不**无参调用清空全平台）
    + `StreamManager.get_stream_info.cache_invalidate(stream_id)`
- **无 N+1**：消息数与动作记录数通过 `GROUP BY stream_id` 一次聚合查询；人物展示名批量查询。
- **单条失败隔离**：批处理中某条流出错只记入 `failed` 并回滚该条事务，其余流不受影响。
- **前端沙箱约束**：
  - 页面为 HTML 片段，样式与脚本放在 Shadow Root 内；
  - 脚本通过 `document.querySelector(".html-sandbox-host").shadowRoot` 定位 DOM，不使用 `document.getElementById`；
  - 接口请求直接使用 `fetch` 并显式读取 `sessionStorage.neo_token` 作为 `X-API-Key`（同时兼容 HtmlSandbox 的 fetch 补丁），**不要用 `sys.request`**：其 axios 拦截器与沙箱 XHR 补丁会重复写入 `X-API-Key`，被拼接成 `"key, key"` 后触发 `VerifiedDep` 403；提示仍优先 `sys.ui.toast`，`entry_html` 不含 `<iframe>` / `<object>` / `<embed>`；
  - 脚本重载前通过 `window.__scDispose` 释放定时器与监听，避免泄漏。
- **框架规范**：不使用 `logger.exception`（Neo-MoFox 的 `Logger` 无此方法，统一 `logger.error(..., exc_info=True)`），不使用裸 `asyncio.create_task`。
  Ruff 的 `G201`（建议改 `logger.exception`）与 `BLE001`（宽泛捕获 `Exception`）在本插件属误报，检查时用 `--ignore G201,BLE001` 忽略。

## 已知边界

1. **聊天监视页实时同步**：删除后若另一个标签页开着「聊天监视」，需点击一次刷新或重新进入才会看到最新流列表（这是零侵入 WebUI 原生页面路线的固有边界）。
2. **新消息到达重建流**：已删除流对应群/好友若之后发来新消息，适配器会按平台语义创建一条全新空流（仅含新消息，旧历史已彻底清除）。
3. **跨插件数据隔离**：本插件仅删除核心聊天流、消息记录与动作记录，**不修改、不删除任何其他插件（尤其是记忆插件与会话摘要）的数据**。

## 测试与验收

### 单元测试

本仓库自带可在普通 Python 环境运行的单元测试（通过 `tests/conftest.py` 注入最小框架桩与内存 SQLite 数据库）：

```bash
pip install pytest pytest-asyncio sqlalchemy aiosqlite fastapi httpx
python -m pytest -p no:pylama
```

覆盖：三表彻底删除与跨表隔离、`delete_action_records=False`、查询/内存/`alru_cache` 缓存失效、处理中跳过与 `force`、批量上限、去重与不存在流、禁用状态、单条失败隔离、列表聚合无 N+1、路由鉴权/信封/422、生命周期注册/卸载与降级、静态资源规范、按 `PluginManager._load_from_folder` 顺序加载无循环导入、`page_id` 为合法 JS 标识符。

### 本机 Neo-MoFox 实装验证

```bash
MOFOX="C:/bot/Neo-Mofox/mofox-d2b604c5-f082-4aad-b75f-75758c326dda/mofox"
PY="$MOFOX/.venv/Scripts/python.exe"

# 1) 插件规范检查（0 FAIL）
"$PY" verify_plugin.py <repo>/chat_stream_manager --project-root "$MOFOX"

# 2) Ruff（使用框架配置；G201/BLE001 为误报，见上文框架规范）
uvx ruff check --config "$MOFOX/pyproject.toml" --ignore G201,BLE001 <repo>/chat_stream_manager

# 2.5) mpdt 插件检查（期望 0 错误；G201/BLE001 为可忽略警告）
mpdt plugin check --fix --level info <repo>/chat_stream_manager

# 3) 复制到 plugins/chat_stream_manager/ 后启动，确认日志出现：
#    「已注册 WebUI 页面: chat_stream_manager/stream_manager (mode=html)」
# 4) 浏览器进入 插件中心 → 消息流管理，手工验证列表/筛选/多选/预览/删除/亮暗色主题
```
