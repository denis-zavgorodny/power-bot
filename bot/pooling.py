import time
import json
import os

import requests

from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from logger import get_logger

logger = get_logger()

# (connect, read) seconds for the /status request. Without a timeout a stalled
# connection blocks the polling loop forever and notifications stop.
STATUS_REQUEST_TIMEOUT = (5, 15)

STATE_FILE = os.path.join(os.path.dirname(__file__), "..", "electricity_state.json")

# Values of the "state" field returned by the server's /status endpoint.
STATE_ON = "on"
STATE_OFF = "off"
STATE_UNKNOWN = "unknown"


def parse_power_state(res):
    """Read the power state from a /status response.

    Servers that predate the "state" field only send has_electricity.
    """
    state = res.get("state")
    if state in (STATE_ON, STATE_OFF, STATE_UNKNOWN):
        return state
    return STATE_ON if res.get("has_electricity") is True else STATE_OFF


def load_electricity_state():
    """Load the electricity state from the persistent file."""
    try:
        if os.path.exists(STATE_FILE):
            with open(STATE_FILE, 'r') as f:
                data = json.load(f)
                state = data.get("isElectricityAvailable")
                logger.info(f"Loaded electricity state from file: {state}")
                return state
    except Exception as e:
        logger.error(f"Failed to load electricity state from file: {e}")
    return None


def save_electricity_state(isElectricityAvailable):
    """Save the electricity state to the persistent file."""
    try:
        os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
        with open(STATE_FILE, 'w') as f:
            json.dump({"isElectricityAvailable": isElectricityAvailable}, f)
        logger.debug(f"Saved electricity state to file: {isElectricityAvailable}")
    except Exception as e:
        logger.error(f"Failed to save electricity state to file: {e}")


def pooling_status(endpoint, callback, interval=30, stop_event=None):
    """Poll the power state and call `callback(is_on)` on every change.

    With `stop_event` (a threading.Event) the loop ends once it is set, after
    the callback in progress has returned, so a broadcast is never cut short
    by a planned stop.
    """
    isElectricityAvailable = load_electricity_state()

    while stop_event is None or not stop_event.is_set():
        try:
            session = requests_session_with_retries(retries=3, backoff_factor=0.5)
            response = session.get(endpoint, timeout=STATUS_REQUEST_TIMEOUT)
            response.raise_for_status()
            res = response.json()
            state = parse_power_state(res)

            if state == STATE_UNKNOWN:
                # No connection with the house. Keep the last known state and
                # notify nobody: once the connection is back, a real change
                # (if any) is compared against that state and reported then.
                logger.info("Power state is unknown: no connection with the house")

            else:
                is_on = state == STATE_ON
                changed = isElectricityAvailable is (not is_on)

                # Save before notifying: sending to every subscriber takes a
                # while (1 s per chat). If the bot is restarted during it, the
                # next process must not see the change again and start a second
                # broadcast; it finishes the recorded one instead (broadcast.py).
                isElectricityAvailable = is_on
                save_electricity_state(isElectricityAvailable)

                if changed:
                    callback(is_on)

        except requests.exceptions.RequestException as e:
            logger.error(f"Pooling status request failed: {e}")

        if stop_event is None:
            time.sleep(interval)
        else:
            stop_event.wait(interval)


def requests_session_with_retries(retries=3, backoff_factor=0.3, status_forcelist=(500, 502, 504)):
    session = requests.Session()

    retry = Retry(
        total=retries,
        read=retries,
        connect=retries,
        backoff_factor=backoff_factor,
        status_forcelist=status_forcelist,
    )

    adapter = HTTPAdapter(max_retries=retry)

    session.mount("http://", adapter)
    session.mount("https://", adapter)

    return session
