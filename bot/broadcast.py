"""Power notifications that survive a restart of the bot.

A notification goes to every subscriber, one message a second, so sending it
takes a while. Before the first message is sent, the whole broadcast (its text
and the chats it goes to) is written to the bot's database, and every chat is
marked once its message is sent. A bot that stops part-way, whether restarted
or crashed, finishes the broadcast when it starts again: subscribers already
served are not messaged twice, and the rest are not skipped.

The only message that can repeat is the one being sent at the moment the
process dies, before its chat is marked.
"""

import logging
import time
from datetime import datetime, timedelta
from typing import Callable, Iterable, Optional

from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Integer, String
from sqlalchemy.orm import declarative_base

logger = logging.getLogger("power-telegram-bot")

BroadcastBase = declarative_base()

STATUS_PENDING = "pending"
STATUS_SENT = "sent"
STATUS_FAILED = "failed"


class Broadcast(BroadcastBase):
    __tablename__ = "broadcasts"

    id = Column(Integer, primary_key=True, autoincrement=True)
    message = Column(String, nullable=False)
    created_at = Column(DateTime, nullable=False)
    finished_at = Column(DateTime, nullable=True)


class BroadcastDelivery(BroadcastBase):
    __tablename__ = "broadcast_deliveries"

    id = Column(Integer, primary_key=True, autoincrement=True)
    broadcast_id = Column(Integer, ForeignKey("broadcasts.id"), nullable=False, index=True)
    chat_id = Column(Integer, nullable=False)
    status = Column(String, nullable=False, default=STATUS_PENDING)
    sent_at = Column(DateTime, nullable=True)
    error = Column(String, nullable=True)


def create_tables(engine):
    BroadcastBase.metadata.create_all(engine)


class Broadcaster:
    """Sends a message to many chats and keeps track of who got it.

    `send(chat_id, text)` sends one message and raises on failure. A failed
    chat (blocked the bot, deleted the chat) is marked failed and not retried,
    as before this queue existed.
    """

    def __init__(self, session_factory, send: Callable[[int, str], None],
                 pause: float = 1.0,
                 resume_max_age: timedelta = timedelta(minutes=30),
                 sleep: Callable[[float], None] = time.sleep,
                 now: Callable[[], datetime] = datetime.now):
        self.session_factory = session_factory
        self.send = send
        self.pause = pause
        self.resume_max_age = resume_max_age
        self.sleep = sleep
        self.now = now

    def broadcast(self, message: str, chat_ids: Iterable[int]) -> int:
        """Record the broadcast, then deliver it. Returns its id."""
        broadcast_id = self.start(message, chat_ids)
        self.deliver(broadcast_id)
        return broadcast_id

    def start(self, message: str, chat_ids: Iterable[int]) -> int:
        """Record a broadcast and its chats without sending anything yet."""
        with self.session_factory() as session:
            record = Broadcast(message=message, created_at=self.now())
            session.add(record)
            session.flush()
            for chat_id in dict.fromkeys(chat_ids):  # unique, order kept
                session.add(BroadcastDelivery(broadcast_id=record.id, chat_id=chat_id,
                                              status=STATUS_PENDING))
            session.commit()
            logger.info(f"Broadcast #{record.id} recorded")
            return record.id

    def deliver(self, broadcast_id: int) -> None:
        """Send the broadcast to every chat that has not got it yet."""
        with self.session_factory() as session:
            record = session.get(Broadcast, broadcast_id)
            if record is None or record.finished_at is not None:
                return
            message = record.message
            pending = [d.id for d in session.query(BroadcastDelivery)
                       .filter_by(broadcast_id=broadcast_id, status=STATUS_PENDING)
                       .order_by(BroadcastDelivery.id)]

        for delivery_id in pending:
            with self.session_factory() as session:
                delivery = session.get(BroadcastDelivery, delivery_id)
                try:
                    self.send(delivery.chat_id, message)
                    delivery.status = STATUS_SENT
                    delivery.sent_at = self.now()
                    logger.info(f"Notification is sent successfuly for chat #{delivery.chat_id}")
                except Exception as e:
                    delivery.status = STATUS_FAILED
                    delivery.error = str(e)[:500]
                    logger.error(f"Notification error for chat #{delivery.chat_id}: {e}")
                session.commit()
            self.sleep(self.pause)

        with self.session_factory() as session:
            record = session.get(Broadcast, broadcast_id)
            record.finished_at = self.now()
            session.commit()
        logger.info(f"Broadcast #{broadcast_id} finished")

    def resume_unfinished(self) -> None:
        """Finish broadcasts a previous process left part-way.

        A broadcast older than `resume_max_age` is closed without sending the
        rest: news that the power is back is misleading hours later.
        """
        with self.session_factory() as session:
            unfinished = [(b.id, b.created_at) for b in session.query(Broadcast)
                          .filter(Broadcast.finished_at.is_(None))
                          .order_by(Broadcast.id)]

        for broadcast_id, created_at in unfinished:
            if self.now() - created_at > self.resume_max_age:
                self._close_stale(broadcast_id)
            else:
                logger.info(f"Resuming broadcast #{broadcast_id}")
                self.deliver(broadcast_id)

    def _close_stale(self, broadcast_id: int) -> None:
        with self.session_factory() as session:
            record = session.get(Broadcast, broadcast_id)
            skipped = (session.query(BroadcastDelivery)
                       .filter_by(broadcast_id=broadcast_id, status=STATUS_PENDING).count())
            record.finished_at = self.now()
            session.commit()
        logger.warning(f"Broadcast #{broadcast_id} is too old to resume; "
                       f"{skipped} chat(s) did not get it")

    def stats(self, broadcast_id: int) -> Optional[dict]:
        """How many chats of a broadcast are pending, sent and failed."""
        with self.session_factory() as session:
            if session.get(Broadcast, broadcast_id) is None:
                return None
            counts = {STATUS_PENDING: 0, STATUS_SENT: 0, STATUS_FAILED: 0}
            for delivery in session.query(BroadcastDelivery).filter_by(broadcast_id=broadcast_id):
                counts[delivery.status] += 1
            return counts
