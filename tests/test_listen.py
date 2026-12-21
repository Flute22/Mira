import sys

import pytest

from mira import listen

# a stand-in helper: answers with the size and the "final" flag, no speech model needed
FAKE = """
import json, sys
while head := sys.stdin.buffer.readline():
    final, size = map(int, head.split())
    sys.stdin.buffer.read(size)
    print(json.dumps({"text": f"{size} {final}"}), flush=True)
"""


def test_sound_goes_to_one_helper_that_stays_loaded():
    ear = listen.Listener([sys.executable, "-c", FAKE])
    assert ear.hear(b"\0\0" * 100, False) == "200 0"
    first = ear.proc
    assert ear.hear(b"\0\0" * 50, True) == "100 1" and ear.proc is first
    ear.close()
    assert ear.proc is None
    assert ear.hear(b"", False) == "0 0"          # starts again after being closed
    ear.close()


def test_too_much_or_broken_sound_is_refused():
    ear = listen.Listener([sys.executable, "-c", FAKE])
    for bad in (b"\0", b"\0\0" * listen.MAX_BYTES):
        with pytest.raises(ValueError):
            ear.hear(bad, False)
    assert ear.proc is None
