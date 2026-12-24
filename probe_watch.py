"""gptme-server --watch-pid on Windows, as the desktop app starts it (no console)."""
import os, shutil, subprocess, sys, tempfile, time, urllib.request, urllib.error
from pathlib import Path

SRV = shutil.which("gptme-server")
NOWIN = subprocess.CREATE_NO_WINDOW
BASE = Path(tempfile.mkdtemp(prefix="watch "))
ENV = {k: v for k, v in os.environ.items() if not k.startswith(("OPENAI", "ANTHROPIC"))}
ENV["HOME"] = ENV["USERPROFILE"] = str(BASE)
print("gptme-server =", SRV, flush=True)


def answers(port):
    try:
        urllib.request.urlopen(f"http://127.0.0.1:{port}/api/v2", timeout=3)
        return True
    except urllib.error.HTTPError:
        return True
    except OSError:
        return False


def start(port, pid):
    log = open(BASE / f"server-{port}.log", "wb")
    s = subprocess.Popen([SRV, "serve", "--port", str(port), "--watch-pid", str(pid)],
                         env=ENV, cwd=BASE, stdout=log, stderr=log, creationflags=NOWIN)
    for _ in range(90):
        if s.poll() is not None or answers(port):
            break
        time.sleep(0.5)
    return s


def wait_exit(s, secs):
    t0 = time.time()
    while time.time() - t0 < secs:
        if s.poll() is not None:
            return round(time.time() - t0, 2)
        time.sleep(0.1)
    return None


def logtail(port, n=900):
    return (BASE / f"server-{port}.log").read_bytes().decode("utf-8", "backslashreplace")[-n:]


def parent(code="import time; time.sleep(600)"):
    return subprocess.Popen([sys.executable, "-c", code], creationflags=NOWIN)


def case(name, port, pid, act, expect_exit, secs=20):
    print(f"\n===== {name} =====", flush=True)
    s = start(port, pid)
    print("up:", s.poll() is None and answers(port))
    act()
    took = wait_exit(s, secs)
    still = answers(port)
    ok = (took is not None) == expect_exit
    print(f"exited after: {took} s, exit code: {s.poll()}, still answers: {still}  =>  {'OK' if ok else 'WRONG'}")
    print("--- log tail ---\n" + logtail(port))
    if s.poll() is None:
        s.kill()


for rnd in (1, 2):
    p = parent()
    case(f"[{rnd}] parent killed", 5711 + rnd * 10, p.pid, p.kill, True)
    p = parent("import time; time.sleep(4)")
    case(f"[{rnd}] parent exits normally after 4 s", 5712 + rnd * 10, p.pid, lambda: None, True)
    p = parent()
    case(f"[{rnd}] parent stays alive 15 s (must not exit)", 5713 + rnd * 10, p.pid, lambda: None, False, secs=15)
    p.kill()

# break it: a PID that never existed, our own runner's process tree, a protected process
case("PID that does not exist", 5741, 4_000_000, lambda: None, True)
case("watch the probe's own python (alive)", 5742, os.getpid(), lambda: None, False, secs=12)
try:
    out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq lsass.exe", "/FO", "CSV", "/NH"],
                         capture_output=True, text=True).stdout
    lsass = int(out.split(",")[1].strip('"'))
    case("protected process lsass (alive, OpenProcess may be denied)", 5743, lsass, lambda: None, False, secs=12)
except Exception as e:
    print("lsass case skipped:", e)
print("\nWATCH PROBE DONE", flush=True)
