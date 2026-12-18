"""Global test isolation guard.

The pre-existing fixture in tests/test_internship.py reassigns
``SQLALCHEMY_DATABASE_URI`` *after* ``main`` has already bound its engine, so
its ``db.drop_all()`` runs against whatever database ``main.py`` picked at
import time. In a normal dev checkout that is the real dev SQLite file
(backend/instance/afritec_lms_db.db) — running the suite therefore wiped the
dev database (incident: 2026-12-18; recovered from the last git commit that
tracked the DB file).

This conftest is imported by pytest *before* any test module, so we point
``DATABASE_URL`` at a throwaway SQLite file here, before ``main`` can be
imported. A file (not ``:memory:``) is required because main.py configures
``pool_size``/``max_overflow``, which SQLAlchemy rejects for the StaticPool
used with in-memory SQLite.

Set ``PYTEST_ALLOW_LIVE_DB=1`` to opt out deliberately (e.g. to run the suite
against a disposable copy of the dev DB).
"""
import atexit
import os
import shutil
import tempfile

if os.environ.get("PYTEST_ALLOW_LIVE_DB") != "1":
    # Overwrite unconditionally: an empty DATABASE_URL (as used in the usual
    # ``DATABASE_URL= ... pytest`` command) is falsy and would make main.py
    # fall back to the real dev file.
    _dir = tempfile.mkdtemp(prefix="afritech_pytest_")
    atexit.register(shutil.rmtree, _dir, ignore_errors=True)
    os.environ["DATABASE_URL"] = "sqlite:///" + os.path.join(_dir, "test.db")
