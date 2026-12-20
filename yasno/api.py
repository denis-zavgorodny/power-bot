"""Planned power outages from the Yasno API (app.yasno.ua).

The API publishes the schedule for today and tomorrow, per outage group:

    GET https://app.yasno.ua/api/blackout-service/public/shutdowns/regions/{region}/dsos/{dso}/planned-outages

    {"16.1": {"today":    {"date": "2026-12-20T00:00:00+02:00", "status": "ScheduleApplies",
                           "slots": [{"start": 0, "end": 210, "type": "Definite"}, ...]},
              "tomorrow": {...},
              "updatedOn": "2026-12-20T18:30:01+00:00"},
     ...}

Slot start and end are minutes from midnight, Kyiv wall-clock time. Kyiv is
region 25, DSO 902 (DTEK Kyiv Electric Networks); the group is per address
and can be looked up at yasno.ua.
"""

import threading
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Optional
from zoneinfo import ZoneInfo

import requests
from dotenv import dotenv_values

from logger import get_logger

KYIV = ZoneInfo("Europe/Kyiv")

PLANNED_OUTAGES_URL = (
    "https://app.yasno.ua/api/blackout-service/public/shutdowns"
    "/regions/{region_id}/dsos/{dso_id}/planned-outages"
)
DEFAULT_REGION_ID = "25"  # Kyiv
DEFAULT_DSO_ID = "902"  # DTEK Kyiv Electric Networks

STATUS_SCHEDULE_APPLIES = "ScheduleApplies"
STATUS_NO_OUTAGES = "NoOutages"
STATUS_EMERGENCY = "EmergencyShutdowns"
SLOT_OUTAGE = "Definite"


@dataclass(frozen=True)
class Outage:
    start: datetime
    end: datetime


@dataclass(frozen=True)
class Schedule:
    """The planned outages of one group, as far as they are published."""

    # Sorted; outages that touch, such as 20:30-24:00 and 00:00-01:00 the next
    # day, are merged into one.
    outages: list = field(default_factory=list)
    # The schedule is known up to this moment (the end of the last day with a
    # published schedule); None when no day is known.
    known_until: Optional[datetime] = None
    # Days with emergency shutdowns: the schedule does not apply on them.
    emergency_days: frozenset = frozenset()

    def is_known(self, at: datetime) -> bool:
        return self.known_until is not None and at < self.known_until

    def is_emergency(self, at: datetime) -> bool:
        return at.astimezone(KYIV).date() in self.emergency_days

    def current(self, at: datetime) -> Optional[Outage]:
        """The outage planned at this moment, if any."""
        for outage in self.outages:
            if outage.start <= at < outage.end:
                return outage
        return None

    def next(self, at: datetime) -> Optional[Outage]:
        """The first outage planned after this moment, if any is published."""
        for outage in self.outages:
            if outage.start > at:
                return outage
        return None


def _at_minute(day: date, minute: int) -> datetime:
    # Wall-clock time: on a DST change day, minute 600 is still 10:00.
    return (datetime.combine(day, time()) + timedelta(minutes=minute)).replace(tzinfo=KYIV)


def _merge(outages: list) -> list:
    merged = []
    for outage in sorted(outages, key=lambda o: o.start):
        if merged and outage.start <= merged[-1].end:
            last = merged[-1]
            merged[-1] = Outage(last.start, max(last.end, outage.end))
        else:
            merged.append(outage)
    return merged


def parse_group(group: dict) -> Schedule:
    """Build the schedule from one group's entry of the API response."""
    outages = []
    known_until = None
    emergency_days = set()

    for key in ("today", "tomorrow"):
        day_data = group.get(key)
        if not day_data:
            break
        day = datetime.fromisoformat(day_data["date"]).date()
        status = day_data.get("status")

        if status == STATUS_EMERGENCY:
            emergency_days.add(day)
        elif status == STATUS_SCHEDULE_APPLIES:
            for slot in day_data.get("slots", []):
                if slot.get("type") == SLOT_OUTAGE:
                    outages.append(Outage(_at_minute(day, slot["start"]), _at_minute(day, slot["end"])))
        elif status != STATUS_NO_OUTAGES:
            # WaitingForSchedule or a status this code does not know: nothing
            # is known from this day on.
            break

        known_until = _at_minute(day, 24 * 60)

    return Schedule(outages=_merge(outages), known_until=known_until, emergency_days=frozenset(emergency_days))


class YasnoClient:
    """Fetches one group's schedule, caching it between requests.

    The schedule is refetched at most every `ttl`. When the API fails, the
    last schedule received is used (it holds dates, so it does not go wrong,
    it only stops covering the future), and the API is not asked again for
    `retry_after`.
    """

    def __init__(self, group: str, region_id: str = DEFAULT_REGION_ID, dso_id: str = DEFAULT_DSO_ID,
                 ttl: timedelta = timedelta(minutes=15), retry_after: timedelta = timedelta(minutes=1),
                 timeout: float = 10, session=requests):
        self.group = group
        self.url = PLANNED_OUTAGES_URL.format(region_id=region_id, dso_id=dso_id)
        self.ttl = ttl
        self.retry_after = retry_after
        self.timeout = timeout
        self.session = session
        self.logger = get_logger()
        self._lock = threading.Lock()
        self._schedule = None
        self._fetched_at = None
        self._failed_at = None

    @classmethod
    def from_config(cls, path: str = ".env") -> Optional["YasnoClient"]:
        """The client configured in .env, or None when YASNO_GROUP is not set."""
        config = dotenv_values(path)
        group = config.get("YASNO_GROUP")
        if not group:
            get_logger().warning("YASNO_GROUP is not set: no outage schedule")
            return None
        return cls(group=group,
                   region_id=config.get("YASNO_REGION_ID") or DEFAULT_REGION_ID,
                   dso_id=config.get("YASNO_DSO_ID") or DEFAULT_DSO_ID)

    def schedule(self, now: datetime) -> Optional[Schedule]:
        """The group's schedule, or None when it has never been received."""
        with self._lock:
            if self._fetched_at is not None and now - self._fetched_at < self.ttl:
                return self._schedule
            if self._failed_at is not None and now - self._failed_at < self.retry_after:
                return self._schedule

            try:
                response = self.session.get(self.url, timeout=self.timeout)
                response.raise_for_status()
                group = response.json().get(self.group)
                if group is None:
                    raise ValueError(f"group {self.group} is not in the response")
                self._schedule = parse_group(group)
                self._fetched_at = now
                self._failed_at = None
            except Exception as e:
                self.logger.error(f"Fetching the Yasno schedule failed: {e}")
                self._failed_at = now

            return self._schedule
