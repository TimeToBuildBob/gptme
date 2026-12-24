"""macOS desktop journey for gptme/gptme#6555, on a disposable GitHub runner.

Drives the published app through the accessibility API (WKWebView has no debugging port).
Files written by the tools and the conversation log on disk decide pass or fail.
"""

import os
import plistlib
import re
import shutil
import subprocess
import sys
import time
import traceback
import urllib.request
from pathlib import Path

import psutil
from ApplicationServices import (
    AXIsProcessTrusted,
    AXUIElementCopyActionNames,
    AXUIElementCopyAttributeValue,
    AXUIElementCreateApplication,
    AXUIElementPerformAction,
    AXUIElementSetAttributeValue,
    AXValueGetValue,
    kAXValueCGPointType,
    kAXValueCGSizeType,
)
from Quartz import (
    CGEventCreateMouseEvent,
    CGEventPost,
    kCGEventLeftMouseDown,
    kCGEventLeftMouseUp,
    kCGEventMouseMoved,
    kCGHIDEventTap,
)

if os.environ.get("GITHUB_ACTIONS") != "true":
    sys.exit("only for a disposable runner: this deletes the app's profile")

HOME = Path.home()
VER = os.environ["VER"]
APP = Path("/Applications/gptme.app")
DATA = [
    HOME / ".local/share/gptme",
    HOME / ".config/gptme",
    HOME / "Library/Application Support/gptme",
    HOME / "Library/Application Support/org.gptme.tauri",
]
WEB = [
    HOME / "Library/WebKit/org.gptme.tauri",
    HOME / "Library/WebKit/gptme-tauri",
    HOME / "Library/Caches/org.gptme.tauri",
    HOME / "Library/Caches/gptme-tauri",
]
results = []


def check(name, ok, detail=""):
    results.append((name, bool(ok)))
    print(("PASS " if ok else "FAIL ") + name, detail, flush=True)


def sh(*cmd, t=120):
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=t)
    return r.returncode, (r.stdout + r.stderr).strip()


def osa(script):
    rc, out = sh("osascript", "-e", script, t=30)
    if rc:
        print("osascript failed:", script[:80], out)
    return rc == 0


def procs():
    out = []
    for p in psutil.process_iter(["pid", "ppid", "name", "exe"]):
        if "gptme.app" in (p.info["exe"] or "") or "gptme-server" in (
            p.info["name"] or ""
        ):
            out.append((p.info["pid"], p.info["ppid"], p.info["name"]))
    return out


def find(name):
    hits = set(HOME.glob(name))
    for base in DATA:
        if base.exists():
            hits |= set(base.rglob(name))
    return sorted(hits)


def lines(name):
    return [ln for f in find(name) for ln in f.read_text(errors="replace").splitlines()]


def killall():
    for pid, _, _ in procs():
        subprocess.run(["kill", "-9", str(pid)], capture_output=True)
    time.sleep(2)


def reset():
    killall()
    for d in DATA + WEB:
        shutil.rmtree(d, ignore_errors=True)
    for f in HOME.glob("receipt-*"):
        f.unlink()


def install():
    dmg = next(Path("dl").glob(f"gptme_{VER}_aarch64.dmg")).resolve()
    shutil.rmtree(APP, ignore_errors=True)
    # Mark it as a browser download, so the Gatekeeper check below is the one a user gets.
    sh("xattr", "-w", "com.apple.quarantine", "0081;00000000;Safari;", str(dmg))
    rc, out = sh("hdiutil", "attach", "-nobrowse", "-mountpoint", "/tmp/gm", str(dmg))
    print("attach", rc, out[-200:])
    print("dmg contents", [p.name for p in Path("/tmp/gm").iterdir()])
    sh("ditto", "/tmp/gm/gptme.app", str(APP))
    sh("hdiutil", "detach", "/tmp/gm")
    info = plistlib.loads((APP / "Contents/Info.plist").read_bytes())
    print(
        "bundle",
        info["CFBundleIdentifier"],
        info["CFBundleShortVersionString"],
        info["CFBundleExecutable"],
    )
    print("binaries", [p.name for p in (APP / "Contents/MacOS").iterdir()])
    check(
        "install: bundle has the release version",
        info["CFBundleShortVersionString"] == VER,
    )
    rc, out = sh("codesign", "--verify", "--deep", "--strict", "--verbose=2", str(APP))
    check("install: signature is valid", rc == 0, out[-300:])
    rc, out = sh("spctl", "-a", "-vv", "-t", "exec", str(APP))
    check("install: Gatekeeper accepts it", rc == 0, out)
    rc, out = sh("xcrun", "stapler", "validate", str(APP))
    print("stapler", rc, out[-200:])
    print("quarantine", sh("xattr", "-l", str(APP)))
    # The first-open prompt is a system dialog; the check above covers its verdict.
    sh("xattr", "-dr", "com.apple.quarantine", str(APP))


