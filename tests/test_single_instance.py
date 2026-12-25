import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import run  # noqa: E402

HOLDER = r'''
import sys, time
sys.path.insert(0, r"%s")
import run
print("HELD" if run.acquire_single_instance() else "FAILED", flush=True)
time.sleep(60)
''' % str(ROOT)

proc = subprocess.Popen([sys.executable, "-c", HOLDER], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
try:
    line = proc.stdout.readline().strip()
    assert line == "HELD", f"holder failed: {line!r}"
    assert run.acquire_single_instance() is False, "second instance must be rejected while first is running"
    run.release_single_instance()
    proc.terminate()
    proc.wait(timeout=10)
finally:
    if proc.poll() is None:
        proc.kill()
        proc.wait(timeout=10)

time.sleep(0.2)
assert run.acquire_single_instance() is True, "lock must be acquirable after first exits"
run.release_single_instance()
assert run.acquire_single_instance() is True, "lock must be re-acquirable after release"
run.release_single_instance()
print("SINGLE INSTANCE TESTS PASSED")
