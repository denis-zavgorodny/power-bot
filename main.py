from datetime import datetime, timedelta
import os

from functools import wraps
from typing import Sequence
from timezone import timezone

import pytz
from dotenv import dotenv_values
from flask import request, jsonify, send_file
from sqlalchemy import Row

from chart.main import plot
from init import db, app
from logger import get_logger
from models.sensor_state import SensorState
from models.signal import Signal
from yasno.api import YasnoAPI, OFF
from yasno.power_state import Power

config = dotenv_values(".env")

STATE_ON = "on"
STATE_OFF = "off"
STATE_UNKNOWN = "unknown"

# A heartbeat from the device without a UPS (the Raspberry Pi) within this
# window means the power is on.
PING_WINDOW = timedelta(minutes=10)
# A reading from the UPS-powered sensor older than this is considered stale.
SENSOR_TIMEOUT = timedelta(seconds=int(config.get("SENSOR_TIMEOUT_SECONDS") or 120))

# Initialize the database
@app.before_request
def create_tables():
    db.create_all()

def api_key_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        api_key = request.headers.get("API-KEY")
        configured_key = config.get("API_KEY")

        if api_key != configured_key:
            return jsonify({"error": "Authentication is required"}), 403

        return f(*args, **kwargs)
    return decorated_function

def get_parameter_key_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        data = request.args
        api_key = data.get("key")
        configured_key = config.get("HTTP_KEY")

        if api_key != configured_key:
            return jsonify({"error": "Authentication is required"}), 403

        return f(*args, **kwargs)
    return decorated_function

@app.route("/ping", methods=["POST"])
@api_key_required
def ping():
    logger = get_logger()
    try:
        data = request.get_json()

        timestamp_str = data.get('timestamp')
        if timestamp_str:
            try:
                timestamp = datetime.fromtimestamp(int(timestamp_str))
                new_timestamp = Signal(timestamp=timestamp)
                db.session.add(new_timestamp)
                db.session.commit()
                return jsonify({"message": "Timestamp received"}), 200
            except ValueError:
                return jsonify({"error": "Invalid timestamp format"}), 400
        else:
            return jsonify({"error": "No timestamp provided"}), 400
    except Exception as e:
        logger.error(f"HTTP /ping endpoint error: {e}")

@app.route("/sensor", methods=["POST"])
@api_key_required
def sensor():
    """Accept an explicit mains state from a UPS-powered sensor.

    Body: {"mains": true|false, "source": "esp32"}  (source is optional)
    """
    logger = get_logger()

    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "JSON body is required"}), 400

    mains = data.get("mains")
    if not isinstance(mains, bool):
        return jsonify({"error": "'mains' must be true or false"}), 400

    source = data.get("source", "esp32")
    if not isinstance(source, str) or not source or len(source) > 64:
        return jsonify({"error": "'source' must be a non-empty string up to 64 characters"}), 400

    try:
        db.session.add(SensorState(mains=mains, source=source, at=datetime.now()))
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        logger.error(f"HTTP /sensor endpoint error: {e}")
        return jsonify({"error": "Internal server error"}), 500

    return jsonify({"message": "State received"}), 200

@app.route("/stat")
@get_parameter_key_required
def stat():
    logger = get_logger()
    try:
        select_from = request.args.get('from')
        select_to = request.args.get('to')

        difference_in_hours = get_time_difference_in_hours()
        difference_in_hours_db = get_db_time_difference_in_hours()

        select_from_date = datetime.fromisoformat(select_from) + timedelta(hours=difference_in_hours_db)
        select_to_date = datetime.fromisoformat(select_to) + timedelta(hours=difference_in_hours_db)

        table = db.Table('signal')
        res: Sequence[Row[Signal]] = db.engine.connect().execute(table.select().filter(
            Signal.timestamp.between(
                select_from_date,
                select_to_date
            )
        )).fetchall()

        print(select_from_date, select_to_date)



        signals = [{"timestamp": row[1] - timedelta(hours=difference_in_hours_db), "at": row[2] - timedelta(hours=difference_in_hours_db)} for row in res]

        if len(signals) < 1:
            return "<div>NO DATA. PLease use: <pre>/stat?from=2024-07-10&to=2024-07-30</pre></div>", 404

        if datetime.now() < datetime.fromisoformat(select_to):
            future_date = datetime.now() - timedelta(hours=difference_in_hours)
        else:
            future_date = datetime.fromisoformat(select_to) - timedelta(hours=difference_in_hours)

        img = plot(signals, datetime.fromisoformat(select_from), future_date)
        return """
            <div>
                <img src='data:image/png;base64,{0}'>
            </div>
        """.format(img), 200
    except Exception as e:
        logger.error(f"HTTP /stat endpoint error: {e}")

        return "Error", 502

