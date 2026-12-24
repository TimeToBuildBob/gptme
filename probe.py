"""First-user walk of gptme in a macOS terminal: fake OpenAI server, real zsh in a pty."""

import base64
import fcntl
import json
import os
import pty
import re
import shutil
import signal
import struct
import subprocess
import sys
import termios
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pyte

F = "```"
TOOLS = {
    "save": f"I'll write it.\n\n{F}save hello.py\nprint('hello from the file')\n{F}\n",
    "run": f"{F}shell\npython3 hello.py; sw_vers -productName\n{F}\n",
    "sleep": f"{F}shell\necho started; sleep 60; echo finished\n{F}\n",
    "bash4": f"{F}shell\ndeclare -A m; m[a]=1; echo ${{m[a]}}; mapfile -t l < /etc/shells; echo ${{#l[@]}}\n{F}\n",
    "after": f"{F}shell\necho still-alive $((40+2)); pwd\n{F}\n",
}
REQ = []
CLIP = threading.Lock()  # one clipboard for all cases


def text_of(m):
    c = m.get("content")
    if isinstance(c, list):
        return " ".join(
            p.get("text", f"[{p.get('type')}]") for p in c if isinstance(p, dict)
        )
    return c or ""


class Fake(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def _json(self, o):
        d = json.dumps(o).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(d)))
        self.end_headers()
        self.wfile.write(d)

    def do_GET(self):
        self._json({"object": "list", "data": [{"id": "fake", "object": "model"}]})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        REQ.append(body)
        last = text_of(body["messages"][-1])
        m = re.search(r"\bASK (\w+)", last[:400])
        slow = "SLOW" in last[:200]
        reply = TOOLS.get(m.group(1), "?") if m else "REPLY Grüße 👋 ok"
        if slow:
            reply = " ".join(f"word{i}" for i in range(100))
        base = {"id": "x", "created": 0, "model": "fake"}
        if not body.get("stream"):
            msg = {"role": "assistant", "content": reply}
            self._json(
                base
                | {
                    "object": "chat.completion",
                    "choices": [{"index": 0, "finish_reason": "stop", "message": msg}],
                    "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
                }
            )
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()
        try:
            for piece in re.findall(r"\s*\S+\s*", reply):
                ch = {"index": 0, "delta": {"content": piece}, "finish_reason": None}
                o = base | {"object": "chat.completion.chunk", "choices": [ch]}
                self.wfile.write(f"data: {json.dumps(o)}\n\n".encode())
                self.wfile.flush()
                if slow:
                    time.sleep(0.15)
            self.wfile.write(b"data: [DONE]\n\n")
        except OSError:
            pass
        self.close_connection = True


SYS = "/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"
ROOT = Path("/Users/runner/walk")
OUT = Path("out").resolve()


def env(ver, case, fake=True, **kw):
    home = ROOT / ver / case
    (home / "proj").mkdir(parents=True, exist_ok=True)
    (home / ".zshrc").write_text("PS1='%1~ %% '\n")
    e = {
        "HOME": str(home),
        "USER": "runner",
        "LOGNAME": "runner",
        "SHELL": "/bin/zsh",
        "TERM": "xterm-256color",
        "LANG": "en_US.UTF-8",
        "TMPDIR": os.environ["TMPDIR"],
        "PATH": f"/tmp/gi/{ver}-bin:{SYS}",
    }
    if fake:
        e.update(
            OPENAI_BASE_URL="http://127.0.0.1:8899/v1",
            OPENAI_API_KEY="x",
            MODEL="local/fake",
            TOOL_FORMAT="markdown",
        )
    e.update(kw)
    return e


class Log:
    def __init__(self, ver, case):
        self.f = open(OUT / f"{case}.{ver}.log", "w")

    def __call__(self, *a):
        print(*a, file=self.f, flush=True)


