from datetime import datetime, timedelta
from typing import Optional

from logger import get_logger
from yasno.api import KYIV, Schedule, YasnoClient


class Power:
    """Explains the power state with the planned outage schedule."""

    def __init__(self, client: Optional[YasnoClient]):
        self.client = client
        self.logger = get_logger()

    def predict(self, has_electricity: bool, now: Optional[datetime] = None) -> dict:
        """{"has_electricity": ..., "message": ...}; no message when the schedule is unknown."""
        now = now or datetime.now(tz=KYIV)
        prediction = {"has_electricity": has_electricity}
        try:
            schedule = self.client.schedule(now) if self.client is not None else None
            message = self.message(schedule, has_electricity, now) if schedule is not None else None
            if message is not None:
                prediction["message"] = message
        except Exception as e:
            self.logger.error(f"Prediction error: {e}")
        return prediction

    @staticmethod
    def message(schedule: Schedule, has_electricity: bool, now: datetime) -> Optional[str]:
        if schedule.is_emergency(now):
            return "Зараз діють аварійні відключення, графік не діє"
        if not schedule.is_known(now):
            return None

        current = schedule.current(now)
        if has_electricity:
            if current is not None:
                return f"Світло все ще можуть вимкнути до {_clock(current.end)}"
            upcoming = schedule.next(now)
            if upcoming is not None:
                return f"Наступне відключення {_when(upcoming.start, now)}"
            return "За графіком відключень не заплановано"

        if current is not None:
            return f"За графіком світло має повернутись {_when(current.end, now)}"
        return "Планового відключення не мало б бути"


def _clock(at: datetime) -> str:
    return at.astimezone(KYIV).strftime("%H:%M")


def _when(at: datetime, now: datetime) -> str:
    """"сьогодні о 18:00", "завтра о 01:00" or "23.12 о 08:00"."""
    day = at.astimezone(KYIV).date()
    today = now.astimezone(KYIV).date()
    if day == today:
        return f"сьогодні о {_clock(at)}"
    if day == today + timedelta(days=1):
        return f"завтра о {_clock(at)}"
    return f"{at.astimezone(KYIV).strftime('%d.%m')} о {_clock(at)}"
