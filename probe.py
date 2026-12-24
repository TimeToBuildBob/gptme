"""First-user walk of gptme on Windows. Fake OpenAI server + real gptme processes."""

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")

REQUESTS: list[dict] = []
UNI = "Grüße 👋 日本語 → ok"


def text_of(m):
    c = m.get("content")
    if isinstance(c, list):
        return " ".join(p.get("text", "") for p in c if isinstance(p, dict))
    return c or ""


class Fake(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def chunk(self, data):
        self.wfile.write(b"%x\r\n%s\r\n" % (len(data), data))
        self.wfile.flush()

    def log_message(self, *a):
        pass

    def do_GET(self):
        self.send_response(200)
        data = b'{"object":"list","data":[{"id":"fake","object":"model"}]}'
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        REQUESTS.append(body)
        users = [text_of(m) for m in body["messages"] if m["role"] == "user"]
        last = users[-1] if users else ""
        slow = "SLOW" in last
        reply = f"REPLY {UNI}"
        if slow:
            reply = " ".join(f"word{i}" for i in range(100))
        if not body.get("stream"):
            out = {
                "id": "x",
                "object": "chat.completion",
                "created": 0,
                "model": "fake",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": reply},
                    }
                ],
                "usage": {
                    "prompt_tokens": 1,
                    "completion_tokens": 1,
                    "total_tokens": 2,
                },
            }
            self.send_response(200)
            data = json.dumps(out).encode()
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        try:
            for piece in re.findall(r"\S+\s*", reply):
                chunk = {
                    "id": "x",
                    "object": "chat.completion.chunk",
                    "created": 0,
                    "model": "fake",
                    "choices": [
                        {"index": 0, "delta": {"content": piece}, "finish_reason": None}
                    ],
                }
                self.chunk(f"data: {json.dumps(chunk)}\n\n".encode())
                if slow:
                    time.sleep(0.2)
            final = {
                "id": "x",
                "object": "chat.completion.chunk",
                "created": 0,
                "model": "fake",
                "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
            }
            self.chunk(f"data: {json.dumps(final)}\n\n".encode())
            self.chunk(b"data: [DONE]\n\n")
            self.wfile.write(b"0\r\n\r\n")
        except OSError:
            pass


srv = ThreadingHTTPServer(("127.0.0.1", 8899), Fake)
threading.Thread(target=srv.serve_forever, daemon=True).start()

BASE = Path(os.environ["USERPROFILE"]) / "walk"
PROJ = BASE / "My Projects Ünï" / "Möbel app"
PROJ.mkdir(parents=True, exist_ok=True)

ENV = {
    k: v
    for k, v in os.environ.items()
    if not k.startswith(("GITHUB_", "RUNNER_", "PYTHON", "GPTME_", "ACTIONS_"))
    and k not in ("CI",)
}
FAKE = dict(ENV, OPENAI_BASE_URL="http://127.0.0.1:8899/v1", OPENAI_API_KEY="x")

GPTME = shutil.which("gptme")
print("gptme =", GPTME)


def run(
    label, args, env=FAKE, cwd=PROJ, stdin=None, timeout=60, tail=2500, shell=False
):
    print(f"\n===== {label} =====", flush=True)
    t = time.time()
    try:
        p = subprocess.run(
            args,
            env=env,
            cwd=cwd,
            input=stdin if stdin is not None else b"",
            capture_output=True,
            timeout=timeout,
            shell=shell,
        )
    except subprocess.TimeoutExpired as e:
        print(f"TIMEOUT {timeout}s")
        print((e.stdout or b"").decode("utf-8", "backslashreplace")[-tail:])
        print((e.stderr or b"").decode("utf-8", "backslashreplace")[-tail:])
        return None
    print(f"rc={p.returncode} {time.time() - t:.1f}s")
    for name, data in (("stdout", p.stdout), ("stderr", p.stderr)):
        if data:
            print(f"--- {name} ---")
            print(data.decode("utf-8", "backslashreplace")[-tail:])
    return p


