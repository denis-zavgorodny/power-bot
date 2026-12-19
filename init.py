import os

from flask import Flask
from flask_sqlalchemy import SQLAlchemy
from flask_cors import CORS

app = Flask(__name__)
CORS(app)
# The engine is created when SQLAlchemy(app) runs below, so the URI has to be
# known at import time. Tests point it at a temporary file via DATABASE_URI
# (see test/conftest.py); changing app.config later has no effect.
app.config['SQLALCHEMY_DATABASE_URI'] = os.environ.get('DATABASE_URI', 'sqlite:///signals.db')
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False

app.config['SQLALCHEMY_ENGINE_OPTIONS'] = {
    'pool_size': 10,
    'max_overflow': 20,
    'pool_timeout': 30  # Optional: set pool timeout
}

db = SQLAlchemy(app)
