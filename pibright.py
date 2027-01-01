#!/usr/bin/env python3
"""
pibright — pilotage de la luminosité / de l'extinction automatique du Raspberry Pi.

Client de l'API `pidimd` (localhost:8765). Si le démon n'est pas lancé,
les commandes get/set/dim/undim agissent directement sur le backlight.

Exemples :
  pibright status                état complet (luminosité, minuterie, état d'extinction)
  pibright get                   luminosité courante
  pibright set 40                règle la luminosité à 40 %
  pibright dim                   éteint immédiatement (mode veille)
  pibright undim                 rallume immédiatement
  pibright timeout 600           délai d'inactivité avant extinction (secondes)
  pibright dim-level 10          luminosité cible pendant la veille (%)
  pibright active-level 100      luminosité appliquée au réveil (%)
  pibright enable | disable      active / désactive l'extinction automatique
  pibright api /api/state        appel API brut
"""
from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

HOME = Path(__file__).resolve().parent
CONFIG_DIR = Path.home() / ".config" / "pidimd"
CONFIG_PATH = CONFIG_DIR / "config.json"
STATE_DIR = Path.home() / ".local" / "state" / "pidimd"
STATE_PATH = STATE_DIR / "state.json"


def config() -> dict:
    cfg = {"host": "127.0.0.1", "port": 8765, "token": None}
    try:
        cfg.update(json.loads(CONFIG_PATH.read_text()))
    except Exception:
        pass
    return cfg


def api(path: str, method: str = "GET", payload: dict | None = None) -> dict:
    cfg = config()
    url = f"http://{cfg['host']}:{cfg['port']}{path}"
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    if cfg.get("token"):
        req.add_header("X-Token", cfg["token"])
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        try:
            return json.loads(exc.read().decode())
        except Exception:
            return {"error": f"HTTP {exc.code}"}
    except Exception as exc:
        return {"error": f"démon injoignable ({exc})", "offline": True}


# ------------------------------------------------------------------ mode direct
def direct_backlight():
    import glob
    import os
    cfg = config()
    cands = []
    if cfg.get("device"):
        cands.append(f"/sys/class/backlight/{cfg['device']}")
    cands += sorted(glob.glob("/sys/class/backlight/*"))
    for dev in cands:
        b = os.path.join(dev, "brightness")
        if os.path.exists(b):
            try:
                mx = int(open(os.path.join(dev, "max_brightness")).read().strip())
            except Exception:
                mx = 255
            if mx > 1:
                return b, mx
    return None, 0


def direct_get() -> dict:
    path, mx = direct_backlight()
    if not path:
        return {"error": "aucun backlight"}
    raw = int(open(path).read().strip())
    return {"raw": raw, "max": mx, "percent": round(100.0 * raw / mx, 1)}


def direct_set(pct: float) -> dict:
    path, mx = direct_backlight()
    if not path:
        return {"error": "aucun backlight"}
    raw = int(round(mx * max(0.0, min(100.0, pct)) / 100.0))
    try:
        with open(path, "w") as fh:
            fh.write(str(raw))
    except Exception as exc:
        return {"error": str(exc)}
    return {"raw": raw, "max": mx, "percent": round(100.0 * raw / mx, 1)}


def state_file() -> dict:
    try:
        return json.loads(STATE_PATH.read_text())
    except Exception:
        return {}


def direct_dim(level: float) -> dict:
    st = state_file()
    cur = direct_get()
    if not st.get("dimmed"):
        st["baseline"] = cur.get("percent")
        st["dimmed"] = True
    out = direct_set(level)
    st.update(out)
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    STATE_PATH.write_text(json.dumps(st, indent=2) + "\n")
    return st


def direct_undim() -> dict:
    st = state_file()
    out = direct_set(config().get("active_level", 100))
    st.update(out)
    st["dimmed"] = False
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    STATE_PATH.write_text(json.dumps(st, indent=2) + "\n")
    return st


