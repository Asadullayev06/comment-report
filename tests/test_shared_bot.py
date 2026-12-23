"""Check shared-mode ownership and cleanup without network connections."""

import ast
import asyncio
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch


class SharedBotTests(unittest.IsolatedAsyncioTestCase):
    def load_runner(self, worker):
        # Load the actual entrypoint without importing collectors or starting clients.
        source = Path(__file__).resolve().parents[1] / "src/bot/main.py"
        tree = ast.parse(source.read_text(encoding="utf-8"))
        function = next(n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name == "start_bot")
        bot = SimpleNamespace(session=SimpleNamespace(close=AsyncMock()))
        scope = {
            "settings": SimpleNamespace(TELEGRAM_BOT_TOKEN="test", TELEGRAM_SHARED_BOT=True),
            "logger": Mock(), "Bot": Mock(return_value=bot),
            "Dispatcher": Mock(side_effect=AssertionError("Shared bot must not receive updates")),
            "background_alert_worker": worker, "AlertDispatcher": Mock(),
        }
        exec(compile(ast.Module(body=[function], type_ignores=[]), str(source), "exec"), scope)
        return scope, bot

    async def test_shared_mode_sends_without_creating_polling_dispatcher(self):
        worker = AsyncMock()
        scope, bot = self.load_runner(worker)
        with patch("src.monitoring.send_control_links", new=AsyncMock()):
            await scope["start_bot"]()
        worker.assert_awaited_once()
        self.assertIs(worker.call_args.args[0], bot)
        scope["Dispatcher"].assert_not_called()
        bot.session.close.assert_awaited_once()

    async def test_shared_mode_closes_bot_on_shutdown(self):
        scope, bot = self.load_runner(AsyncMock(side_effect=asyncio.CancelledError))
        with self.assertRaises(asyncio.CancelledError):
            with patch("src.monitoring.send_control_links", new=AsyncMock()):
                await scope["start_bot"]()
        bot.session.close.assert_awaited_once()
