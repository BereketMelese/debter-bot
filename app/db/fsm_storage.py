import json
from typing import Any

from aiogram.fsm.state import State
from aiogram.fsm.storage.base import BaseStorage, StateType, StorageKey
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import BotFSMState, utcnow


class SQLAlchemyFSMStorage(BaseStorage):
    """Database-backed FSM storage compatible with both SQLite WAL and PostgreSQL."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    @staticmethod
    def _make_key(key: StorageKey) -> str:
        return f"{key.bot_id}:{key.chat_id}:{key.user_id}:{key.thread_id or 0}:{key.destiny}"

    async def set_state(self, key: StorageKey, state: StateType = None) -> None:
        raw_key = self._make_key(key)
        resolved = state.state if isinstance(state, State) else state
        async with self._session_factory() as session:
            record = await session.get(BotFSMState, raw_key)
            if record is None:
                record = BotFSMState(
                    storage_key=raw_key, state=resolved, data_json="{}"
                )
                session.add(record)
            else:
                record.state = resolved
                record.updated_at = utcnow()
            await session.commit()

    async def get_state(self, key: StorageKey) -> str | None:
        raw_key = self._make_key(key)
        async with self._session_factory() as session:
            record = await session.get(BotFSMState, raw_key)
            return record.state if record else None

    async def set_data(self, key: StorageKey, data: dict[str, Any]) -> None:
        raw_key = self._make_key(key)
        payload = json.dumps(data, ensure_ascii=False)
        async with self._session_factory() as session:
            record = await session.get(BotFSMState, raw_key)
            if record is None:
                record = BotFSMState(
                    storage_key=raw_key, state=None, data_json=payload
                )
                session.add(record)
            else:
                record.data_json = payload
                record.updated_at = utcnow()
            await session.commit()

    async def get_data(self, key: StorageKey) -> dict[str, Any]:
        raw_key = self._make_key(key)
        async with self._session_factory() as session:
            record = await session.get(BotFSMState, raw_key)
            if not record or not record.data_json:
                return {}
            return dict(json.loads(record.data_json))

    async def close(self) -> None:
        return None