def sh(log, e, cmd, cwd=None, timeout=90, tail=3000):
    log(f"\n$ {cmd}")
    t = time.time()
    try:
        p = subprocess.run(
            ["/bin/zsh", "-c", cmd],
            env=e,
            cwd=cwd or e["HOME"] + "/proj",
            input="",
            capture_output=True,
            text=True,
            errors="backslashreplace",
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as x:
        log(f"TIMEOUT {timeout}s", (x.stdout or b"")[-tail:], (x.stderr or b"")[-tail:])
        return None
    log((p.stdout + ("\n--- stderr\n" + p.stderr if p.stderr else ""))[-tail:])
    log(f"[rc={p.returncode} {time.time() - t:.1f}s]")
    return p


class Term:
    """zsh in a pty; show() prints the screen lines that are new since last time."""

    def __init__(self, log, e, cwd=None):
        self.log = log
        self.scr = pyte.HistoryScreen(110, 45, history=5000)
        self.st = pyte.ByteStream(self.scr)
        self.raw = b""
        self.last = time.time()
        self.seen = 0
        self.p, slave = pty.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 45, 110, 0, 0))
        self.proc = subprocess.Popen(
            [sys.executable, "-c", "import os,fcntl,termios;fcntl.ioctl(0,termios.TIOCSCTTY,0);os.execv('/bin/zsh',['-zsh'])"],
            stdin=slave, stdout=slave, stderr=slave, env=e,
            cwd=cwd or e["HOME"] + "/proj", start_new_session=True,
        )
        os.close(slave)
        threading.Thread(target=self._read, daemon=True).start()
        self.show("shell", 5, quiet=0.7)

    def _read(self):
        while True:
            try:
                d = os.read(self.p, 65536)
            except OSError:
                return
            if not d:
                return
            self.raw += d
            self.last = time.time()
            try:
                self.st.feed(d)
            except Exception:
                pass
            if b"\x1b[6n" in d:  # a real terminal reports its cursor
                c = self.scr.cursor
                os.write(self.p, b"\x1b[%d;%dR" % (c.y + 1, c.x + 1))

    def lines(self):
        top = ["".join(r[x].data for x in range(110)).rstrip() for r in list(self.scr.history.top)]
        return top + [ln.rstrip() for ln in self.scr.display]

    def show(self, label, wait=20, quiet=2.0, tail=45):
        t = time.time()
        pos = len(self.raw)
        while time.time() - t < wait:
            time.sleep(0.1)
            if len(self.raw) > pos and time.time() - self.last > quiet:
                break
        ls = self.lines()
        while ls and not ls[-1]:
            ls.pop()
        new = ls[max(0, self.seen - 1) :]
        self.seen = len(ls)
        self.log(f"--- {label} ({time.time() - t:.1f}s)")
        self.log("\n".join(new[-tail:]))

    def key(self, x):
        os.write(self.p, x.encode())

    def line(self, x, label=None, **k):
        self.key(x)
        time.sleep(0.4)
        self.key("\r")
        self.show(label or x, **k)

    def end(self):
        try:
            os.killpg(self.proc.pid, signal.SIGKILL)
        except OSError:
            pass


def mock(blocks):
    # the text first: mock/echo puts "Echo: " in front, which would break the first fence
    return "go\n\n" + "\n\n".join(f"{F}{a}\n{b}\n{F}" for a, b in blocks + [("complete", "")])


def basics(ver, log):
    e = env(ver, "basics", fake=False)
    sh(log, e, "gptme --version; gptme-doctor", tail=6000)
    sh(log, e, "gptme hi </dev/null")
    sh(log, e, "gptme -n hi")
    sh(log, e, "gptme tools list", tail=4000)
    f = env(ver, "basics")
    sh(log, f, "printf 'line one\\nline two\\n' > note.txt; gptme -n 'summarize this' @note.txt")
    sh(log, f, "find $HOME -maxdepth 5 -not -path '*/logs/*' | head -60")


def first(ver, log):
    t = Term(log, env(ver, "first", fake=False))
    t.line("gptme", wait=40, quiet=5)
    t.key("\r")
    t.show("enter", 10)
    t.key("\x03")
    t.show("ctrl-c", 8)
    t.line("echo back", wait=6)
    t.end()


def chat(ver, log):
    e = env(ver, "chat")
    t = Term(log, e)
    t.line("gptme --name mac", wait=40, quiet=5)
    t.line("hello Grüße", wait=15)
    t.line("ASK save", wait=15)
    t.key("y\r")
    t.show("confirm y", 12)
    t.line("ASK run", wait=15)
    with CLIP:
        t.key("c\r")
        t.show("confirm c (copy)", 8)
        log("clipboard:", subprocess.run(["pbpaste"], capture_output=True).stdout)
    t.key("y\r")
    t.show("confirm y", 15)
    t.key("SLOW please\r")
    time.sleep(4)
    t.key("\x03")
    t.show("ctrl-c in reply", 10)
    t.line("ASK sleep", wait=12)
    t.key("y\r")
    time.sleep(5)
    t.key("\x03")
    t.show("ctrl-c in command", 12, quiet=4)
    t.line("ASK after", wait=12)
    t.key("y\r")
    t.show("command after ctrl-c", 15)
    t.line("ASK bash4", wait=12)
    t.key("y\r")
    t.show("bash 4 features", 15)
    t.line("/exit", wait=15)
    t.line("ls; cat hello.py", wait=5)
    t.line("gptme -r", wait=40, quiet=5)
    t.line("what did we do", wait=15)
    t.key("\x04")
    t.show("ctrl-d", 12, quiet=3)
    t.line("echo back", wait=5)
    t.end()


