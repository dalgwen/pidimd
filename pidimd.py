#!/usr/bin/env python3
"""
pidimd — extinction/réveil intelligents du retroéclairage sur Raspberry Pi OS (labwc/Wayland).

Principe :
  * l'inactivité est détectée par `swayidle` (protocole ext_idle_notifier_v1 supporté par labwc) ;
  * au terme du délai d'inactivité, la luminosité du backlight descend à `dim_level` (défaut 15 %) ;
    avec `dim_level` à 0, les sorties Wayland sont éteintes avec `wlopm` ;
  * dès le retour d'activité, la luminosité revient au niveau `active_level` ;
  * une petite API HTTP JSON (locale par défaut) permet de piloter tout ça à distance.

Fichiers :
  ~/.config/pidimd/config.json   configuration (timeout, dim_level, active_level, port, token…)
  ~/.local/state/pidimd/state.json  état persistant (luminosité de référence et écran éteint)
"""
from __future__ import annotations

import glob
import json
import os
import shlex
import signal
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs

HOME = Path(os.environ.get("HOME", "/home/gwen"))
CONFIG_DIR = HOME / ".config" / "pidimd"
CONFIG_PATH = CONFIG_DIR / "config.json"
STATE_DIR = HOME / ".local" / "state" / "pidimd"
STATE_PATH = STATE_DIR / "state.json"
STATE_PATH_V2 = HOME / ".local" / "state" / "pidimd.json"
CLI_PATH = Path(__file__).resolve().parent / "pibright"

VERSION = "1.0"

DEFAULT_CONFIG = {
    "enabled": True,
    "timeout": 300,        # secondes d'inactivité avant extinction
    "dim_level": 15,       # luminosité en % lors de l'extinction
    "active_level": 100,   # luminosité en % au réveil
    "host": "127.0.0.1",
    "port": 8765,
    "device": None,        # None = détection automatique du backlight
    "token": None,         # secret optionnel pour l'API
    "wayland_display": "wayland-0",
}


# --------------------------------------------------------------------------- config
def load_config() -> dict:
    cfg = dict(DEFAULT_CONFIG)
    try:
        cfg.update(json.loads(CONFIG_PATH.read_text()))
    except Exception:
        pass
    cfg.pop("restore_level", None)
    return cfg


def save_config(cfg: dict) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(json.dumps(cfg, indent=2, sort_keys=True) + "\n")


# --------------------------------------------------------------------------- backlight
def backlight_paths(cfg: dict) -> tuple[str | None, int]:
    """Retourne (chemin du fichier brightness, valeur max)."""
    candidates = []
    if cfg.get("device"):
        candidates.append(f"/sys/class/backlight/{cfg['device']}")
    candidates += sorted(glob.glob("/sys/class/backlight/*"))
    for dev in candidates:
        bright = os.path.join(dev, "brightness")
        mx_path = os.path.join(dev, "max_brightness")
        if os.path.exists(bright):
            try:
                mx = int(open(mx_path).read().strip())
            except Exception:
                mx = 255
            if mx > 1:
                return bright, mx
    return None, 0


def read_brightness(cfg: dict) -> tuple[int | None, int]:
    path, mx = backlight_paths(cfg)
    if not path:
        return None, 0
    try:
        return int(open(path).read().strip()), mx
    except Exception:
        return None, mx


def write_brightness(cfg: dict, raw: int) -> bool:
    path, mx = backlight_paths(cfg)
    if not path:
        return False
    raw = max(0, min(mx, int(raw)))
    try:
        with open(path, "w") as fh:
            fh.write(str(raw))
        return True
    except Exception:
        return False


def percent_of(raw: int | None, mx: int) -> float | None:
    if raw is None or not mx:
        return None
    return round(100.0 * raw / mx, 1)


def set_percent(cfg: dict, pct: float) -> int | None:
    path, mx = backlight_paths(cfg)
    if not path:
        return None
    raw = int(round(mx * max(0.0, min(100.0, float(pct))) / 100.0))
    return raw if write_brightness(cfg, raw) else None


# --------------------------------------------------------------------------- état
def load_state() -> dict:
    for p in (STATE_PATH, STATE_PATH_V2):
        try:
            return json.loads(p.read_text())
        except Exception:
            continue
    return {}


def save_state(state: dict) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = STATE_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n")
    tmp.replace(STATE_PATH)