def seen(label, needle_re=None):
    """What the model received in the last chat request."""
    if not REQUESTS:
        print(f"[{label}] model got no request")
        return
    msgs = max(REQUESTS, key=lambda r: len(r["messages"]))["messages"]
    print(f"[{label}] {len(REQUESTS)} request(s), longest has {len(msgs)} messages")
    for m in msgs:
        t = text_of(m)
        if needle_re:
            for hit in re.findall(rf".{{0,40}}(?:{needle_re}).{{0,40}}", t):
                print(f"   {m['role']}: {hit!r}")


M = ["-m", "local/fake"]
NI = [GPTME, "--non-interactive"]

run("A version", [GPTME, "--version"])
run("A help piped", [GPTME, "--help"], tail=600)
run("A util tools list", ["gptme-util", "tools", "list"], tail=3000)
run("A doctor, no provider", ["gptme-doctor"], env=ENV, tail=3500)

run("B no provider, non-interactive", NI + ["hi"], env=ENV)
run("B no provider, piped stdin", [GPTME], env=ENV, stdin=b"hi\n")

REQUESTS.clear()
run("C unicode reply to a pipe", NI + M + ["hello"])
REQUESTS.clear()
run(
    "C unicode reply to a file via cmd",
    "gptme --non-interactive -m local/fake hello > out.txt",
    shell=True,
)
out = PROJ / "out.txt"
if out.exists():
    print("out.txt bytes:", out.read_bytes()[-200:])

(PROJ / "note.txt").write_bytes("Überraschung 日本 line one\r\nline two\r\n".encode())
REQUESTS.clear()
run(
    "D piped utf-8 file (cmd type)",
    "type note.txt | gptme --non-interactive -m local/fake summarize",
    shell=True,
)
seen("D", "berrasch|line two|Ã|\ufffd")
REQUESTS.clear()
run(
    "D piped from PowerShell",
    [
        "powershell",
        "-NoProfile",
        "-Command",
        "Get-Content -Encoding utf8 note.txt | gptme --non-interactive -m local/fake summarize",
    ],
)
seen("D-ps", "berrasch|line two|Ã|\\?\\?|\ufffd")

REQUESTS.clear()
run("E file as argument", NI + M + ["summarize", "note.txt"])
seen("E", "berrasch|line two|Ã|\ufffd")

(PROJ / "AGENTS.md").write_text(
    "Projektregel: Grüße immer höflich 日本\n", encoding="utf-8"
)
(PROJ / "gptme.toml").write_text(
    '# Umlaute: äöü 日本\nprompt = "Antworte auf Deutsch, schön"\nfiles = ["AGENTS.md"]\n',
    encoding="utf-8",
)
REQUESTS.clear()
run("E project config with utf-8", NI + M + ["hi"])
seen("E-cfg", "Projektregel|Deutsch|Ã|\ufffd")
if REQUESTS:
    sys_text = "\n".join(
        text_of(m) for m in REQUESTS[0]["messages"] if m["role"] == "system"
    )
    print("system prompt chars", len(sys_text))
    for hit in sorted(
        set(
            re.findall(
                r".{0,60}(?:Windows|Linux|bash|PowerShell|powershell).{0,60}", sys_text
            )
        )
    )[:30]:
        print("  sys:", hit.strip())
    print("tools param:", "tools" in REQUESTS[0])
(PROJ / "gptme.toml").unlink()
(PROJ / "AGENTS.md").unlink()


def echo(label, blocks, cwd=PROJ, env=ENV, tail=3000):
    # mock/echo prefixes "Echo: ", so the first fence needs its own line
    prompt = "Running tools.\n\n" + "\n\n".join(
        f"```{lang}\n{code}\n```" for lang, code in blocks + [("complete", "")]
    )
    return run(
        label,
        NI + ["--no-stream", "--tool-format", "markdown", "-m", "mock/echo", prompt],
        env=env,
        cwd=cwd,
        tail=tail,
    )