def tools(ver, log):
    e = env(ver, "tools", fake=False)
    p = Path(e["HOME"], "proj")
    (p / "README.md").write_text("old text\n")
    (p / "a.txt").write_text("alpha\nbeta\n")

    def go(name, blocks, cwd=None, **k):
        Path(e["HOME"], "q.txt").write_text(mock(blocks))
        log(f"\n##### {name}")
        cmd = 'gptme -n --no-stream --tool-format markdown -m mock/echo "$(cat ~/q.txt)"'
        return sh(log, e, cmd, cwd=cwd, **k)

    go("shell basics", [
        ("shell", "echo $BASH_VERSION; echo $SHELL; which python3; pwd; echo 'Grüße 👋'"),
        ("shell", "sed -i 's/alpha/ALPHA/' a.txt; cat a.txt"),
        ("shell", "timeout 5 echo hi; grep -P 'b' a.txt; readlink -f a.txt"),
        ("shell", "ls -la"),
    ], tail=5000)
    go("case-insensitive", [
        ("save readme.md", "new text"),
        ("shell", "ls; cat README.md"),
        ("read", "Readme.MD"),
        ("patch README.MD", "<<<<<<< ORIGINAL\nnew text\n=======\nnewer\n>>>>>>> UPDATED"),
        ("shell", "ls; cat README.md"),
    ], tail=5000)
    for name, base in (("/tmp, a symlink", "/tmp"), ("$TMPDIR", e["TMPDIR"])):
        d = Path(base) / f"w-{ver}"
        d.mkdir(exist_ok=True)
        go(name, [
            ("save x.py", "print(1)"),
            (f"save {d}/y.py", "print(2)"),
            ("read", f"{d}/y.py"),
            ("patch x.py", "<<<<<<< ORIGINAL\nprint(1)\n=======\nprint(11)\n>>>>>>> UPDATED"),
            ("shell", "pwd; ls; python3 x.py"),
        ], cwd=str(d), tail=5000)
    go("ipython + screenshot", [
        ("ipython", "import sys, platform; print(platform.mac_ver()[0], sys.version)"),
        ("ipython", "screenshot()"),
    ], timeout=120)
    go("background", [("shell", "bg sleep 2"), ("shell", "sleep 1; jobs")])
    go("tmux", [("tmux", "new-session 'echo in-tmux; sleep 3'"), ("tmux", "list-sessions")], timeout=60)


