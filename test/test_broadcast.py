import os
import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timedelta

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
from bot.broadcast import Broadcaster, create_tables  # noqa: E402


class Killed(BaseException):
    """Stands in for the process being stopped in the middle of a send."""


class Clock:
    def __init__(self):
        self.value = datetime(2026, 12, 21, 12, 59, 0)

    def __call__(self):
        return self.value


class BroadcastTestCase(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="electro-test-bot-db-")
        self.engine = create_engine("sqlite:///" + os.path.join(self.dir, "bot.db"))
        create_tables(self.engine)
        self.sessions = sessionmaker(bind=self.engine)
        self.clock = Clock()
        self.sent = []
        self.pauses = []

    def tearDown(self):
        self.engine.dispose()
        shutil.rmtree(self.dir, ignore_errors=True)

    def broadcaster(self, send=None):
        return Broadcaster(self.sessions, send=send or self.record_send, pause=1.0,
                           sleep=self.pauses.append, now=self.clock)

    def record_send(self, chat_id, text):
        self.sent.append((chat_id, text))


class TestBroadcast(BroadcastTestCase):
    def test_sends_to_every_chat_once_with_a_pause(self):
        broadcast_id = self.broadcaster().broadcast("Light is back", [1, 2, 3])

        self.assertEqual(self.sent, [(1, "Light is back"), (2, "Light is back"), (3, "Light is back")])
        self.assertEqual(self.pauses, [1.0, 1.0, 1.0])
        self.assertEqual(self.broadcaster().stats(broadcast_id), {"pending": 0, "sent": 3, "failed": 0})

    def test_a_chat_listed_twice_gets_one_message(self):
        self.broadcaster().broadcast("Light is back", [1, 2, 1])

        self.assertEqual([chat for chat, _ in self.sent], [1, 2])

    def test_a_failed_chat_does_not_stop_the_others_and_is_not_retried(self):
        def send(chat_id, text):
            if chat_id == 2:
                raise RuntimeError("Forbidden: bot was blocked by the user")
            self.record_send(chat_id, text)

        broadcast_id = self.broadcaster(send).broadcast("Light is back", [1, 2, 3])
        self.broadcaster().resume_unfinished()

        self.assertEqual([chat for chat, _ in self.sent], [1, 3])
        self.assertEqual(self.broadcaster().stats(broadcast_id), {"pending": 0, "sent": 2, "failed": 1})


class TestRestartDuringBroadcast(BroadcastTestCase):
    def test_next_process_sends_only_to_the_rest(self):
        def killed_at_chat_3(chat_id, text):
            if chat_id == 3:
                raise Killed()
            self.record_send(chat_id, text)

        with self.assertRaises(Killed):
            self.broadcaster(killed_at_chat_3).broadcast("Light is back", [1, 2, 3, 4])
        self.assertEqual([chat for chat, _ in self.sent], [1, 2])

        self.clock.value += timedelta(seconds=5)
        self.broadcaster().resume_unfinished()

        # Chats 1 and 2 got it from the first process; 3 and 4 from the second.
        self.assertEqual([chat for chat, _ in self.sent], [1, 2, 3, 4])

    def test_nothing_to_resume_sends_nothing(self):
        self.broadcaster().broadcast("Light is back", [1])
        self.sent.clear()

        self.broadcaster().resume_unfinished()

        self.assertEqual(self.sent, [])

    def test_a_stale_broadcast_is_closed_without_sending(self):
        def killed_at_chat_2(chat_id, text):
            if chat_id == 2:
                raise Killed()
            self.record_send(chat_id, text)

        with self.assertRaises(Killed):
            self.broadcaster(killed_at_chat_2).broadcast("Light is back", [1, 2])

        self.clock.value += timedelta(hours=3)
        self.broadcaster().resume_unfinished()
        self.broadcaster().resume_unfinished()

        self.assertEqual([chat for chat, _ in self.sent], [1])

    def test_broadcasts_are_resumed_in_order(self):
        broadcaster = self.broadcaster()
        broadcaster.start("Light is gone", [1])
        broadcaster.start("Light is back", [1])

        broadcaster.resume_unfinished()

        self.assertEqual(self.sent, [(1, "Light is gone"), (1, "Light is back")])


if __name__ == "__main__":
    unittest.main()