(PROJ / "crlf.py").write_bytes(
    b"def a():\r\n    return 1\r\n\r\ndef b():\r\n    return 2\r\n"
)
echo(
    "F tools in a path with spaces and umlauts",
    [
        (
            "shell",
            "pwd\necho 'Grüße 日本 👋'\npython --version\npython -c \"print('py Grüße 日本')\"",
        ),
        ("save Grüße.txt", "Inhalt äöü 日本\nzweite Zeile"),
        ("read", "Grüße.txt"),
        (
            "patch crlf.py",
            "<<<<<<< ORIGINAL\n    return 1\n=======\n    return 10\n>>>>>>> UPDATED",
        ),
        ("append crlf.py", "# appended"),
        ("shell", "ls\ncat 'Grüße.txt'"),
        ("ipython", "print('ipy Grüße 日本 👋')\nopen('Grüße.txt').read()"),
    ],
    tail=6000,
)
print("crlf.py bytes:", (PROJ / "crlf.py").read_bytes())
g = PROJ / "Grüße.txt"
print("Grüße.txt bytes:", g.read_bytes() if g.exists() else "MISSING")

echo(
    "G windows commands a user would ask for",
    [
        ("shell", "dir"),
        ("shell", "cmd /c ver"),
        ("shell", "powershell -NoProfile -Command \"Write-Output 'ps Grüße'\""),
        ("shell", "ipconfig | head -5"),
        ("shell", "where python; which python; which git; which bash"),
    ],
    tail=5000,
)

no_git = dict(ENV)
pathkey = next(k for k in no_git if k.upper() == "PATH")
no_git[pathkey] = os.pathsep.join(
    p
    for p in no_git[pathkey].split(os.pathsep)
    if "git" not in p.lower() and "msys" not in p.lower()
)
echo("G no Git on PATH", [("shell", "echo hello")], env=no_git)

deep = PROJ
for i in range(12):
    deep = deep / f"a_rather_long_folder_name_{i:02d}"
try:
    os.makedirs("\\\\?\\" + str(deep), exist_ok=True)
    echo(
        "H save beyond 260 chars",
        [("save " + str(deep / "x.txt"), "deep"), ("shell", "echo still alive")],
        tail=1500,
    )
    print("deep file exists:", os.path.exists("\\\\?\\" + str(deep / "x.txt")))
except OSError as e:
    print("long path setup failed", e)

REQUESTS.clear()
run("J new named chat", NI + M + ["--name", "walk", "first question Grüße"])
REQUESTS.clear()
run("J resume", NI + M + ["-r", "second question"])
seen("J", "first question|second question|Ã")
run("J chats list", ["gptme-util", "chats", "list"], tail=1500)
run("J chats search", ["gptme-util", "chats", "search", "Grüße"], tail=1500)
run("J export", ["gptme-util", "chats", "export", "--help"], tail=600)