@app.route("/status")
def status():
    logger = get_logger()
    try:
        # we do not need timezone here, we want to get data from the database
        # based on the local time
        state = resolve_power_state(datetime.now())

        yasno = YasnoAPI(autoload=False)
        power_status = Power(yasno)

        if state == STATE_UNKNOWN:
            # No connection with the house: the schedule-based message would
            # read as if we knew the power is off, so it is left out.
            # has_electricity stays False, as before, for older clients.
            return jsonify({"has_electricity": False, "state": state}), 200

        prediction = power_status.predict(state == STATE_ON)
        prediction["state"] = state
        return jsonify(prediction), 200

    except Exception as e:
        logger.error(f"HTTP /status endpoint error: {e}")
        raise e


@app.route("/health", methods=["GET"])
def health():
    logger = get_logger()
    try:
        key = request.args.get("key")
        
        if key == "keenetic":
            # Write current timestamp to local file
            timestamp = datetime.now().isoformat()
            health_file = os.path.join("instance", "health_keenetic.txt")
            
            # Ensure instance directory exists
            os.makedirs(os.path.dirname(health_file), exist_ok=True)
            
            # Write timestamp to file
            with open(health_file, "w") as f:
                f.write(timestamp)
            
            logger.info(f"Health check from keenetic: {timestamp}")
            return jsonify({"status": "ok", "timestamp": timestamp}), 200
        else:
            return jsonify({"error": "Invalid or missing key"}), 403
            
    except Exception as e:
        logger.error(f"HTTP /health endpoint error: {e}")
        return jsonify({"error": "Internal server error"}), 500


@app.route("/calendar")
def calendar():
    yasno = YasnoAPI(autoload=False)
    currentState = yasno.get_current_event(at = datetime.now())

    if currentState is None:
        next = yasno.next_off()

        return {
            "event_state": next.get("SUMMARY"),
            "event_start": next.decoded("DTSTART").strftime("%Y-%m-%d %H:%M:%S"),
            "event_end": next.decoded("DTEND").strftime("%Y-%m-%d %H:%M:%S"),
        }, 200

    # if currentState.get("SUMMARY") == "off":
    #     next = yasno.next_off()


    event_state = currentState.get("SUMMARY")
    event_start = currentState.decoded("DTSTART")
    event_end = currentState.decoded("DTEND")

    return {
        "event_state": event_state,
        "event_start": event_start.strftime("%Y-%m-%d %H:%M:%S"),
        "event_end": event_end.strftime("%Y-%m-%d %H:%M:%S"),
    }, 200

def resolve_power_state(now: datetime) -> str:
    """Combine the UPS-powered sensor and the Pi heartbeat into one state.

    1. A fresh reading from the sensor is authoritative: it reports the mains
       voltage itself and keeps working when the power is off.
    2. Otherwise a recent Pi heartbeat means the power is on.
    3. Otherwise, if a sensor has ever reported, silence from both means the
       house is unreachable (no internet), not that the power is off.
       Without any sensor reading the old behaviour stays: no heartbeat, no power.
    """
    last_reading = db.session.execute(
        db.select(SensorState).order_by(SensorState.at.desc()).limit(1)
    ).scalar_one_or_none()

    if last_reading is not None and last_reading.at > now - SENSOR_TIMEOUT:
        return STATE_ON if last_reading.mains else STATE_OFF

    recent_ping = db.session.execute(
        db.select(Signal.id).where(Signal.timestamp > now - PING_WINDOW).limit(1)
    ).first()

    if recent_ping is not None:
        return STATE_ON

    if last_reading is None:
        return STATE_OFF

    return STATE_UNKNOWN


def get_time_difference_in_hours():
    ###
    ### For some reason it does not calculate the diff between Kyiv
    ### and UTM timezones. @todo: It needs to be figured out
    ###

    # local_timezone = tzlocal.get_localzone()
    # home_timezone = pytz.timezone('Europe/Kyiv')
    # time1 = datetime.now(local_timezone)
    # time2 = datetime.now(home_timezone)
    # time_difference = time2 - time1
    # difference_in_hours = time_difference.total_seconds() / 3600

    # return round(difference_in_hours)


    return int(config.get("TIME_ZONE_DIFF"))


def get_db_time_difference_in_hours():
    return int(config.get("DB_TIME_ZONE_DIFF"))

if __name__ == '__main__':
    app.run(debug=True, port=config.get("PORT"))