def files(ver, log):
    e = env(ver, "files")
    p = Path(e["HOME"], "proj")
    png = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
    )
    # macOS puts U+202F before AM/PM in screenshot names
    shot = p / "Screenshot 2026-12-24 at 3.11.12\u202fPM.png"
    shot.write_bytes(png)
    (p / "my notes.txt").write_text("SECRETWORD in notes\n")
    (p / "Grüße.txt").write_text("UMLAUTWORD\n")

    def sent(label, mark):
        reqs = [r for r in REQ if mark in json.dumps(r)]
        if not reqs:
            log(f"[{label}] model got no request")
            return
        ms = [text_of(m) for m in reqs[-1]["messages"]]
        got = {k: any(w in m for m in ms) for k, w in (("notes", "SECRETWORD"), ("umlaut", "UMLAUTWORD"), ("image", "[image_url]"))}
        log(f"[{label}] {got} last user text: {ms[-1][:300]!r}")

    sh(log, e, "gptme -n 'Q1 read it' @'my notes.txt'")
    sent("@'my notes.txt'", "Q1 read")
    sh(log, e, "gptme -n 'Q2 read it' '@Grüße.txt'")
    sent("@Grüße.txt", "Q2 read")
    sh(log, e, "gptme -n 'Q3 what is this' @Screenshot*")
    sent("@Screenshot*", "Q3 what")
    t = Term(log, e)
    t.line("gptme --name drag", wait=40, quiet=5)
    esc = str(shot).replace(" ", "\\ ").replace("\u202f", "\\\u202f")
    t.line(f"Q4 see {esc} ", "dragged screenshot", wait=15)
    sent("dragged", "Q4 see")
    t.line(f"Q5 see @{esc} ", "dragged screenshot after @", wait=15)
    sent("dragged after @", "Q5 see")
    t.line("Q6 see @my\\ notes.txt", wait=15)
    sent("@my\\ notes.txt", "Q6 see")
    with CLIP:
        script = f'set the clipboard to (read (POSIX file "{shot}") as «class PNGf»)'
        log("osascript", subprocess.run(["osascript", "-e", script], capture_output=True))
        t.key("Q7 look \x16")
        t.show("ctrl-v image", 8)
        t.key("\r")
        t.show("sent", 15)
        sent("ctrl-v image", "Q7 look")
        # Excel, Numbers and Word copy text and a picture of it; Cmd+V reaches gptme as a bracketed paste
        script = f'set the clipboard to {{«class PNGf»:(read (POSIX file "{shot}") as «class PNGf»), string:"CELLTEXT"}}'
        log("osascript both", subprocess.run(["osascript", "-e", script], capture_output=True), subprocess.run(["pbpaste"], capture_output=True).stdout)
        t.key("Q8 sum \x1b[200~CELLTEXT\x1b[201~")
        t.show("cmd-v with text and picture on the clipboard", 8)
        t.key("\r")
        t.show("sent", 15)
        sent("cmd-v text+picture", "Q8 sum")
    # a screenshot dragged from the Finder
    t.key("\x1b[200~" + str(shot).replace(" ", "\\ ") + " \x1b[201~")
    t.show("dropped screenshot", 6)
    t.key(" Q9 what\r")
    t.show("sent", 15)
    sent("dropped screenshot", "Q9 what")
    t.line("/exit", wait=10)
    t.end()
    # an external drive as most people have it: exFAT, everything mode 777
    dmg = e["HOME"] + "/x.dmg"
    sh(log, e, f"hdiutil create -quiet -size 40m -fs ExFAT -volname STICK{ver} {dmg}; hdiutil attach -quiet {dmg}; mkdir /Volumes/STICK{ver}/proj; ls -ld /Volumes/STICK{ver}/proj")
    Path(e["HOME"], "q.txt").write_text(mock([("save new.py", "print(1)"), ("shell", "echo x > old.txt; ls -la"), ("save old.txt", "y")]))
    sh(log, e, 'gptme -n --no-stream --tool-format markdown -m mock/echo "$(cat ~/q.txt)"', cwd=f"/Volumes/STICK{ver}/proj", tail=5000)
    subprocess.run(["hdiutil", "detach", "-force", f"/Volumes/STICK{ver}"], capture_output=True)


def service(ver, log):
    e = env(ver, "service")
    p = Path(e["HOME"], "agent")
    p.mkdir()
    la = "~/Library/LaunchAgents"
    sh(log, e, "gptme service init --help", tail=2500)
    sh(log, e, f"gptme service init --name walk{ver} --work-dir {p}; ls -la {la}; cat {la}/*.plist; plutil -lint {la}/*.plist", tail=6000)
    sh(log, e, f"launchctl load {la}/com.gptme.walk{ver}.plist; launchctl start com.gptme.walk{ver}; sleep 12; launchctl list com.gptme.walk{ver}; ls -la {p}/logs; tail -30 {p}/logs/*; launchctl unload {la}/com.gptme.walk{ver}.plist", tail=5000)
    # the agent manager: a stand-in workspace whose run takes a while
    w = Path(e["HOME"], "ws")
    run = w / "scripts/runs/autonomous/autonomous-run.sh"
    run.parent.mkdir(parents=True)
    run.write_text("#!/bin/bash\necho PATH=$PATH; which gptme; bash --version | head -1; sleep 25; exit 3\n")
    run.chmod(0o755)
    (w / "gptme.toml").write_text(f'[agent]\nname = "ag{ver}"\n')
    sh(log, e, "git init -q .; gptme-agent install; gptme-agent run; sleep 4; gptme-agent status; launchctl list org.gptme.agent.ag" + ver, cwd=str(w), tail=5000)
    sh(log, e, "sleep 24; gptme-agent status; gptme-agent logs; gptme-agent list; gptme-agent uninstall --help; cat ~/Library/LaunchAgents/org*.plist", cwd=str(w), tail=5000)
    subprocess.run(f"launchctl unload {e['HOME']}/Library/LaunchAgents/org.gptme*.plist", shell=True)


