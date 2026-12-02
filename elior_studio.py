#!/usr/bin/env python3
"""
ELIOR Studio
------------
Starts the video relay (MediaMTX) and the ELIOR server, then opens the Studio dashboard.
Double-click "ELIOR Studio.exe" and everything runs. Start it again at any time to bring
the dashboard window back. Use the Quit button in the dashboard to stop everything.
"""
import ctypes
import os
import socket
import subprocess
import sys
import threading
import urllib.request
import webbrowser

VERSION = "1.0"
FROZEN = getattr(sys, "frozen", False)
HERE = os.path.dirname(os.path.abspath(__file__))
APP_DIR = os.path.dirname(sys.executable) if FROZEN else HERE   # MediaMTX lives next to the app
BUNDLE = getattr(sys, "_MEIPASS", HERE)                          # the html pages live here
DATA_DIR = os.environ.get("ELIOR_DATA") or os.path.join(
    os.environ.get("APPDATA") or os.path.expanduser("~/.config"), "ELIOR")
os.makedirs(DATA_DIR, exist_ok=True)
os.environ["ELIOR_DATA"] = DATA_DIR            # must be set before importing serve
LOG = os.path.join(DATA_DIR, "studio.log")

if FROZEN or os.environ.get("ELIOR_LOG_TO_FILE"):
    # a windowed app has no console, so send messages to a log file instead
    try:
        if os.path.exists(LOG) and os.path.getsize(LOG) > 1_000_000:
            os.remove(LOG)
        sys.stdout = sys.stderr = open(LOG, "a", buffering=1, encoding="utf-8")
    except OSError:
        pass

import serve  # noqa: E402  (after ELIOR_DATA is set)

serve.ROOT = BUNDLE
DASHBOARD = f"http://localhost:{serve.HTTP_PORT}/studio.html"


def tell_user(text):
    print(text)
    if os.name == "nt":
        try:
            ctypes.windll.user32.MessageBoxW(0, text, "ELIOR Studio", 0x10)
        except Exception:
            pass


def port_open(port, host="127.0.0.1"):
    try:
        socket.create_connection((host, port), 0.3).close()
        return True
    except OSError:
        return False


# ---------------------------------------------------------------- video relay (MediaMTX)
class Relay:
    def __init__(self):
        name = "mediamtx.exe" if os.name == "nt" else "mediamtx"
        self.dir = os.path.join(APP_DIR, "mediamtx")
        self.exe = os.path.join(self.dir, name)
        self.proc = None

    def start(self):
        if self.proc and self.proc.poll() is None:
            return
        if port_open(8889) or not os.path.exists(self.exe):
            return
        cfg = os.path.join(self.dir, "mediamtx.yml")
        args = [self.exe] + ([cfg] if os.path.exists(cfg) else [])
        log = open(os.path.join(DATA_DIR, "mediamtx.log"), "ab")
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        self.proc = subprocess.Popen(args, cwd=self.dir, stdout=log, stderr=log, creationflags=flags)

    def stop(self):
        p, self.proc = self.proc, None
        if p and p.poll() is None:
            p.terminate()
            try:
                p.wait(3)
            except subprocess.TimeoutExpired:
                p.kill()

    def restart(self):
        self.stop()
        self.start()
        return {"ok": True}

    def state(self):
        if self.proc and self.proc.poll() is None:
            return "running"
        if port_open(8889):
            return "external"      # a relay that was already running (for example one you started yourself)
        if not os.path.exists(self.exe):
            return "missing"
        return "stopped"


relay = Relay()


# ---------------------------------------------------------------- dashboard hooks
def status():
    snap = serve.snapshot()
    return {
        "version": VERSION,
        "ip": serve.INFO["ip"],
        "httpPort": serve.HTTP_PORT,
        "httpsPort": serve.HTTPS_PORT,
        "https": serve.INFO["https"],
        "relay": relay.state(),
        "cameras": snap["cameras"],
        "directors": snap["directors"],
        "dataDir": DATA_DIR,
    }


def shutdown():
    relay.stop()
    os._exit(0)


def quit_studio():
    threading.Timer(0.4, shutdown).start()
    return {"ok": True}


# ---------------------------------------------------------------- opening the dashboard window
def find_app_browser():
    pf = os.environ.get("ProgramFiles", r"C:\Program Files")
    pf86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
    local = os.environ.get("LOCALAPPDATA", "")
    for p in (
        os.path.join(pf86, r"Microsoft\Edge\Application\msedge.exe"),
        os.path.join(pf, r"Microsoft\Edge\Application\msedge.exe"),
        os.path.join(pf, r"Google\Chrome\Application\chrome.exe"),
        os.path.join(pf86, r"Google\Chrome\Application\chrome.exe"),
        os.path.join(local, r"Google\Chrome\Application\chrome.exe"),
    ):
        if p and os.path.exists(p):
            return p
    return None


def open_dashboard():
    """Opens the dashboard as its own app-style window (Edge or Chrome), or a normal browser tab."""
    if os.environ.get("ELIOR_NO_WINDOW"):
        return
    exe = find_app_browser() if os.name == "nt" else None
    if exe:
        try:
            subprocess.Popen([exe, f"--app={DASHBOARD}", "--window-size=540,880"])
            return
        except OSError:
            pass
    webbrowser.open(DASHBOARD)


def already_running():
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{serve.HTTP_PORT}/api/studio/status", timeout=1) as r:
            return r.status == 200
    except Exception:
        return False


def main():
    if already_running():          # a second launch just brings the window back
        open_dashboard()
        return
    relay.start()
    try:
        serve.start(quiet=True)
    except OSError as e:
        relay.stop()
        tell_user(
            f"ELIOR Studio could not start its server ({e}).\n\n"
            f"Another program may be using port {serve.HTTP_PORT} or {serve.HTTPS_PORT}. "
            "Close it (or an old ELIOR window) and try again."
        )
        return
    serve.INFO["studio"] = True
    serve.STUDIO_HOOKS.update({"status": status, "quit": quit_studio, "relay-restart": relay.restart})
    open_dashboard()
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        pass
    finally:
        relay.stop()


if __name__ == "__main__":
    main()
