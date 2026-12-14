# chat_stream_manager

Neo-MoFox WebUI 消息流批量清理插件（`chat_stream_manager`）。

插件源码、安装说明与文档位于 [`chat_stream_manager/README.md`](chat_stream_manager/README.md)。

## 快速安装

> 必须以**文件夹**形式安装到 `<Neo-MoFox>/plugins/chat_stream_manager/`，不要打成 `.mfp`。

```bash
git clone <repo-url> /tmp/chat_stream_manager
cp -r /tmp/chat_stream_manager/chat_stream_manager <Neo-MoFox>/plugins/chat_stream_manager
```

启动后打开 WebUI：**插件中心 → 消息流管理**。

## 测试

```bash
pip install pytest pytest-asyncio sqlalchemy aiosqlite fastapi httpx
python -m pytest -p no:pylama
```