# --------------------------------------------------------------------------- démon
class Daemon:
    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.config = load_config()
        self.state = load_state()
        self.state.setdefault("baseline", None)
        self.state.setdefault("dimmed", False)
        self.state.setdefault("screen_off", False)
        self.state.setdefault("idle_since", None)
        self.state.setdefault("last_activity", None)
        self._stop = threading.Event()
        self._sway_proc: subprocess.Popen | None = None
        self._sway_thread: threading.Thread | None = None

    # -- backend ---------------------------------------------------------
    def current(self) -> dict:
        raw, mx = read_brightness(self.config)
        return {"raw": raw, "max": mx, "percent": percent_of(raw, mx)}

    def snapshot(self) -> dict:
        cur = self.current()
        return {
            "version": VERSION,
            "enabled": bool(self.config["enabled"]),
            "timeout": int(self.config["timeout"]),
            "dim_level": self.config["dim_level"],
            "active_level": self.config["active_level"],
            "brightness": cur,
            "baseline": self.state.get("baseline"),
            "dimmed": bool(self.state.get("dimmed")),
            "screen_off": bool(self.state.get("screen_off")),
            "idle_since": self.state.get("idle_since"),
            "last_activity": self.state.get("last_activity"),
            "device": backlight_paths(self.config)[0],
        }

    # -- actions ---------------------------------------------------------
    def _set_outputs_power(self, on: bool) -> str | None:
        option = "--on" if on else "--off"
        try:
            result = subprocess.run(
                ["wlopm", option, "*"], env=self._sway_env(),
                capture_output=True, text=True, check=False,
            )
        except OSError as exc:
            return f"impossible d'exécuter wlopm {option} : {exc}"
        if result.returncode != 0:
            detail = (result.stderr or "").strip() or f"code de sortie {result.returncode}"
            return f"échec de wlopm {option} : {detail}"
        return None

    def _wake_outputs(self) -> str | None:
        if not self.state.get("screen_off"):
            return None
        error = self._set_outputs_power(on=True)
        if error:
            return error
        self.state["screen_off"] = False
        save_state(self.state)
        return None

    def apply_dim(self) -> dict:
        with self.lock:
            cur = self.current()
            if not self.state.get("dimmed"):
                if cur["percent"] is not None:
                    self.state["baseline"] = cur["percent"]
                self.state["dimmed"] = True
                self.state["idle_since"] = time.time()
            level = self.config["dim_level"]
            if level == 0:
                if not self.state.get("screen_off"):
                    error = self._set_outputs_power(on=False)
                    if error:
                        save_state(self.state)
                        result = self.snapshot()
                        result["error"] = error
                        return result
                    self.state["screen_off"] = True
            elif not self.state.get("screen_off"):
                set_percent(self.config, level)
            save_state(self.state)
            return self.snapshot()

    def apply_restore(self) -> dict:
        with self.lock:
            error = self._wake_outputs()
            if error:
                result = self.snapshot()
                result["error"] = error
                return result
            set_percent(self.config, self.config["active_level"])
            self.state["dimmed"] = False
            self.state["idle_since"] = None
            self.state["last_activity"] = time.time()
            save_state(self.state)
            return self.snapshot()

    def set_brightness(self, percent: float) -> dict:
        with self.lock:
            error = self._wake_outputs()
            if error:
                return {"error": error}
            raw = set_percent(self.config, percent)
            if raw is None:
                return {"error": "backlight indisponible"}
            self.state["baseline"] = round(100.0 * raw / max(1, backlight_paths(self.config)[1]), 1)
            self.state["dimmed"] = False
            self.state["idle_since"] = None
            save_state(self.state)
            return self.snapshot()

    def set_raw_brightness(self, raw: int) -> dict:
        with self.lock:
            error = self._wake_outputs()
            if error:
                return {"error": error}
            path, mx = backlight_paths(self.config)
            if not path or not write_brightness(self.config, raw):
                return {"error": "backlight indisponible"}
            bounded_raw = max(0, min(mx, int(raw)))
            self.state["baseline"] = percent_of(bounded_raw, mx)
            self.state["dimmed"] = False
            self.state["idle_since"] = None
            save_state(self.state)
            return self.snapshot()

    def update_config(self, changes: dict) -> dict:
        with self.lock:
            restart_needed = False
            for key in ("timeout", "dim_level", "active_level", "host", "port", "token", "device"):
                if key in changes and changes[key] is not None:
                    if key == "timeout":
                        changes[key] = max(5, int(changes[key]))
                    if key == "dim_level":
                        changes[key] = max(0, min(100, int(changes[key])))
                    if key == "active_level":
                        changes[key] = max(0, min(100, int(changes[key])))
                    if key == "port":
                        changes[key] = int(changes[key])
                    self.config[key] = changes[key]
                    if key in ("timeout", "device"):
                        restart_needed = True
            if "enabled" in changes:
                self.config["enabled"] = bool(changes["enabled"])
                restart_needed = True
            save_config(self.config)
            if restart_needed:
                # Redemarrage asynchrone : la reponse HTTP ne doit pas attendre
                # l'arret/redemarrage de swayidle (sinon la CLI expire).
                threading.Thread(target=self.restart_swayidle, daemon=True).start()
            return self.snapshot()

    # -- swayidle --------------------------------------------------------
    def _sway_env(self) -> dict:
        env = dict(os.environ)
        env["WAYLAND_DISPLAY"] = self.config.get("wayland_display") or "wayland-0"
        env["XDG_RUNTIME_DIR"] = env.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
        env["HOME"] = str(HOME)
        env["PATH"] = "/usr/local/bin:/usr/local/sbin:/usr/sbin:/usr/bin:/sbin:/bin"
        env.pop("DISPLAY", None)
        return env

    def _sway_command(self) -> list[str]:
        cli = shlex.quote(sys.executable) + " " + shlex.quote(str(CLI_PATH))
        return [
            "swayidle", "-w",
            "timeout", str(int(self.config["timeout"])), cli + " dim",
            "resume", cli + " undim",
        ]

    def restart_swayidle(self) -> None:
        with self.lock:
            proc = self._sway_proc
            self._sway_proc = None
        if proc and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=5)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass

    def _sway_loop(self) -> None:
        while not self._stop.is_set():
            if not self.config.get("enabled", True):
                self._stop.wait(5)
                continue
            sock = Path(f"{os.environ.get('XDG_RUNTIME_DIR', f'/run/user/{os.getuid()}')}") / self.config.get("wayland_display", "wayland-0")
            if not sock.exists():
                self._stop.wait(10)
                continue
            cmd = self._sway_command()
            try:
                proc = subprocess.Popen(cmd, env=self._sway_env(),
                                        stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
            except Exception:
                self._stop.wait(10)
                continue
            with self.lock:
                self._sway_proc = proc
            try:
                proc.wait()
            except Exception:
                pass
            with self.lock:
                if self._sway_proc is proc:
                    self._sway_proc = None
            if not self._stop.is_set():
                self._stop.wait(5)

    # -- cycle de vie ----------------------------------------------------
    def run(self) -> None:
        self._sway_thread = threading.Thread(target=self._sway_loop, daemon=True)
        self._sway_thread.start()
        host = self.config.get("host", "127.0.0.1")
        port = int(self.config.get("port", 8765))
        handler = make_handler(self)
        httpd = ThreadingHTTPServer((host, port), handler)
        httpd.daemon_threads = True
        signal.signal(signal.SIGTERM, lambda *_: self.shutdown(httpd))
        signal.signal(signal.SIGINT, lambda *_: self.shutdown(httpd))
        print(f"pidimd {VERSION} — écoute sur http://{host}:{port}", flush=True)
        try:
            httpd.serve_forever(poll_interval=0.5)
        finally:
            self._stop.set()
            self.restart_swayidle()

    def shutdown(self, httpd) -> None:
        self._stop.set()
        threading.Thread(target=httpd.shutdown, daemon=True).start()


# --------------------------------------------------------------------------- HTTP
def make_handler(daemon: Daemon):
    class Handler(BaseHTTPRequestHandler):
        server_version = f"pidimd/{VERSION}"

        def log_message(self, fmt, *args):  # noqa: A003
            sys.stderr.write("[pidimd] " + (fmt % args) + "\n")

        # -- auth
        def _authorized(self, query: dict) -> bool:
            token = daemon.config.get("token")
            if not token:
                return True
            supplied = self.headers.get("X-Token") or (query.get("token") or [None])[0]
            return supplied == token

        def _send(self, code: int, payload: dict) -> None:
            body = json.dumps(payload, indent=2, sort_keys=True).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _body(self) -> dict:
            try:
                length = int(self.headers.get("Content-Length", "0") or 0)
                if length <= 0:
                    return {}
                return json.loads(self.rfile.read(length).decode() or "{}")
            except Exception:
                return {}

        def do_GET(self):  # noqa: N802
            parsed = urlparse(self.path)
            query = parse_qs(parsed.query)
            if not self._authorized(query):
                self._send(401, {"error": "unauthorized"})
                return
            route = parsed.path.rstrip("/") or "/"
            if route in ("/", "/health"):
                self._send(200, {"ok": True, "version": VERSION})
            elif route == "/api/state":
                self._send(200, daemon.snapshot())
            elif route == "/api/brightness":
                self._send(200, daemon.current())
            elif route == "/api/config":
                safe = dict(daemon.config)
                safe["token"] = "***" if safe.get("token") else None
                self._send(200, safe)
            else:
                self._send(404, {"error": "not found", "path": parsed.path})

        def do_POST(self):  # noqa: N802
            parsed = urlparse(self.path)
            query = parse_qs(parsed.query)
            if not self._authorized(query):
                self._send(401, {"error": "unauthorized"})
                return
            route = parsed.path.rstrip("/") or "/"
            body = self._body()
            if route == "/api/brightness":
                if "percent" in body:
                    self._send(200, daemon.set_brightness(float(body["percent"])))
                elif "raw" in body:
                    self._send(200, daemon.set_raw_brightness(int(body["raw"])))
                else:
                    self._send(400, {"error": "percent ou raw attendu"})
            elif route == "/api/dim":
                self._send(200, daemon.apply_dim())
            elif route == "/api/undim":
                self._send(200, daemon.apply_restore())
            elif route == "/api/config":
                self._send(200, daemon.update_config(body))
            else:
                self._send(404, {"error": "not found", "path": parsed.path})

    return Handler


if __name__ == "__main__":
    # Instance unique : un second demon ne doit pas se disputer le port HTTP.
    import fcntl
    _lock_path = str(STATE_DIR / "pidimd.lock")
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    _lock = open(_lock_path, "w")
    try:
        fcntl.flock(_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print("pidimd est deja en cours d'execution (verrou %s)" % _lock_path, file=sys.stderr)
        sys.exit(1)
    _lock.write("%d\n" % os.getpid())
    _lock.flush()
    Daemon().run()
