"""Tests for yasno.api.

__mocks__/yasno_planned_outages.json holds group 16.1 as the Yasno API
returned it on 2026-12-20; groups 2.1 (tomorrow not published yet) and 3.1
(emergency shutdowns today, no outages tomorrow) are made up.
"""

import json
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock

from yasno.api import KYIV, Outage, YasnoClient, parse_group

with open(Path(__file__).parent / "__mocks__" / "yasno_planned_outages.json") as f:
    API_RESPONSE = json.load(f)


def kyiv(*args):
    return datetime(*args, tzinfo=KYIV)


class TestParseGroup(unittest.TestCase):
    def test_outages_are_read_and_merged_across_midnight(self):
        schedule = parse_group(API_RESPONSE["16.1"])

        self.assertEqual(schedule.outages, [
            Outage(kyiv(2026, 12, 20, 0, 0), kyiv(2026, 12, 20, 3, 30)),
            Outage(kyiv(2026, 12, 20, 10, 0), kyiv(2026, 12, 20, 15, 0)),
            # 20:30-24:00 today and 00:00-01:00 tomorrow are one outage.
            Outage(kyiv(2026, 12, 20, 20, 30), kyiv(2026, 12, 21, 1, 0)),
            Outage(kyiv(2026, 12, 21, 8, 0), kyiv(2026, 12, 21, 13, 0)),
            Outage(kyiv(2026, 12, 21, 16, 30), kyiv(2026, 12, 21, 23, 0)),
        ])
        self.assertEqual(schedule.known_until, kyiv(2026, 12, 22, 0, 0))
        self.assertEqual(schedule.emergency_days, frozenset())

    def test_schedule_is_known_only_up_to_an_unpublished_day(self):
        schedule = parse_group(API_RESPONSE["2.1"])

        self.assertEqual(schedule.outages, [Outage(kyiv(2026, 12, 20, 0, 0), kyiv(2026, 12, 20, 4, 0))])
        self.assertEqual(schedule.known_until, kyiv(2026, 12, 21, 0, 0))
        self.assertTrue(schedule.is_known(kyiv(2026, 12, 20, 23, 59)))
        self.assertFalse(schedule.is_known(kyiv(2026, 12, 21, 0, 0)))

    def test_emergency_and_no_outage_days(self):
        schedule = parse_group(API_RESPONSE["3.1"])

        self.assertEqual(schedule.outages, [])
        self.assertTrue(schedule.is_emergency(kyiv(2026, 12, 20, 12, 0)))
        self.assertFalse(schedule.is_emergency(kyiv(2026, 12, 21, 12, 0)))
        self.assertEqual(schedule.known_until, kyiv(2026, 12, 22, 0, 0))

    def test_waiting_today_means_nothing_is_known(self):
        schedule = parse_group({
            "today": {"slots": [], "date": "2026-12-20T00:00:00+02:00", "status": "WaitingForSchedule"},
            "tomorrow": {"slots": [], "date": "2026-12-21T00:00:00+02:00", "status": "NoOutages"},
        })

        self.assertIsNone(schedule.known_until)
        self.assertFalse(schedule.is_known(kyiv(2026, 12, 20, 12, 0)))

    def test_slots_are_wall_clock_time_on_a_dst_day(self):
        # Clocks go forward at 03:00 on 2027-03-28: 10:00 is UTC+3 that day.
        schedule = parse_group({
            "today": {"slots": [{"start": 600, "end": 720, "type": "Definite"}],
                      "date": "2027-03-28T00:00:00+02:00", "status": "ScheduleApplies"},
        })

        outage = schedule.outages[0]
        self.assertEqual((outage.start.hour, outage.end.hour), (10, 12))
        self.assertEqual(outage.start.utcoffset(), timedelta(hours=3))

    def test_current_and_next(self):
        schedule = parse_group(API_RESPONSE["16.1"])
        now = kyiv(2026, 12, 20, 23, 0)

        self.assertEqual(schedule.current(now), Outage(kyiv(2026, 12, 20, 20, 30), kyiv(2026, 12, 21, 1, 0)))
        self.assertEqual(schedule.next(now), Outage(kyiv(2026, 12, 21, 8, 0), kyiv(2026, 12, 21, 13, 0)))
        self.assertIsNone(schedule.current(kyiv(2026, 12, 20, 16, 0)))
        self.assertIsNone(schedule.next(kyiv(2026, 12, 21, 20, 0)))


def response(json_data=None, error=None):
    mocked = MagicMock()
    if error is not None:
        mocked.raise_for_status.side_effect = error
    mocked.json.return_value = json_data
    return mocked


class TestYasnoClient(unittest.TestCase):
    def setUp(self):
        self.session = MagicMock()
        self.session.get.return_value = response(API_RESPONSE)
        self.client = YasnoClient(group="16.1", session=self.session)
        self.now = kyiv(2026, 12, 20, 12, 0)

    def test_requests_the_kyiv_planned_outages(self):
        self.client.schedule(self.now)

        url = self.session.get.call_args.args[0]
        self.assertEqual(
            url, "https://app.yasno.ua/api/blackout-service/public/shutdowns/regions/25/dsos/902/planned-outages")

    def test_schedule_is_cached_for_the_ttl(self):
        first = self.client.schedule(self.now)
        second = self.client.schedule(self.now + timedelta(minutes=14))

        self.assertIs(first, second)
        self.assertEqual(self.session.get.call_count, 1)

        self.client.schedule(self.now + timedelta(minutes=15))
        self.assertEqual(self.session.get.call_count, 2)

    def test_last_schedule_is_kept_when_the_api_fails(self):
        first = self.client.schedule(self.now)
        self.session.get.return_value = response(error=Exception("503"))

        later = self.now + timedelta(minutes=20)
        self.assertIs(self.client.schedule(later), first)
        # Not asked again until retry_after has passed.
        self.assertIs(self.client.schedule(later + timedelta(seconds=30)), first)
        self.assertEqual(self.session.get.call_count, 2)

        self.session.get.return_value = response(API_RESPONSE)
        self.client.schedule(later + timedelta(minutes=1))
        self.assertEqual(self.session.get.call_count, 3)

    def test_no_schedule_when_the_api_never_answered(self):
        self.session.get.side_effect = Exception("timeout")

        self.assertIsNone(self.client.schedule(self.now))

    def test_unknown_group_is_an_error(self):
        client = YasnoClient(group="99.9", session=self.session)

        self.assertIsNone(client.schedule(self.now))


if __name__ == "__main__":
    unittest.main()
