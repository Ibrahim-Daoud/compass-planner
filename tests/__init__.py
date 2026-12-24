"""Backend tests. Nothing here may talk to a real Ollama (or any other server) on this machine."""

import urllib.error

from app import moodle, ollama

#: The made-up Moodle site every test uses. The app has no built-in address; the tests configure this one.
TEST_BASE = "https://moodle.example.edu"
moodle.set_base_url(TEST_BASE)


def _no_ollama(request, timeout):
    """Stands in for ``ollama._open`` in every test: the server looks switched off, so the parser answers.
    A test that wants a model patches ``ollama._open`` (or ``ollama.status``/``ollama.chat``) itself."""
    raise urllib.error.URLError(ConnectionRefusedError("Ollama is blocked in the tests"))


ollama._open = _no_ollama


# Most expectations in the suite were written for UTC+3. Pin that zone so the tests
# pass on any machine; tests of other zones use ``localtime.pinned(...)`` inside the test.
from app import localtime  # noqa: E402

localtime.set_zone(localtime.FixedZone(3, "Test Standard Time"))

# Prayer times need a location and the shipped default is "none". The expected times in the suite are those of
# one built-in city (Umm al-Qura method), so the tests start there; tests of the real default blank it.
from app import db, engine  # noqa: E402

for _defaults in (engine.DEFAULT_SETTINGS, db.SETTING_DEFAULTS):
    _defaults.update({"prayer_city": "Riyadh", "prayer_lat": 24.7136, "prayer_lon": 46.6753,
                      "prayer_method": "umm_al_qura", "prayer_asr": "standard"})


# Safety net: no test may ever touch the real Windows Credential Manager (it may hold a live Moodle key).
# For the whole suite wincred.read/write/delete/available go to an in-memory dict. Tests that want a store of
# their own (tests/moodle_support.FakeCredStore) patch on top of this and keep working. The few tests that exercise
# the real ctypes code replace these four functions themselves (see tests/test_wincred.py).
from app import wincred  # noqa: E402
from tests.moodle_support import FakeCredStore  # noqa: E402

REAL_WINCRED = {n: getattr(wincred, n) for n in ('read', 'write', 'delete', 'available')}
GLOBAL_CRED_STORE = FakeCredStore()
for _patch in GLOBAL_CRED_STORE.patches():
    _patch.start()
