"""Tests for the schedule messages of yasno.power_state.Power.

The schedules come from __mocks__/yasno_planned_outages.json (see
test_yasno_api.py). Group 16.1 on 2026-12-20/21 has outages
00:00-03:30, 10:00-15:00, 20:30-01:00, 08:00-13:00 and 16:30-23:00.
"""

import json
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import MagicMock

from yasno.api import KYIV, parse_group
from yasno.power_state import Power

with open(Path(__file__).parent / "__mocks__" / "yasno_planned_outages.json") as f:
    API_RESPONSE = json.load(f)


def kyiv(*args):
    return datetime(*args, tzinfo=KYIV)


def power_for(group):
    client = MagicMock()
    client.schedule.return_value = parse_group(API_RESPONSE[group])
    return Power(client)


class TestPowerMessages(unittest.TestCase):
    def predict(self, has_electricity, now, group="16.1"):
        return power_for(group).predict(has_electricity, now=now)

    def test_power_on_before_an_outage_today(self):
        self.assertEqual(self.predict(True, kyiv(2026, 12, 20, 16, 0)), {
            "has_electricity": True, "message": "Наступне відключення сьогодні о 20:30"
        })

    def test_power_on_before_an_outage_tomorrow(self):
        client = MagicMock()
        client.schedule.return_value = parse_group({
            "today": {"slots": [{"start": 600, "end": 900, "type": "Definite"}],
                      "date": "2026-12-20T00:00:00+02:00", "status": "ScheduleApplies"},
            "tomorrow": {"slots": [{"start": 480, "end": 780, "type": "Definite"}],
                         "date": "2026-12-21T00:00:00+02:00", "status": "ScheduleApplies"},
        })

        self.assertEqual(Power(client).predict(True, now=kyiv(2026, 12, 20, 18, 0)), {
            "has_electricity": True, "message": "Наступне відключення завтра о 08:00"
        })

    def test_power_on_during_a_planned_outage(self):
        self.assertEqual(self.predict(True, kyiv(2026, 12, 20, 21, 0)), {
            "has_electricity": True, "message": "Світло все ще можуть вимкнути до 01:00"
        })

    def test_power_on_after_the_last_published_outage(self):
        self.assertEqual(self.predict(True, kyiv(2026, 12, 21, 23, 30)), {
            "has_electricity": True, "message": "За графіком відключень не заплановано"
        })

    def test_power_off_during_an_outage_ending_today(self):
        self.assertEqual(self.predict(False, kyiv(2026, 12, 20, 11, 0)), {
            "has_electricity": False, "message": "За графіком світло має повернутись сьогодні о 15:00"
        })

    def test_power_off_during_an_outage_ending_tomorrow(self):
        self.assertEqual(self.predict(False, kyiv(2026, 12, 20, 22, 0)), {
            "has_electricity": False, "message": "За графіком світло має повернутись завтра о 01:00"
        })

    def test_power_off_outside_the_schedule(self):
        self.assertEqual(self.predict(False, kyiv(2026, 12, 20, 17, 0)), {
            "has_electricity": False, "message": "Планового відключення не мало б бути"
        })

    def test_emergency_shutdowns(self):
        self.assertEqual(self.predict(False, kyiv(2026, 12, 20, 17, 0), group="3.1"), {
            "has_electricity": False, "message": "Зараз діють аварійні відключення, графік не діє"
        })

    def test_no_message_when_the_day_is_not_published(self):
        self.assertEqual(self.predict(False, kyiv(2026, 12, 21, 9, 0), group="2.1"), {"has_electricity": False})

    def test_no_message_without_a_schedule(self):
        client = MagicMock()
        client.schedule.return_value = None

        self.assertEqual(Power(client).predict(True, now=kyiv(2026, 12, 20, 12, 0)), {"has_electricity": True})
        self.assertEqual(Power(None).predict(True, now=kyiv(2026, 12, 20, 12, 0)), {"has_electricity": True})

    def test_no_message_when_the_schedule_fails(self):
        client = MagicMock()
        client.schedule.side_effect = Exception("boom")

        self.assertEqual(Power(client).predict(False, now=kyiv(2026, 12, 20, 12, 0)), {"has_electricity": False})


if __name__ == "__main__":
    unittest.main()
