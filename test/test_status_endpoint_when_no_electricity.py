from datetime import datetime

from unittest.mock import patch, MagicMock
from main import app, db
import unittest
import json
from pathlib import Path

from models.signal import Signal
from yasno.api import YasnoAPI


def yasno_with_mocked_api(autoload=False):
    # /status builds YasnoAPI(autoload=False), which reads calendars/group-2.ics
    # (since 18fae0e). These tests cover the messages against the mocked Yasno
    # API response in __mocks__/http_calendar.json instead, so they do not
    # depend on the real calendar file.
    return YasnoAPI(autoload=True)


@patch('main.YasnoAPI', new=yasno_with_mocked_api)
class TestStatusEndpointWhenNoElectricity(unittest.TestCase):
    __dark_zone_datetime = datetime(2024, 7, 29, 3, 0, 0)
    __grey_zone_datetime = datetime(2024, 7, 29, 6, 0, 0)
    __white_zone_datetime = datetime(2024, 7, 29, 9, 0, 0)

    __last_signal_time = datetime(2024, 7, 29, 2, 0, 0)

    @classmethod
    def setUpClass(cls):
        app.testing = True
        app.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite:///:memory:'
        cls.client = app.test_client()
        with app.app_context():
            db.create_all()
            cls.setup_mock_data()

    @classmethod
    def setup_mock_data(cls):
        signal = Signal(timestamp=cls.__last_signal_time)
        db.session.add(signal)
        db.session.commit()

    @classmethod
    def tearDownClass(cls):
        with app.app_context():
            db.drop_all()

    @patch('yasno.api.requests')
    @patch('main.datetime')
    @patch('yasno.power_state.datetime')
    @patch('yasno.api.datetime')
    def test_when_dark_zone(self, yasno_api_mock_datetime, yasno_power_mock_datetime, main_mock_datetime, mocked_request):
        # when
        with open(Path(__file__).parent / "__mocks__/http_calendar.json") as f:
            mocked_data = json.load(f)

        # when
        main_mock_datetime.now.return_value = self.__dark_zone_datetime
        yasno_power_mock_datetime.now.return_value = self.__dark_zone_datetime
        yasno_api_mock_datetime.now.return_value = self.__dark_zone_datetime

        # when
        mocked_request.get.return_value.status_code = 200
        mocked_request.get.return_value.json.return_value = mocked_data
        response = self.client.get('/status')

        # then
        self.assertEqual(response.status_code, 200)
        self.assertIn("has_electricity", response.json)
        self.assertEqual({
            "has_electricity": False,
            "state": "off",
            "message": "Світло може повернутись в 05:00 якщо не буде застосовано світло-сірі зони"
        } ,response.json)

    @patch('yasno.api.requests')
    @patch('main.datetime')
    @patch('yasno.power_state.datetime')
    @patch('yasno.api.datetime')
    def test_when_dark_zone_on_the_edge_of_the_day(self, yasno_api_mock_datetime, yasno_power_mock_datetime, main_mock_datetime, mocked_request):
        # when
        with open(Path(__file__).parent / "__mocks__/http_calendar.json") as f:
            mocked_data = json.load(f)

        # when
        main_mock_datetime.now.return_value = datetime(2024, 7, 30, 22, 29, 0)
        yasno_power_mock_datetime.now.return_value = datetime(2024, 7, 30, 22, 29, 0)
        yasno_api_mock_datetime.now.return_value = datetime(2024, 7, 30, 22, 29, 0)

        # when
        mocked_request.get.return_value.status_code = 200
        mocked_request.get.return_value.json.return_value = mocked_data
        response = self.client.get('/status')

        # then
        self.assertEqual(response.status_code, 200)
        self.assertIn("has_electricity", response.json)
        self.assertEqual({
            "has_electricity": False,
            "state": "off",
            "message": "Світло може повернутись в 02:00 якщо не буде застосовано світло-сірі зони"
        } ,response.json)

    @patch('yasno.api.requests')
    @patch('main.datetime')
    @patch('yasno.power_state.datetime')
    @patch('yasno.api.datetime')
    def test_when_grey_zone_on_the_edge_of_the_day(self, yasno_api_mock_datetime, yasno_power_mock_datetime, main_mock_datetime, mocked_request):
        # when
        with open(Path(__file__).parent / "__mocks__/http_calendar.json") as f:
            mocked_data = json.load(f)

        # when
        main_mock_datetime.now.return_value = datetime(2024, 8, 1, 23, 56, 0)
        yasno_power_mock_datetime.now.return_value = datetime(2024, 8, 1, 23, 56, 0)
        yasno_api_mock_datetime.now.return_value = datetime(2024, 8, 1, 23, 56, 0)

        # when
        mocked_request.get.return_value.status_code = 200
        mocked_request.get.return_value.json.return_value = mocked_data
        response = self.client.get('/status')

        # then
        self.assertEqual(response.status_code, 200)
        self.assertIn("has_electricity", response.json)
        self.assertEqual({
            "has_electricity": False,
            "state": "off",
            "message": "Світло має повернутись до 02:00. Зараз діє світло-сіра зона, світло можуть ввімкнути в будь-який момент"
        } ,response.json)

    @patch('yasno.api.requests')
    @patch('main.datetime')
    @patch('yasno.power_state.datetime')
    @patch('yasno.api.datetime')
    def test_when_dark_zone_and_error_in_api(self, yasno_api_mock_datetime, yasno_power_mock_datetime, main_mock_datetime, mocked_request):
        # when
        main_mock_datetime.now.return_value = self.__dark_zone_datetime
        yasno_power_mock_datetime.now.return_value = self.__dark_zone_datetime
        yasno_api_mock_datetime.now.return_value = self.__dark_zone_datetime

        # when
        mocked_request.get.return_value.status_code = 500

        response = self.client.get('/status')

        # then
        self.assertEqual(response.status_code, 200)
        self.assertIn("has_electricity", response.json)
        self.assertEqual({
            "has_electricity": False,
            "state": "off"
        } ,response.json)

    @patch('yasno.api.requests')
    @patch('main.datetime')
    @patch('yasno.power_state.datetime')
    @patch('yasno.api.datetime')
    def test_when_grey_zone(self, yasno_api_mock_datetime, yasno_power_mock_datetime, main_mock_datetime, mocked_request):
        # when
        with open(Path(__file__).parent / "__mocks__/http_calendar.json") as f:
            mocked_data = json.load(f)

        # when
        main_mock_datetime.now.return_value = self.__grey_zone_datetime
        yasno_power_mock_datetime.now.return_value = self.__grey_zone_datetime
        yasno_api_mock_datetime.now.return_value = self.__grey_zone_datetime

        # when
        mocked_request.get.return_value.status_code = 200
        mocked_request.get.return_value.json.return_value = mocked_data
        response = self.client.get('/status')

        # then
        self.assertEqual(response.status_code, 200)
        self.assertIn("has_electricity", response.json)
        self.assertEqual({
            "has_electricity": False,
            "state": "off",
            "message": "Світло має повернутись до 08:00. Зараз діє світло-сіра зона, світло можуть ввімкнути в будь-який момент"
        } ,response.json)

    @patch('yasno.api.requests')
    @patch('main.datetime')
    @patch('yasno.power_state.datetime')
    @patch('yasno.api.datetime')
    def test_when_white_zone(self, yasno_api_mock_datetime, yasno_power_mock_datetime, main_mock_datetime, mocked_request):
        # when
        with open(Path(__file__).parent / "__mocks__/http_calendar.json") as f:
            mocked_data = json.load(f)

        # when
        main_mock_datetime.now.return_value = self.__white_zone_datetime
        yasno_power_mock_datetime.now.return_value = self.__white_zone_datetime
        yasno_api_mock_datetime.now.return_value = self.__white_zone_datetime

        # when
        mocked_request.get.return_value.status_code = 200
        mocked_request.get.return_value.json.return_value = mocked_data
        response = self.client.get('/status')

        # then
        self.assertEqual(response.status_code, 200)
        self.assertIn("has_electricity", response.json)
        self.assertEqual({
            "has_electricity": False,
            "state": "off",
            "message": "Планового відключення не мало б бути"
        } ,response.json)

if __name__ == '__main__':
    unittest.main()
