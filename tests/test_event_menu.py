import asyncio
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock, patch

scratch = tempfile.TemporaryDirectory()
os.environ["DATA_DIR"] = scratch.name
from app import main as bot
from app.db import Store


def update(user=1, text="", callback=None, chat="private"):
    message = Obj(text=text, reply_text=AsyncMock(), reply_markup=None)
    query = None if callback is None else Obj(data=callback, message=message, from_user=Obj(id=user),
                                               answer=AsyncMock(), edit_message_text=AsyncMock(),
                                               edit_message_reply_markup=AsyncMock())
    return Obj(message=message, callback_query=query, effective_chat=Obj(type=chat), effective_user=Obj(id=user))


class EventMenuTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        store = Store(tmp.name)
        s = patch.multiple(bot, STORE=store, ADMIN_IDS={1}, DATA_DIR=Path(tmp.name))
        s.start()
        self.addCleanup(s.stop)
        self.ctx = Obj(user_data={}, args=[])
        self.a = store.add_event("Подія А", "2026-12-20", "folder-a")
        self.b = store.add_event("Подія Б", "2026-12-21", "folder-b")

    async def test_start_roles_and_event_list(self):
        user, admin = update(2), update()
        await bot.start(user, self.ctx)
        await bot.start(admin, self.ctx)
        for u, expected in [(user, [bot.CHANGE_EVENT]), (admin, [bot.CHANGE_EVENT, bot.ADD_EVENT, bot.CLOSE_EVENT])]:
            keyboard = u.message.reply_text.await_args_list[0].kwargs["reply_markup"]
            self.assertTrue(keyboard.is_persistent)
            self.assertEqual([button.text for row in keyboard.keyboard for button in row], expected)
        self.assertIn("event:", user.message.reply_text.await_args.kwargs["reply_markup"].inline_keyboard[0][0].callback_data)

    async def test_switch_keeps_existing_job_and_other_users_selection(self):
        self.assertTrue(bot.STORE.select(1, self.a))
        self.assertTrue(bot.STORE.select(2, self.a))
        self.assertTrue(bot.STORE.enqueue(2, 100, 2, self.a, "tg-file", "p.jpg", "image/jpeg"))
        switch = update(2, text=bot.CHANGE_EVENT)
        await bot.menu_text(switch, self.ctx)
        self.assertIn("Подія А", switch.message.reply_text.await_args_list[0].args[0])
        select = update(2, callback=f"event:{self.b}")
        await bot.choose(select, self.ctx)
        self.assertIn("Подія Б", select.callback_query.edit_message_text.await_args.args[0])
        self.assertEqual(bot.STORE.selected_event(2)["id"], self.b)
        self.assertEqual(bot.STORE.selected_event(1)["id"], self.a)
        self.assertEqual(bot.STORE.next_job()["folder_id"], "folder-a")

    async def test_add_validates_and_only_admin_can_use_it(self):
        with patch.object(bot.drive, "create_event_folder", return_value="folder-c") as create:
            await bot.menu_text(update(2, bot.ADD_EVENT), self.ctx)
            self.assertNotIn(bot.WAITING_FOR_EVENT, self.ctx.user_data)
            await bot.menu_text(update(1, bot.ADD_EVENT), self.ctx)
            await bot.menu_text(update(1, "2026-02-30 Подія В"), self.ctx)
            create.assert_not_called()
            await bot.menu_text(update(1, "2026-12-22 Подія В"), self.ctx)
            create.assert_called_once_with(bot.SETTINGS, "2026-12-22", "Подія В")
            self.assertNotIn(bot.WAITING_FOR_EVENT, self.ctx.user_data)
            self.assertTrue(any(e["name"] == "Подія В" for e in bot.STORE.active_events()))

    async def test_close_is_confirmed_restricted_and_preserves_queued_media(self):
        bot.STORE.select(2, self.a)
        bot.STORE.enqueue(2, 101, 2, self.a, "tg-file", "v.mp4", "video/mp4")
        denied = update(2, callback=f"closeyes:{self.a}")
        await bot.close_choice(denied, self.ctx)
        self.assertTrue(denied.callback_query.answer.await_args.kwargs["show_alert"])
        prompt = update(callback=f"closepick:{self.a}")
        await bot.close_choice(prompt, self.ctx)
        self.assertIn("Підтвердити", prompt.callback_query.edit_message_text.await_args.kwargs["reply_markup"].inline_keyboard[0][0].text)
        self.assertTrue(bot.STORE.get_event(self.a)["active"])
        await bot.close_choice(update(callback="closecancel:0"), self.ctx)
        self.assertTrue(bot.STORE.get_event(self.a)["active"])
        await bot.close_choice(update(callback=f"closeyes:{self.a}"), self.ctx)
        self.assertFalse(bot.STORE.get_event(self.a)["active"])
        self.assertIsNone(bot.STORE.selected_event(2))
        self.assertEqual(bot.STORE.get_event(self.a)["folder_id"], "folder-a")
        self.assertEqual(bot.STORE.next_job()["folder_id"], "folder-a")
        stale = update(2, callback=f"event:{self.a}")
        await bot.choose(stale, self.ctx)
        self.assertTrue(stale.callback_query.answer.await_args.kwargs["show_alert"])

    async def test_failed_receipt_does_not_requeue_successful_upload(self):
        bot.STORE.enqueue(2, 102, 2, self.a, "tg-file", "p.jpg", "image/jpeg")
        next_job = bot.STORE.next_job
        telegram = Obj(get_file=AsyncMock(return_value=Obj(download_to_drive=AsyncMock())),
                       send_message=AsyncMock(side_effect=RuntimeError("Network unavailable")))
        with patch.object(bot.STORE, "next_job", side_effect=[next_job(), asyncio.CancelledError]), \
             patch.object(bot.drive, "upload", return_value="drive-id") as upload, \
             self.assertLogs(bot.log, "ERROR"):
            with self.assertRaises(asyncio.CancelledError):
                await bot.worker(Obj(bot=telegram))
        upload.assert_called_once()
        telegram.send_message.assert_awaited_once()
        self.assertIn("Подія: Подія А (2026-12-20)", telegram.send_message.await_args.args[1])
        with bot.STORE.connect() as c:
            self.assertEqual(tuple(c.execute("SELECT status,drive_file_id FROM jobs").fetchone()), ("done", "drive-id"))


if __name__ == "__main__":
    unittest.main()
