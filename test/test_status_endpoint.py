"""/status and /calendar with the Yasno schedule.

The power state logic itself is covered in test_sensor_endpoint.py and the
messages in test_power_state.py; these tests check that the pieces are joined.
"""

import json
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

from main import app, db
from models.sensor_state import SensorState
from models.signal import Signal
from yasno.api import KYIV, parse_group

with open(Path(__file__).parent / "__mocks__" / "yasno_planned_outages.json") as f:
    API_RESPONSE = json.load(f)

NOW = datetime(2026, 12, 20, 22, 0, tzinfo=KYIV)


class FrozenDatetime(datetime):
    """datetime.now() at NOW: naive server time for the database, aware for the schedule."""

    @classmethod
    def now(cls, tz=None):
        return NOW.astimezone(tz) if tz is not None else NOW.replace(tzinfo=None)


def client_for(group="16.1"):
    client = MagicMock()
    client.group = group
    client.schedule.return_value = parse_group(API_RESPONSE[group])
    return client


@patch("main.datetime", FrozenDatetime)
class TestStatusEndpoint(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        app.testing = True
        cls.client = app.test_client()
        with app.app_context():
            db.create_all()

    @classmethod
    def tearDownClass(cls):
        with app.app_context():
            db.drop_all()

    def setUp(self):
        with app.app_context():
            db.session.query(SensorState).delete()
            db.session.query(Signal).delete()
            db.session.commit()

    def add_sensor_reading(self, mains):
        with app.app_context():
            db.session.add(SensorState(mains=mains, source="esp32",
                                       at=NOW.replace(tzinfo=None) - timedelta(seconds=10)))
            db.session.commit()

    def test_power_off_during_a_planned_outage(self):
        self.add_sensor_reading(mains=False)

        with patch("main.yasno_client", client_for()):
            response = self.client.get("/status")

        self.assertEqual(response.json, {
            "has_electricity": False,
            "state": "off",
            "message": "За графіком світло має повернутись завтра о 01:00",
        })

    def test_power_on_during_a_planned_outage(self):
        self.add_sensor_reading(mains=True)

        with patch("main.yasno_client", client_for()):
            response = self.client.get("/status")

        self.assertEqual(response.json, {
            "has_electricity": True,
            "state": "on",
            "message": "Світло все ще можуть вимкнути до 01:00",
        })

    def test_no_message_without_a_configured_group(self):
        self.add_sensor_reading(mains=True)

        with patch("main.yasno_client", None):
            response = self.client.get("/status")

        self.assertEqual(response.json, {"has_electricity": True, "state": "on"})

    def test_calendar(self):
        with patch("main.yasno_client", client_for()):
            response = self.client.get("/calendar")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json["group"], "16.1")
        self.assertEqual(response.json["known_until"], "2026-12-22T00:00:00+02:00")
        self.assertEqual(response.json["outages"][2], {
            "start": "2026-12-20T20:30:00+02:00", "end": "2026-12-21T01:00:00+02:00"
        })

    def test_calendar_without_a_configured_group(self):
        with patch("main.yasno_client", None):
            response = self.client.get("/calendar")

        self.assertEqual(response.status_code, 503)


if __name__ == "__main__":
    unittest.main()
