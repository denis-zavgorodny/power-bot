import atexit
import os
import shutil
import tempfile

# Must run before `init` is imported anywhere: Flask-SQLAlchemy creates the
# engine at import time, so tests that set SQLALCHEMY_DATABASE_URI afterwards
# would otherwise read and drop the real instance/signals.db.
_db_dir = tempfile.mkdtemp(prefix="electro-test-db-")
os.environ["DATABASE_URI"] = "sqlite:///" + os.path.join(_db_dir, "test.db")
atexit.register(shutil.rmtree, _db_dir, ignore_errors=True)

from init import app, db  # noqa: E402

with app.app_context():
    _url = str(db.engine.url)
    if _db_dir not in _url:
        raise RuntimeError(f"Tests must not use the real database, got {_url}")
