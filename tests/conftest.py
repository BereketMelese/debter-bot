from datetime import datetime, timezone
from pathlib import Path
from typing import Any, AsyncGenerator

import pytest
from aiogram import Bot, Dispatcher
from aiogram.client.session.base import BaseSession
from aiogram.exceptions import TelegramForbiddenError
from aiogram.methods import (
    AnswerCallbackQuery,
    EditMessageReplyMarkup,
    EditMessageText,
    GetMe,
    SendDocument,
    SendMessage,
    SendPhoto,
    TelegramMethod,
)
from aiogram.types import (
    CallbackQuery,
    Chat,
    Message,
    PhotoSize,
    ResponseParameters,
    Update,
    User,
)
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.config import Settings
from app.db.base import build_engine, build_session_factory
from app.main import create_dispatcher, init_schema

TEST_BOT_ID = 999000111
TEST_TOKEN = f"{TEST_BOT_ID}:AAFakeTokenForOfflineIntegrationTests123"


class RecordingBotSession(BaseSession):
    """Captures outgoing Telegram Bot API calls in memory without network access."""

    def __init__(self) -> None:
        super().__init__()
        self.calls: list[TelegramMethod[Any]] = []
        self.blocked_user_ids: set[int] = set()
        self._msg_seq = 1000

    async def close(self) -> None:
        return None

    def _fake_message(self, chat_id: int, text: str = "ok") -> dict[str, Any]:
        self._msg_seq += 1
        return {
            "message_id": self._msg_seq,
            "date": int(datetime.now(timezone.utc).timestamp()),
            "chat": {"id": chat_id, "type": "private"},
            "from": {
                "id": TEST_BOT_ID,
                "is_bot": True,
                "first_name": "DebterBot",
                "username": "debter_test_bot",
            },
            "text": text,
        }

    async def make_request(
        self,
        bot: Bot,
        method: TelegramMethod[Any],
        timeout: int | None = None,
    ) -> Any:
        self.calls.append(method)
        if isinstance(method, GetMe):
            return User(
                id=TEST_BOT_ID,
                is_bot=True,
                first_name="DebterBot",
                username="debter_test_bot",
            )
        if isinstance(method, SendMessage):
            target_chat = int(method.chat_id)
            if target_chat in self.blocked_user_ids:
                raise TelegramForbiddenError(
                    method=method, message="Forbidden: bot was blocked by the user"
                )
            raw = self._fake_message(target_chat, method.text)
            return Message.model_validate(raw)
        if isinstance(method, SendPhoto):
            target_chat = int(method.chat_id)
            raw = self._fake_message(target_chat, method.caption or "")
            raw["caption"] = method.caption or ""
            return Message.model_validate(raw)
        if isinstance(method, SendDocument):
            target_chat = int(method.chat_id)
            raw = self._fake_message(target_chat, method.caption or "")
            raw["caption"] = method.caption or ""
            return Message.model_validate(raw)
        if isinstance(method, EditMessageText):
            chat_id = int(method.chat_id) if method.chat_id is not None else 1
            raw = self._fake_message(chat_id, method.text)
            return Message.model_validate(raw)
        if isinstance(method, EditMessageReplyMarkup):
            chat_id = int(method.chat_id) if method.chat_id is not None else 1
            raw = self._fake_message(chat_id, "")
            return Message.model_validate(raw)
        if isinstance(method, AnswerCallbackQuery):
            return True
        return True

    async def stream_content(
        self,
        url: str,
        headers: dict[str, Any] | None = None,
        timeout: int = 30,
        chunk_size: int = 65536,
        raise_for_status: bool = True,
    ) -> AsyncGenerator[bytes, None]:
        if False:  # pragma: no cover
            yield b""
        _ = ResponseParameters