def prompts(press=None):
    """System permission dialogs; answers them with *press* when given."""
    seen = []
    for p in psutil.process_iter(["pid", "name"]):
        if p.info["name"] not in ("UserNotificationCenter", "CoreServicesUIAgent"):
            continue
        stack = list(
            attr(AXUIElementCreateApplication(p.info["pid"]), "AXWindows") or []
        )
        buttons = []
        while stack:
            e = stack.pop()
            ls = label(e)
            if attr(e, "AXRole") == "AXButton":
                buttons.append((e, ls))
            elif ls:
                seen += ls
            stack += list(attr(e, "AXChildren") or [])
        for e, ls in buttons:
            if press and press in [x.replace("\u2019", "'") for x in ls]:
                print(
                    "prompt",
                    seen,
                    "->",
                    press,
                    "rc",
                    AXUIElementPerformAction(e, "AXPress"),
                )
                time.sleep(1)
    return seen


def attr(e, a):
    err, v = AXUIElementCopyAttributeValue(e, a, None)
    return v if err == 0 else None


def label(e):
    out = []
    for a in ("AXTitle", "AXDescription", "AXValue", "AXPlaceholderValue"):
        v = attr(e, a)
        if isinstance(v, str) and v.strip():
            out.append(v.strip())
    return out