# server
print("\n===== M server =====", flush=True)
log = open(BASE / "server.log", "wb")
server_exe = shutil.which("gptme-server")
print("gptme-server =", server_exe)
if server_exe:
    s = subprocess.Popen(
        [server_exe, "serve", "--port", "5799"],
        env=FAKE,
        cwd=PROJ,
        stdout=log,
        stderr=log,
    )

    def http(method, path, data=None):
        req = urllib.request.Request(
            "http://127.0.0.1:5799" + path,
            method=method,
            data=json.dumps(data).encode() if data is not None else None,
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()
        except OSError as e:
            return None, str(e).encode()

    for _ in range(60):
        time.sleep(1)
        if http("GET", "/api/v2")[0]:
            break
    for path in ("/", "/api/v2", "/api/v2/conversations"):
        code, data = http("GET", path)
        print(path, code, data[:300])
    time.sleep(1)
    print("--- server log ---")
    print(
        (BASE / "server.log").read_bytes().decode("utf-8", "backslashreplace")[-2500:]
    )
    s.kill()

# interactive, through a real Windows pseudo console
ANSI = re.compile(
    r"\x1b\[[0-9;?<>]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(\x07|\x1b\\)|\x1b[=>()][0-9A-Za-z]?"
)


class Term:
    def __init__(self, args, env, cwd=PROJ):
        from winpty import PtyProcess

        self.p = PtyProcess.spawn(args, env=env, cwd=str(cwd), dimensions=(40, 110))
        self.buf = ""
        threading.Thread(target=self._read, daemon=True).start()
        self.mark = 0

    def _read(self):
        while True:
            try:
                self.buf += self.p.read(4096)
            except (EOFError, OSError):
                return

    def show(self, label, wait=8, tail=1800):
        time.sleep(wait)
        new = ANSI.sub("", self.buf[self.mark :])
        self.mark = len(self.buf)
        lines = [ln.rstrip() for ln in new.replace("\r", "\n").split("\n")]
        out = "\n".join(ln for ln in lines if ln)
        print(f"--- {label} (alive={self.p.isalive()}) ---")
        print(out[-tail:])

    def send(self, s):
        try:
            self.p.write(s)
        except (EOFError, OSError) as e:
            print("write failed", e)

    def close(self):
        if self.p.isalive():
            self.p.terminate(force=True)


def fresh(name):
    home = BASE / name
    (home / "local").mkdir(parents=True, exist_ok=True)
    (home / "roaming").mkdir(parents=True, exist_ok=True)
    return dict(
        ENV,
        USERPROFILE=str(home),
        HOME=str(home),
        LOCALAPPDATA=str(home / "local"),
        APPDATA=str(home / "roaming"),
    )


try:
    print("\n===== N first start on a fresh account, no provider =====", flush=True)
    for attempt in (1, 2):
        t = Term([GPTME], fresh(f"new{attempt}"), cwd=BASE)
        t.show("start", 20, tail=3000)
        t.send("\r")
        t.show("enter", 6)
        t.send("\x03")
        t.show("ctrl-c", 5)
        t.close()

    for attempt in (1, 2):
        print(f"\n===== N menu: press Enter ({attempt}) =====", flush=True)
        t = Term([GPTME, "-m", "local/fake"], FAKE)
        t.show("start", 15, tail=700)
        t.send("\r")
        t.show("enter", 5, tail=500)
        t.close()

    print("\n===== N menu: type 99 =====", flush=True)
    t = Term([GPTME, "-m", "local/fake"], FAKE)
    t.show("start", 15, tail=300)
    t.send("99\r")
    t.show("99", 5, tail=500)
    t.close()

    print("\n===== N chat in terminal =====", flush=True)
    t = Term([GPTME, "-m", "local/fake", "--name", "pty"], FAKE)
    t.show("start", 15, tail=600)
    t.send("hello Grüße\r")
    t.show("question")
    t.send("SLOW please\r")
    time.sleep(5)
    t.send("\x03")
    t.show("ctrl-c during reply", 6, tail=800)
    REQUESTS.clear()
    t.send("what did you write\r")
    t.show("next question", tail=500)
    seen("after ctrl-c", "word[0-9]+")
    t.send("/shell ping -n 40 127.0.0.1\r")
    time.sleep(7)
    t.send("\x03")
    t.show("ctrl-c during shell", 8)
    t.send("/shell echo after-interrupt\r")
    t.show("shell after ctrl-c", 8, tail=900)
    t.send("\x04")
    t.show("ctrl-d", 6, tail=500)
    t.send("\x1a\r")
    t.show("ctrl-z enter", 6, tail=500)
    t.send("/exit\r")
    t.show("exit", 6, tail=500)
    t.close()

    print("\n===== N resume in terminal =====", flush=True)
    t = Term([GPTME, "-m", "local/fake", "-r"], FAKE)
    t.show("resume", 15)
    t.send("/exit\r")
    t.show("exit", 6, tail=300)
    t.close()
except Exception as e:  # keep the rest of the log
    print("pty failed:", type(e).__name__, e)

srv.shutdown()
print("\nPROBE DONE", flush=True)
os._exit(0)