def server(ver, log):
    e = env(ver, "server")
    port = {"rel": 5711, "mas": 5712, "fix": 5713}[ver]
    path = OUT / f"server-out.{ver}.log"
    with open(path, "w") as lf:
        s = subprocess.Popen(
            ["/bin/zsh", "-c", f"exec gptme-server serve --port {port}"],
            env=e, cwd=e["HOME"] + "/proj", stdout=lf, stderr=lf,
        )
    try:
        t0 = time.time()
        up = ["curl", "-s", "-o", "/dev/null", f"http://127.0.0.1:{port}/"]
        while time.time() - t0 < 60 and subprocess.run(up).returncode:
            time.sleep(1)
        log(f"up after {time.time() - t0:.0f}s")
        sh(log, e, f"curl -si http://localhost:{port}/ | head -12")
        found = re.search(r"http://\S*(?:token|#)\S*", path.read_text())
        url = found.group(0) if found else f"http://localhost:{port}/"
        log("open", url.split("token")[0])
        from playwright.sync_api import sync_playwright

        with sync_playwright() as pw:
            b = pw.webkit.launch()
            pg = b.new_page(viewport={"width": 1200, "height": 800})
            pg.on("console", lambda m: log("console", m.type, m.text[:300]) if m.type in ("error", "warning") else None)
            pg.on("pageerror", lambda x: log("pageerror", str(x)[:400]))
            pg.goto(url)
            pg.wait_for_timeout(5000)
            pg.screenshot(path=OUT / f"web1.{ver}.png")
            log(pg.inner_text("body")[:900])
            box = pg.locator("textarea").first
            box.fill("ASK save", timeout=8000)
            box.press("Enter")
            pg.wait_for_timeout(8000)
            pg.screenshot(path=OUT / f"web2.{ver}.png")
            log("----", pg.inner_text("body")[-900:])
            b.close()
    finally:
        s.terminate()


def tui(ver, log):
    t = Term(log, env(ver, "tui"))
    t.line("gptme-tui", wait=40, quiet=5)
    t.line("hello", wait=15, quiet=3)
    t.line("ASK run", wait=15, quiet=3)
    t.key("y")
    t.show("y", 12, quiet=3)
    t.key("\x03")
    t.show("ctrl-c", 6)
    t.key("\x03")
    t.show("ctrl-c", 6)
    t.line("echo back", wait=5)
    t.end()


def one(a):
    ver, case = a
    log = Log(ver, case.__name__)
    t = time.time()
    try:
        case(ver, log)
    except Exception:
        log("PROBE ERROR", traceback.format_exc())
    print(ver, case.__name__, f"{time.time() - t:.0f}s", flush=True)


CASES = [basics, first, chat, tools, files, service, server, tui]

if __name__ == "__main__":
    shutil.rmtree(ROOT, ignore_errors=True)
    if not Path("/tmp/gi/fix-bin/gptme").exists():
        e = dict(os.environ, UV_TOOL_DIR="/tmp/gi/fix", UV_TOOL_BIN_DIR="/tmp/gi/fix-bin")
        subprocess.run(["uv", "tool", "install", "-q", "--python", "3.12", "gptme[server,tui] @ git+https://github.com/gptme/gptme.git"], env=e)
    tar = subprocess.run(["git", "archive", "FETCH_HEAD", "overlay"], capture_output=True).stdout
    site = next(Path("/tmp/gi/fix/gptme/lib").glob("python3*/site-packages"))
    print(subprocess.run(["tar", "-x", "--strip-components", "1", "-C", str(site)], input=tar, capture_output=True), flush=True)
    srv = ThreadingHTTPServer(("127.0.0.1", 8899), Fake)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    jobs = [(v, c) for c in (service, files, chat) for v in ("mas", "fix", "rel")]
    jobs += [(v, c) for c in (basics, first, tools, server, tui) for v in ("rel", "mas")]
    with ThreadPoolExecutor(6) as ex:
        list(ex.map(one, jobs))
    print("PROBE DONE", flush=True)
    os._exit(0)