class App:
    def __init__(self, tag):
        self.tag, self.n = tag, 0
        log = Path("shots").resolve() / f"{tag}-app.log"
        self.t0 = time.time()
        rc, out = sh(
            "open",
            "-n",
            "-a",
            str(APP),
            "--env",
            "MODEL=mock/echo",
            "--stdout",
            str(log),
            "--stderr",
            str(log),
        )
        print(tag, "open rc", rc, out)
        for _ in range(60):
            main = [p for p in procs() if "server" not in p[2]]
            if main:
                break
            time.sleep(0.5)
        self.pid = main[0][0]
        self.ax = AXUIElementCreateApplication(self.pid)
        for _ in range(60):
            if self.windows():
                break
            time.sleep(1)
        print(
            tag,
            "pid",
            self.pid,
            "windows",
            len(self.windows()),
            f"{time.time() - self.t0:.0f}s",
        )
        self.front()

    def windows(self):
        return list(attr(self.ax, "AXWindows") or [])

    def front(self):
        osa(
            f'tell application "System Events" to set frontmost of (first process whose unix id is {self.pid}) to true'
        )

    def walk(self):
        stack = [(w, 0) for w in reversed(self.windows())]
        n = 0
        while stack and n < 6000:
            e, d = stack.pop()
            n += 1
            yield e, d
            for c in reversed(list(attr(e, "AXChildren") or [])):
                stack.append((c, d + 1))

    def nodes(self):
        return [(e, d, attr(e, "AXRole") or "", label(e)) for e, d in self.walk()]

    def text(self):
        return "\n".join(s for _, _, _, ls in self.nodes() for s in ls)

    def button(self, name, exact=True):
        for e, _, role, ls in self.nodes():
            if role not in ("AXButton", "AXLink", "AXMenuItem"):
                continue
            hay = ls or self.inner(e)
            if any(s == name if exact else name in s for s in hay):
                return e
        return None

    def inner(self, e):
        out = []
        for c in attr(e, "AXChildren") or []:
            out += label(c) + self.inner(c)
        return out

    def wait(self, fn, t=30):
        end = time.time() + t
        while time.time() < end:
            v = fn()
            if v:
                return v
            time.sleep(0.5)
        return None

    def press(self, name, t=15, exact=True):
        e = self.wait(lambda: self.button(name, exact), t)
        if not e:
            print("no button:", name)
            return False
        err, acts = AXUIElementCopyActionNames(e, None)
        rc = AXUIElementPerformAction(e, "AXPress")
        print(
            "pressed", name, "enabled", attr(e, "AXEnabled"), "rc", rc, list(acts or [])
        )
        return rc == 0

    def click(self, e):
        """A real mouse click in the middle of *e*."""
        _, pos = AXValueGetValue(attr(e, "AXPosition"), kAXValueCGPointType, None)
        _, size = AXValueGetValue(attr(e, "AXSize"), kAXValueCGSizeType, None)
        at = (pos.x + size.width / 2, pos.y + size.height / 2)
        self.front()
        for kind in (kCGEventMouseMoved, kCGEventLeftMouseDown, kCGEventLeftMouseUp):
            CGEventPost(kCGHIDEventTap, CGEventCreateMouseEvent(None, kind, at, 0))
            time.sleep(0.1)
        print("clicked", at)

    def chat_text(self):
        """Text inside the chat pane only, without the sidebar previews."""
        for e, _, _, ls in self.nodes():
            if "Chat content" in ls:
                return "\n".join(self.inner(e))
        return ""

    def shot(self, name, tree=False):
        self.n += 1
        base = f"shots/{self.tag}-{self.n:02}-{name}"
        sh("screencapture", "-x", base + ".png")
        ns = self.nodes()
        body = re.sub(r"\s+", " ", " | ".join(s for _, _, _, ls in ns for s in ls))
        print(f"--- [{self.tag} {name}] {len(ns)} nodes: {body[:900]}", flush=True)
        if tree:
            Path(base + ".tree.log").write_text(
                "\n".join(f"{'  ' * d}{r} {ls}" for _, d, r, ls in ns)
            )

    def server(self, t=120):
        end = time.time() + t
        while time.time() < end:
            try:
                url = "http://127.0.0.1:5700/api/v2/server/health"
                if urllib.request.urlopen(url, timeout=3).status == 200:
                    print("server up", f"{time.time() - self.t0:.0f}s")
                    return True
            except Exception:
                pass
            time.sleep(0.5)
        return False

    def wizard(self):
        if not self.press("Get started", 20):
            print("no wizard")
            return
        time.sleep(1)
        self.press("Local", exact=False)
        time.sleep(2)
        for name in ("Connect", "Continue"):
            self.press(name, 8)
            time.sleep(4)
        self.shot("wizard-end", tree=True)
        for name in ("Skip for now", "Start using gptme"):
            self.press(name, 3)
            time.sleep(2)

    def input(self):
        found = [e for e, _, r, _ in self.nodes() if r == "AXTextArea"]
        return found[-1] if found else None

    def send(self, text):
        i = self.wait(
            lambda: (lambda e: e if e and attr(e, "AXEnabled") else None)(self.input()),
            60,
        )
        if not i:
            raise RuntimeError("no enabled chat input")
        self.front()
        AXUIElementSetAttributeValue(i, "AXFocused", True)
        time.sleep(0.5)
        subprocess.run(["pbcopy"], input=text.encode(), check=True)
        osa('tell application "System Events" to keystroke "v" using command down')
        time.sleep(1.5)
        got = attr(self.input(), "AXValue")
        if (got or "").strip() != text.strip():
            self.shot("typing-mismatch", tree=True)
            raise RuntimeError(f"input holds {got!r}")
        osa('tell application "System Events" to key code 36')

    def new_chat(self):
        self.front()
        if not self.press("New conversation", 5):
            osa('tell application "System Events" to keystroke "n" using option down')
        time.sleep(4)

    def pending(self, fname):
        ok = self.wait(lambda: self.button("Execute"), 60)
        self.shot(f"pending-{fname}")
        if not ok:
            raise RuntimeError("no Execute button within 60 s")
        check(f"{self.tag}: {fname} not written before approval", not find(fname))

    def settle(self, fname, t=20):
        end = time.time() + t
        while time.time() < end and not find(fname):
            time.sleep(0.5)
        time.sleep(4)
        return [(str(f), f.read_text(errors="replace")) for f in find(fname)]

    def close(self, how):
        before = procs()
        if how == "button":
            w = self.windows()[0]
            b = attr(w, "AXCloseButton")
            print(
                "close button",
                b is not None,
                "rc",
                AXUIElementPerformAction(b, "AXPress") if b else None,
            )
        elif how == "quit":
            self.front()
            osa('tell application "System Events" to keystroke "q" using command down')
        else:
            subprocess.run(["kill", "-9", str(self.pid)])
        t = time.time()
        while procs() and time.time() - t < 30:
            time.sleep(0.5)
        left = procs()
        check(
            f"{self.tag}: {how}: no gptme process left",
            not left,
            f"{time.time() - t:.1f}s before={before} left={left}",
        )
        killall()


def fence(lang, code):
    return f"Check the log.\n\n```{lang}\n{code}\n```"


def step(name, fn):
    try:
        fn()
    except Exception:
        check(name, False, traceback.format_exc()[-900:])


def startup(a, t=90):
    """What the window says while the bundled server boots, and which prompts appear."""
    last, healthy, asked = None, None, []
    while time.time() - a.t0 < t:
        now = time.time() - a.t0
        if healthy is None:
            try:
                url = "http://127.0.0.1:5700/api/v2/server/health"
                urllib.request.urlopen(url, timeout=0.5)
                healthy = now
                print(f"{a.tag} {now:.1f}s server healthy")
            except Exception:
                pass
        seen = prompts()
        if seen:
            asked.append((round(now, 1), seen))
            sh("screencapture", "-x", f"shots/{a.tag}-prompt-{len(asked)}.png")
            prompts("Don't Allow")
        body = a.text()
        state = (
            "failed-to-start"
            if "failed to start" in body
            else "disconnected"
            if "No gptme server connected" in body
            else "other"
        )
        if state != last:
            print(f"{a.tag} {now:.1f}s ui={state}")
            last = state
        if healthy and now > healthy + 12:
            break
        time.sleep(0.3)
    check(f"{a.tag}: bundled server starts", healthy is not None, f"{healthy}")
    check(f"{a.tag}: no system permission prompt", not asked, str(asked))
    a.front()


