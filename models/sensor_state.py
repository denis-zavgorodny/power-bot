from init import db


class SensorState(db.Model):
    """A mains-voltage reading reported by a sensor that runs on a UPS (ESP32).

    Unlike Signal (a heartbeat from a device without a UPS, where any row
    means "power is on"), every row here says explicitly whether the mains
    voltage is present. The time is set by the server, so the sensor does
    not need a synced clock.
    """
    __tablename__ = 'sensor_state'

    id = db.Column(db.Integer, primary_key=True)
    mains = db.Column(db.Boolean, nullable=False)
    source = db.Column(db.String(64), nullable=False, default="esp32")
    at = db.Column(db.DateTime, nullable=False, index=True)

    def to_dict(self):
        return {
            'id': self.id,
            'mains': self.mains,
            'source': self.source,
            'at': self.at.isoformat(),
        }
