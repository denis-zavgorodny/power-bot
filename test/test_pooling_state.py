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


@patch('bot.pooling.save_electricity_state')
@patch('bot.pooling.load_electricity_state')
@patch('bot.pooling.requests_session_with_retries')
@patch('bot.pooling.time.sleep')
class TestPoolingStatusSavesBeforeNotifying(unittest.TestCase):
    """A restart during the (slow) broadcast must not repeat it.

    The new state has to be on disk before subscribers are notified; the next
    process then starts from it and does not send the same notification again.
    """

    def run_with_events(self, mock_sleep, mock_session_factory, mock_save, response):
        session = MagicMock()
        session.get.return_value.json.return_value = response
        mock_session_factory.return_value = session
        mock_sleep.side_effect = KeyboardInterrupt()

        events = []
        mock_save.side_effect = lambda state: events.append(("save", state))
        callback = MagicMock(side_effect=lambda state: events.append(("notify", state)))
        with self.assertRaises(KeyboardInterrupt):
            pooling_status("http://test.endpoint", callback, interval=1)
        return events

    def test_power_back_is_saved_before_the_broadcast(self, mock_sleep, mock_session_factory, mock_load, mock_save):
        mock_load.return_value = False

        events = self.run_with_events(mock_sleep, mock_session_factory, mock_save,
                                      {"has_electricity": True, "state": "on"})

        self.assertEqual(events, [("save", True), ("notify", True)])

    def test_outage_is_saved_before_the_broadcast(self, mock_sleep, mock_session_factory, mock_load, mock_save):
        mock_load.return_value = True

        events = self.run_with_events(mock_sleep, mock_session_factory, mock_save,
                                      {"has_electricity": False, "state": "off"})

        self.assertEqual(events, [("save", False), ("notify", False)])

    def test_restart_mid_broadcast_does_not_repeat_it(self, mock_sleep, mock_session_factory, mock_load, mock_save):
        # The first process is killed while notifying; the second one loads
        # whatever the first one saved.
        saved = {"state": False}
        mock_load.side_effect = lambda: saved["state"]
        mock_save.side_effect = lambda state: saved.update(state=state)

        session = MagicMock()
        session.get.return_value.json.return_value = {"has_electricity": True, "state": "on"}
        mock_session_factory.return_value = session

        killed = MagicMock(side_effect=SystemExit("SIGTERM during the broadcast"))
        with self.assertRaises(SystemExit):
            pooling_status("http://test.endpoint", killed, interval=1)

        mock_sleep.side_effect = KeyboardInterrupt()
        second = MagicMock()
        with self.assertRaises(KeyboardInterrupt):
            pooling_status("http://test.endpoint", second, interval=1)

        second.assert_not_called()


@patch('bot.pooling.save_electricity_state')
@patch('bot.pooling.load_electricity_state')
@patch('bot.pooling.requests_session_with_retries')
class TestPoolingStatusStopEvent(unittest.TestCase):

    def test_stop_during_a_broadcast_ends_the_loop_after_it(self, mock_session_factory, mock_load, mock_save):
        import threading

        mock_load.return_value = False
        session = MagicMock()
        session.get.return_value.json.return_value = {"has_electricity": True, "state": "on"}
        mock_session_factory.return_value = session

        stop = threading.Event()
        finished = []

        def broadcast(is_on):
            stop.set()  # SIGTERM arrives while subscribers are being notified
            finished.append(is_on)

        pooling_status("http://test.endpoint", broadcast, interval=30, stop_event=stop)

        self.assertEqual(finished, [True])
        self.assertEqual(session.get.call_count, 1)


if __name__ == '__main__':
    unittest.main()
