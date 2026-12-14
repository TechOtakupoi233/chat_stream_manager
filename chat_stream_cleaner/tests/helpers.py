"""测试用数据库模型、内存环境与 StreamManager double。"""

from typing import Any

from sqlalchemy import Float, Integer, String, func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.pool import StaticPool

from chat_stream_cleaner.config import ChatStreamCleanerConfig
from chat_stream_cleaner.service import ChatStreamCleanerService, FrameworkDeps


class TestBase(DeclarativeBase):
    """测试用声明基类。"""


class ChatStreams(TestBase):
    """核心 chat_streams 表（字段与真实框架对齐）。"""

    __tablename__ = "chat_streams"

    stream_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    platform: Mapped[str] = mapped_column(String(32), default="")
    chat_type: Mapped[str] = mapped_column(String(16), default="private")
    person_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    group_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    group_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    last_active_time: Mapped[float] = mapped_column(Float, default=0.0)


class Messages(TestBase):
    """核心 messages 表。"""

    __tablename__ = "messages"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    stream_id: Mapped[str] = mapped_column(String(64), index=True)
    content: Mapped[str] = mapped_column(String(255), default="")


class ActionRecords(TestBase):
    """核心 action_records 表。"""

    __tablename__ = "action_records"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    stream_id: Mapped[str] = mapped_column(String(64), index=True)
    action_name: Mapped[str] = mapped_column(String(128), default="")


class PersonInfo(TestBase):
    """核心 person_info 表（只读）。"""

    __tablename__ = "person_info"

    person_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    nickname: Mapped[str | None] = mapped_column(String(128), nullable=True)
    remark: Mapped[str | None] = mapped_column(String(128), nullable=True)


class OtherPluginData(TestBase):
    """模拟其他插件的数据表（例如记忆插件），验证完全不受影响。"""

    __tablename__ = "booku_memory"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    stream_id: Mapped[str] = mapped_column(String(64), default="")
    content: Mapped[str] = mapped_column(String(255), default="")


class _StreamInfoProxy:
    """模拟带 alru_cache 的 get_stream_info。"""

    def __init__(self, calls: list[str]) -> None:
        self._calls = calls

    def cache_invalidate(self, stream_id: str) -> None:
        self._calls.append(stream_id)


class FakeStreamManager:
    """模拟核心 StreamManager 的内存态与缓存清理。"""

    def __init__(self, live: dict[str, Any] | None = None) -> None:
        self.live = live or {}
        self.clear_calls: list[str] = []
        self.cache_invalidate_calls: list[str] = []
        self.get_stream_info = _StreamInfoProxy(self.cache_invalidate_calls)

    def get_stream(self, stream_id: str) -> Any | None:
        return self.live.get(stream_id)

    def clear_cache(self, stream_id: str) -> None:
        self.clear_calls.append(stream_id)


class CleanerEnv:
    """一次单元测试使用的内存数据库 + 服务实例。"""

    def __init__(
        self,
        *,
        config: ChatStreamCleanerConfig | None = None,
        live: dict[str, Any] | None = None,
        stream_manager: Any | None = None,
    ) -> None:
        self.config = config or ChatStreamCleanerConfig()
        self.engine = create_async_engine(
            "sqlite+aiosqlite://",
            poolclass=StaticPool,
            connect_args={"check_same_thread": False},
        )
        self.session_factory = async_sessionmaker(self.engine, expire_on_commit=False)
        self.invalidated_models: list[Any] = []
        self.deps = FrameworkDeps(
            chat_streams=ChatStreams,
            messages=Messages,
            action_records=ActionRecords,
            person_info=PersonInfo,
            get_db_session=self.session_factory,
            invalidate_model_cache=self._invalidate,
        )
        self.stream_manager = (
            stream_manager if stream_manager is not None else FakeStreamManager(live)
        )
        self.service = ChatStreamCleanerService(
            self.config,
            deps=self.deps,
            stream_manager=self.stream_manager,
        )

    def _invalidate(self, model: Any) -> None:
        self.invalidated_models.append(model)

    async def setup(self) -> None:
        async with self.engine.begin() as connection:
            await connection.run_sync(TestBase.metadata.create_all)

    async def dispose(self) -> None:
        await self.engine.dispose()

    async def add(self, *rows: Any) -> None:
        async with self.session_factory() as session:
            session.add_all(rows)
            await session.commit()

    async def count(self, model: Any, stream_id: str | None = None) -> int:
        async with self.session_factory() as session:
            statement = select(func.count()).select_from(model)
            if stream_id is not None:
                statement = statement.where(model.stream_id == stream_id)
            return int((await session.execute(statement)).scalar_one())

    async def all(self, model: Any) -> list[Any]:
        async with self.session_factory() as session:
            return list((await session.execute(select(model))).scalars().all())


def seed_basic(env_rows: list[Any]) -> list[Any]:
    """构造标准测试数据：两个流、人物信息、消息、动作记录与其他插件数据。"""

    rows: list[Any] = [
        PersonInfo(person_id="p1", nickname="小明", remark="同桌"),
        PersonInfo(person_id="p2", nickname="小红", remark=None),
        ChatStreams(
            stream_id="s1",
            platform="qq",
            chat_type="private",
            person_id="p1",
            last_active_time=2000.0,
        ),
        ChatStreams(
            stream_id="s2",
            platform="dsh",
            chat_type="group",
            group_id="g1",
            group_name="开发群",
            last_active_time=1000.0,
        ),
        OtherPluginData(stream_id="s1", content="记忆数据不可删除"),
        OtherPluginData(stream_id="s2", content="另一条记忆数据"),
    ]
    rows.extend(Messages(stream_id="s1", content=f"m{i}") for i in range(3))
    rows.extend(Messages(stream_id="s2", content=f"n{i}") for i in range(2))
    rows.extend(ActionRecords(stream_id="s1", action_name=f"a{i}") for i in range(2))
    rows.append(ActionRecords(stream_id="s2", action_name="b0"))
    env_rows.extend(rows)
    return env_rows
