import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
TEST_MUTEX = "Local\\QuickXiaoA_SingleInstance_Test"
os.environ["QXA_SINGLE_INSTANCE_NAME"] = TEST_MUTEX
import run  # noqa: E402
run._MUTEX_NAME = TEST_MUTEX

HOLDER = r'''
import os, sys, time
os.environ["QXA_SINGLE_INSTANCE_NAME"] = r"%s"
sys.path.insert(0, r"%s")
import run
print("HELD" if run.acquire_single_instance() else "FAILED", flush=True)
time.sleep(60)
''' % (TEST_MUTEX, str(ROOT))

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
