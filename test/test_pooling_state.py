import os
import sys
import unittest
from unittest.mock import patch, MagicMock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
from bot.pooling import parse_power_state, pooling_status


class TestParsePowerState(unittest.TestCase):

    def test_uses_state_field(self):
        self.assertEqual(parse_power_state({"has_electricity": False, "state": "unknown"}), "unknown")
        self.assertEqual(parse_power_state({"has_electricity": True, "state": "on"}), "on")
        self.assertEqual(parse_power_state({"has_electricity": False, "state": "off"}), "off")

    def test_falls_back_to_has_electricity_for_old_servers(self):
        self.assertEqual(parse_power_state({"has_electricity": True}), "on")
        self.assertEqual(parse_power_state({"has_electricity": False}), "off")

    def test_ignores_unexpected_state_value(self):
        self.assertEqual(parse_power_state({"has_electricity": True, "state": "weird"}), "on")


@patch('bot.pooling.save_electricity_state')
@patch('bot.pooling.load_electricity_state')
@patch('bot.pooling.requests_session_with_retries')
@patch('bot.pooling.time.sleep')
class TestPoolingStatusUnknownState(unittest.TestCase):

    def run_once(self, mock_sleep, mock_session_factory, responses):
        session = MagicMock()
        session.get.return_value.json.side_effect = responses
        mock_session_factory.return_value = session
        # Stop the endless loop after the given responses are consumed.
        mock_sleep.side_effect = [None] * (len(responses) - 1) + [KeyboardInterrupt()]

        callback = MagicMock()
        with self.assertRaises(KeyboardInterrupt):
            pooling_status("http://test.endpoint", callback, interval=1)
        return callback

    def test_unknown_does_not_notify_or_save(self, mock_sleep, mock_session_factory, mock_load, mock_save):
        mock_load.return_value = True

        callback = self.run_once(mock_sleep, mock_session_factory, [
            {"has_electricity": False, "state": "unknown"},
        ])

        callback.assert_not_called()
        mock_save.assert_not_called()

    def test_outage_during_unknown_is_reported_after_reconnect(self, mock_sleep, mock_session_factory, mock_load, mock_save):
        mock_load.return_value = True

        callback = self.run_once(mock_sleep, mock_session_factory, [
            {"has_electricity": False, "state": "unknown"},
            {"has_electricity": False, "state": "off"},
        ])

        callback.assert_called_once_with(False)
        mock_save.assert_called_once_with(False)

    def test_unknown_then_same_state_does_not_notify(self, mock_sleep, mock_session_factory, mock_load, mock_save):
        mock_load.return_value = True

        callback = self.run_once(mock_sleep, mock_session_factory, [
            {"has_electricity": False, "state": "unknown"},
            {"has_electricity": True, "state": "on"},
        ])

        callback.assert_not_called()
        mock_save.assert_called_once_with(True)

    def test_status_request_has_a_timeout(self, mock_sleep, mock_session_factory, mock_load, mock_save):
        # Without a timeout a stalled connection blocks the loop forever.
        mock_load.return_value = True

        self.run_once(mock_sleep, mock_session_factory, [{"has_electricity": True, "state": "on"}])

        timeout = mock_session_factory.return_value.get.call_args.kwargs.get("timeout")
        self.assertIsNotNone(timeout)


if __name__ == '__main__':
    unittest.main()