class BotHarness:
    def __init__(
        self,
        bot: Bot,
        dp: Dispatcher,
        api: RecordingBotSession,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        self.bot = bot
        self.dp = dp
        self.api = api
        self.session_factory = session_factory
        self._update_seq = 1
        self._msg_seq = 1

    def _next_update_id(self) -> int:
        self._update_seq += 1
        return self._update_seq

    def _next_msg_id(self) -> int:
        self._msg_seq += 1
        return self._msg_seq

    def make_text_update(self, user_id: int, text: str) -> Update:
        user = User(id=user_id, is_bot=False, first_name="Tester")
        chat = Chat(id=user_id, type="private")
        msg = Message(
            message_id=self._next_msg_id(),
            date=datetime.now(timezone.utc),
            chat=chat,
            from_user=user,
            text=text,
        )
        return Update(update_id=self._next_update_id(), message=msg)

    def make_photo_update(self, user_id: int) -> Update:
        user = User(id=user_id, is_bot=False, first_name="Tester")
        chat = Chat(id=user_id, type="private")
        msg = Message(
            message_id=self._next_msg_id(),
            date=datetime.now(timezone.utc),
            chat=chat,
            from_user=user,
            photo=[
                PhotoSize(
                    file_id="f1",
                    file_unique_id="u1",
                    width=100,
                    height=100,
                )
            ],
        )
        return Update(update_id=self._next_update_id(), message=msg)

    def make_callback_update(
        self, user_id: int, data: str, message_id: int = 50
    ) -> Update:
        user = User(id=user_id, is_bot=False, first_name="Tester")
        chat = Chat(id=user_id, type="private")
        origin_msg = Message(
            message_id=message_id,
            date=datetime.now(timezone.utc),
            chat=chat,
            from_user=User(id=TEST_BOT_ID, is_bot=True, first_name="DebterBot"),
            text="inline prompt",
        )
        cb = CallbackQuery(
            id=f"cb-{self._next_update_id()}",
            from_user=user,
            chat_instance=f"ci-{user_id}",
            message=origin_msg,
            data=data,
        )
        return Update(update_id=self._next_update_id(), callback_query=cb)

    async def send_text(self, user_id: int, text: str) -> None:
        await self.dp.feed_update(self.bot, self.make_text_update(user_id, text))

    async def send_photo(self, user_id: int) -> None:
        await self.dp.feed_update(self.bot, self.make_photo_update(user_id))

    async def tap(self, user_id: int, data: str, message_id: int = 50) -> None:
        await self.dp.feed_update(
            self.bot, self.make_callback_update(user_id, data, message_id=message_id)
        )

    def sent_messages(self) -> list[SendMessage]:
        return [c for c in self.api.calls if isinstance(c, SendMessage)]

    def sent_photos(self) -> list[SendPhoto]:
        return [c for c in self.api.calls if isinstance(c, SendPhoto)]

    def sent_documents(self) -> list[SendDocument]:
        return [c for c in self.api.calls if isinstance(c, SendDocument)]

    def edited_messages(self) -> list[EditMessageText]:
        return [c for c in self.api.calls if isinstance(c, EditMessageText)]

    def callback_answers(self) -> list[AnswerCallbackQuery]:
        return [c for c in self.api.calls if isinstance(c, AnswerCallbackQuery)]


@pytest.fixture
async def harness(tmp_path: Path) -> AsyncGenerator[BotHarness, None]:
    db_file = tmp_path / "test_debter.db"
    settings = Settings(
        bot_token=TEST_TOKEN,
        database_url=f"sqlite+aiosqlite:///{db_file}",
        privacy_version="2026-11-v1",
    )
    engine: AsyncEngine = build_engine(settings.database_url)
    bot: Bot | None = None
    try:
        await init_schema(engine)
        session_factory = build_session_factory(engine)

        api = RecordingBotSession()
        bot = Bot(token=TEST_TOKEN, session=api)
        dp = create_dispatcher(session_factory=session_factory, settings=settings)

        yield BotHarness(bot=bot, dp=dp, api=api, session_factory=session_factory)
    finally:
        if bot is not None:
            await bot.session.close()
        await engine.dispose()