# ------------------------------------------------------------------ affichage
def fmt_brightness(b: dict) -> str:
    if not b or b.get("percent") is None:
        return "inconnue"
    return f"{b['percent']}% (brut {b.get('raw')}/{b.get('max')})"


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__)
        return 0
    cmd, args = argv[0], argv[1:]

    if cmd in ("-h", "--help", "help"):
        print(__doc__)
        return 0

    if cmd == "api":
        path = args[0] if args else "/api/state"
        method = "POST" if len(args) > 1 else "GET"
        payload = json.loads(args[2]) if len(args) > 2 else None
        print(json.dumps(api(path, method, payload), indent=2))
        return 0

    if cmd == "status":
        res = api("/api/state")
        if res.get("offline"):
            res = {"note": "démon pidimd non lancé (mode direct)", "brightness": direct_get(),
                   "state": state_file()}
        b = res.get("brightness", {})
        print(f"luminosité      : {fmt_brightness(b)}")
        if "timeout" in res:
            print(f"délai veille    : {res.get('timeout')} s")
            print(f"niveau veille   : {res.get('dim_level')} %")
            print(f"niveau actif    : {res.get('active_level')} %")
            print(f"veille active   : {'oui' if res.get('enabled') else 'non'}")
            print(f"actuellement    : {'en veille' if res.get('dimmed') else 'actif'}")
            print(f"API             : http://{config()['host']}:{config()['port']}")
        else:
            print(f"état            : {res.get('state')}")
        return 0

    if cmd == "get":
        res = api("/api/brightness")
        if res.get("offline"):
            res = direct_get()
        if "error" in res:
            print(res["error"], file=sys.stderr)
            return 1
        print(fmt_brightness(res))
        return 0

    if cmd == "set":
        if not args:
            print("usage: pibright set <0-100>", file=sys.stderr)
            return 2
        pct = float(args[0])
        res = api("/api/brightness", "POST", {"percent": pct})
        if res.get("offline"):
            res = direct_set(pct)
        if "error" in res:
            print(res["error"], file=sys.stderr)
            return 1
        print(fmt_brightness(res.get("brightness", res)))
        return 0

    if cmd == "dim":
        res = api("/api/dim", "POST", {})
        direct = bool(res.get("offline"))
        if res.get("offline"):
            level = config().get("dim_level", 15)
            res = direct_dim(level)
        if "error" in res:
            print(res["error"], file=sys.stderr)
            return 1
        if direct:
            print(f"veille activée manuellement — luminosité {res.get('percent')}%")
            return 0
        print(f"veille activée — luminosité {fmt_brightness(res.get('brightness', {}))}")
        return 0

    if cmd in ("undim", "wake", "restore"):
        res = api("/api/undim", "POST", {})
        direct = bool(res.get("offline"))
        if res.get("offline"):
            res = direct_undim()
        if "error" in res:
            print(res["error"], file=sys.stderr)
            return 1
        if direct:
            print(f"veille levée — luminosité {res.get('percent')}%")
            return 0
        print(f"veille levée — luminosité {fmt_brightness(res.get('brightness', {}))}")
        return 0

    if cmd == "timeout":
        if not args:
            print("usage: pibright timeout <secondes>", file=sys.stderr)
            return 2
        res = api("/api/config", "POST", {"timeout": int(args[0])})
        if res.get("offline"):
            print("démon pidimd non lancé : redémarrage requis après modification", file=sys.stderr)
            return 1
        print(f"délai de veille : {res.get('timeout')} s")
        return 0

    if cmd in ("dim-level", "dim_level"):
        if not args:
            print("usage: pibright dim-level <0-100>", file=sys.stderr)
            return 2
        res = api("/api/config", "POST", {"dim_level": int(args[0])})
        if res.get("offline"):
            print("démon pidimd non lancé", file=sys.stderr)
            return 1
        print(f"niveau de veille : {res.get('dim_level')} %")
        return 0

    if cmd in ("active-level", "active_level"):
        if not args:
            print("usage: pibright active-level <0-100>", file=sys.stderr)
            return 2
        res = api("/api/config", "POST", {"active_level": int(args[0])})
        if res.get("offline"):
            print("démon pidimd non lancé", file=sys.stderr)
            return 1
        print(f"niveau actif : {res.get('active_level')} %")
        return 0

    if cmd in ("enable", "disable"):
        res = api("/api/config", "POST", {"enabled": cmd == "enable"})
        if res.get("offline"):
            print("démon pidimd non lancé", file=sys.stderr)
            return 1
        print(f"veille automatique : {'activée' if res.get('enabled') else 'désactivée'}")
        return 0

    print(f"commande inconnue : {cmd}\n", file=sys.stderr)
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
