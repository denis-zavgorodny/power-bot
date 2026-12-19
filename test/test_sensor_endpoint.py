import unittest
from datetime import datetime, timedelta
from unittest.mock import patch

from main import app, db, PING_WINDOW, SENSOR_TIMEOUT
from models.sensor_state import SensorState
from models.signal import Signal

API_KEY = "test-api-key"


class _FakePower:
    """Stands in for yasno.power_state.Power so /status needs no calendar."""

    def __init__(self, calendar):
        pass

    def predict(self, has_electricity):
        return {"has_electricity": has_electricity, "message": "schedule message"}


class SensorTestCase(unittest.TestCase):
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

        config_patcher = patch.dict("main.config", {"API_KEY": API_KEY})
        config_patcher.start()
        self.addCleanup(config_patcher.stop)

    def post_sensor(self, body, api_key=API_KEY):
        headers = {"API-KEY": api_key} if api_key is not None else {}
        return self.client.post("/sensor", json=body, headers=headers)


class TestSensorEndpoint(SensorTestCase):

    def test_stores_state_with_server_time(self):
        before = datetime.now()

        response = self.post_sensor({"mains": False, "source": "esp32-kitchen"})

        self.assertEqual(response.status_code, 200)
        with app.app_context():
            rows = db.session.query(SensorState).all()
            self.assertEqual(len(rows), 1)
            self.assertIs(rows[0].mains, False)
            self.assertEqual(rows[0].source, "esp32-kitchen")
            self.assertGreaterEqual(rows[0].at, before)

    def test_source_defaults_to_esp32(self):
        response = self.post_sensor({"mains": True})

        self.assertEqual(response.status_code, 200)
        with app.app_context():
            self.assertEqual(db.session.query(SensorState).one().source, "esp32")

    def test_rejects_missing_api_key(self):
        response = self.post_sensor({"mains": True}, api_key=None)

        self.assertEqual(response.status_code, 403)

    def test_rejects_wrong_api_key(self):
        response = self.post_sensor({"mains": True}, api_key="wrong")

        self.assertEqual(response.status_code, 403)

    def test_rejects_non_boolean_mains(self):
        for value in ["true", 1, 0, None]:
            with self.subTest(mains=value):
                response = self.post_sensor({"mains": value})
                self.assertEqual(response.status_code, 400)

    def test_rejects_missing_mains(self):
        response = self.post_sensor({"source": "esp32"})

        self.assertEqual(response.status_code, 400)

    def test_rejects_non_json_body(self):
        response = self.client.post(
            "/sensor", data="mains=1", headers={"API-KEY": API_KEY, "Content-Type": "text/plain"}
        )

        self.assertEqual(response.status_code, 400)

    def test_rejects_invalid_source(self):
        for value in ["", 42, "x" * 65]:
            with self.subTest(source=value):
                response = self.post_sensor({"mains": True, "source": value})
                self.assertEqual(response.status_code, 400)

    def test_ping_still_accepts_timestamp_only(self):
        response = self.client.post(
            "/ping", json={"timestamp": datetime.now().timestamp()}, headers={"API-KEY": API_KEY}
        )

        self.assertEqual(response.status_code, 200)
        with app.app_context():
            self.assertEqual(db.session.query(Signal).count(), 1)
            self.assertEqual(db.session.query(SensorState).count(), 0)


@patch("main.Power", _FakePower)
@patch("main.YasnoAPI")
class TestStatusWithSensor(SensorTestCase):
    now = datetime(2026, 12, 20, 12, 0, 0)

    def add_sensor_reading(self, mains, age):
        with app.app_context():
            db.session.add(SensorState(mains=mains, source="esp32", at=self.now - age))
            db.session.commit()

    def add_ping(self, age):
        with app.app_context():
            db.session.add(Signal(timestamp=self.now - age))
            db.session.commit()

    def get_status(self):
        with patch("main.datetime") as mocked_datetime:
            mocked_datetime.now.return_value = self.now
            response = self.client.get("/status")
        self.assertEqual(response.status_code, 200)
        return response.json

    def test_without_sensor_and_ping_power_is_off(self, _yasno):
        # Before a sensor is installed the old behaviour stays.
        self.assertEqual(self.get_status(), {
            "has_electricity": False, "state": "off", "message": "schedule message"
        })

    def test_without_sensor_recent_ping_means_on(self, _yasno):
        self.add_ping(age=timedelta(minutes=1))

        self.assertEqual(self.get_status()["state"], "on")

    def test_fresh_sensor_off_wins_over_recent_ping(self, _yasno):
        # The Pi heartbeat window is 10 minutes, so right after an outage it
        # still looks alive; the sensor reports the voltage itself.
        self.add_ping(age=timedelta(minutes=2))
        self.add_sensor_reading(mains=False, age=timedelta(seconds=10))

        self.assertEqual(self.get_status(), {
            "has_electricity": False, "state": "off", "message": "schedule message"
        })

    def test_fresh_sensor_on_without_ping(self, _yasno):
        self.add_sensor_reading(mains=True, age=timedelta(seconds=10))

        self.assertEqual(self.get_status()["state"], "on")

    def test_latest_sensor_reading_is_used(self, _yasno):
        self.add_sensor_reading(mains=True, age=timedelta(seconds=50))
        self.add_sensor_reading(mains=False, age=timedelta(seconds=20))

        self.assertEqual(self.get_status()["state"], "off")

    def test_stale_sensor_and_no_ping_is_unknown(self, _yasno):
        self.add_sensor_reading(mains=True, age=SENSOR_TIMEOUT + timedelta(seconds=1))
        self.add_ping(age=PING_WINDOW + timedelta(minutes=1))

        self.assertEqual(self.get_status(), {"has_electricity": False, "state": "unknown"})

    def test_stale_sensor_with_recent_ping_is_on(self, _yasno):
        self.add_sensor_reading(mains=False, age=SENSOR_TIMEOUT + timedelta(minutes=5))
        self.add_ping(age=timedelta(minutes=1))

        self.assertEqual(self.get_status()["state"], "on")


if __name__ == "__main__":
    unittest.main()