def main():
    print("AX trusted", AXIsProcessTrusted(), sh("sw_vers")[1].replace("\n", " "))
    reset()
    install()
    a = App("first")
    a.shot("launch", tree=True)
    step("startup", lambda: startup(a))
    step("wizard", a.wizard)
    a.shot("ready", tree=True)

    def tool(name, lang, code, want):
        def run():
            f = f"receipt-{name}.txt"
            a.new_chat()
            a.send(fence(lang, code))
            a.pending(f)
            a.press("Execute")
            got = a.settle(f, 30)
            a.shot(name, tree=True)
            check(f"{name}: ran once after approval", lines(f) == want, str(got))
            a.press("Stop generation", 3)

        return run

    def stop_pending():
        f = "receipt-stop-pending.txt"
        a.new_chat()
        a.send(fence(f"append {f}", "BAD"))
        a.pending(f)
        ok = a.press("Stop generation", 5)
        time.sleep(3)
        a.shot("stop-pending")
        check(
            "stop while approval is pending: withdrawn, nothing written",
            ok and not a.button("Execute") and not find(f),
            f"files={find(f)}",
        )

    def stop_running():
        s, d = "receipt-started.txt", "receipt-finished.txt"
        a.new_chat()
        a.send(fence("shell", f"touch ~/{s}; sleep 20; touch ~/{d}"))
        a.pending(s)
        a.press("Execute")
        check("stop while running: tool had started", a.wait(lambda: find(s), 20))
        ok = a.press("Stop generation", 5)
        time.sleep(25)
        a.shot("stop-running")
        check(
            "stop while running: the rest of the tool does not run",
            ok and not find(d),
            f"files={find(d)}",
        )

    step(
        "append",
        tool(
            "append", "append receipt-append.txt", "RECEIPT-APPEND", ["RECEIPT-APPEND"]
        ),
    )
    step(
        "shell",
        tool(
            "shell",
            "shell",
            "echo RAN >> ~/receipt-shell.txt; pwd; echo $PATH",
            ["RAN"],
        ),
    )
    step("stop pending", stop_pending)
    step("stop running", stop_running)
    for f in find("conversation.jsonl"):
        shutil.copy(f, f"shots/{f.parent.name}.jsonl.log")
    step("close", lambda: a.close("button"))

    c = App("second")
    step("startup", lambda: startup(c))
    c.shot("start", tree=True)

    def reopen():
        check("second: no setup wizard", not c.button("Get started"))
        conv = [
            f.parent
            for f in find("conversation.jsonl")
            if "RECEIPT-APPEND" in f.read_text()
        ]
        print("append conversation", conv)
        # The row's accessibility press only selects it, so click it like a user would.
        row = next(
            e
            for e, _, role, ls in c.nodes()
            if role == "AXCheckBox"
            and any("append receipt-append.txt" in x for x in ls)
        )
        name = label(row)[0].split(" Star conversation")[0]
        c.click(row)
        time.sleep(6)
        c.shot("reopened", tree=True)
        chat = c.chat_text()
        titles = [attr(w, "AXTitle") for w in c.windows()]
        print("row", name, "titles", titles, "chat", chat[:400])
        check(
            "second: conversation reopens with its history",
            f"gptme - {name}" in titles and "Echo: Check the log." in chat,
        )
        log = conv[0] / "conversation.jsonl"
        c.send("resume-check")
        ok = c.wait(lambda: "Echo: resume-check" in log.read_text(), 30)
        time.sleep(3)
        c.shot("followup")
        check(
            "second: follow-up is answered in the same conversation",
            ok and "Echo: resume-check" in c.chat_text(),
        )
        check(
            "second: effect not repeated",
            lines("receipt-append.txt") == ["RECEIPT-APPEND"],
        )

    step("reopen", reopen)
    step("quit", lambda: c.close("quit"))
    d = App("third")
    d.server()
    time.sleep(3)
    step("kill", lambda: d.close("kill -9"))


try:
    main()
except Exception:
    traceback.print_exc()
finally:
    killall()
    print("\n=== SUMMARY")
    for n, ok in results:
        print("PASS" if ok else "FAIL", n)
