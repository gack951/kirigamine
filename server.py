"""Serve the LAN controller on loopback for Tailscale Serve."""

import json
import os
import socket
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Lock

import kirigamine as ac
import smart

ROOT = Path(__file__).resolve().parent
NAMES = ROOT / ".names.json"
WEB_PORT = int(os.environ.get("KIRIGAMINE_PORT", "8789"))
HOSTS = {f"127.0.0.1:{WEB_PORT}"}
if tailscale_host := ac.CONFIG.get("tailscale_host"):
    HOSTS.add(tailscale_host)
UNITS = {ip.rsplit(".", 1)[1]: ip for ip in ac.DEVICES}
LOCK = Lock()
FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/favicon.png": ("favicon.png", "image/png"),
}
OPTIONS = {
    "mode": (0xB0, ac.MODES),
    "fan": (0xA0, ac.FANS),
    "eco": (0x8F, {"on": 0x41, "off": 0x42}),
    "direction": (0xA1, {"auto": 0x41, "manual": 0x42, "vertical": 0x43, "horizontal": 0x44}),
    "swing": (0xA3, {"off": 0x31, "vertical": 0x41, "horizontal": 0x42, "both": 0x43}),
    "vertical": (0xA4, {"up": 0x41, "upper": 0x44, "middle": 0x43, "lower": 0x45, "down": 0x42}),
    "horizontal": (0xA5, {"right": 0x51, "midright": 0x52, "middle": 0x54,
                          "midleft": 0x58, "left": 0x60, "both": 0x61, "spread": 0x6F}),
    "power": (0x80, ac.POWER),
}
WEB_FIELDS = (*ac.STATUS_FIELDS, 0x85, 0x88, *(prop for prop, _ in OPTIONS.values()))


def names():
    try:
        return json.loads(NAMES.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


def setting_changes(body):
    if not body or body.keys() - (OPTIONS.keys() | {"temp", "humidity"}):
        raise ValueError("変更する設定を指定してください")
    changes = {}
    for key, (prop, options) in OPTIONS.items():
        if key in body:
            value = body[key]
            if not isinstance(value, str) or value not in options:
                raise ValueError(f"設定値が無効です ({key})")
            changes[prop] = bytes([options[value]])
    smart_changes = {}
    if "temp" in body:
        smart_changes["temp"] = smart.temperature(body["temp"])
    if "humidity" in body:
        choices = {str(value): value for value in smart.HUMIDITIES}
        value = body["humidity"]
        if not isinstance(value, str) or value not in choices:
            raise ValueError("設定湿度は40〜70%の10%刻みで指定してください")
        smart_changes["humidity"] = choices[value]
    return changes, smart_changes


def unit_status(unit, values, state):
    def reading(prop, size=1):
        raw = values.get(prop, b"")
        return int.from_bytes(raw) if len(raw) == size else None

    def sensor(prop):
        value = reading(prop)
        if value in (None, 0x7E, 0x7F, 0x80):
            return None
        return value - 256 if value >= 0x81 else value

    mode = reading(0xB0)
    power = reading(0x80)
    if state:
        if mode is None:
            mode = next((code for code, modes in ac.SMART_MODES.items() if state.mode in modes), None)
        if power is None:
            power = {0: 0x31, 1: 0x30, 2: 0x30}.get(state.power)
    settings = {}
    for field, (prop, options) in OPTIONS.items():
        value = {0xB0: mode, 0x80: power}.get(prop, reading(prop))
        settings[field] = next((key for key, code in options.items() if code == value), None)

    target = state.temp if state else None
    humidity = state.humidity if state else None
    settings["temp"] = f"{target:g}" if target is not None else None
    settings["humidity"] = str(humidity) if humidity is not None else None
    energy = reading(0x85, 4)
    return {
        "id": unit, "ip": UNITS[unit], "name": names().get(unit, f"エアコン {unit}"),
        "settings": settings, "modeLabel": ac.MODE_LABELS.get(mode),
        "target": target, "humidity": humidity,
        "room": state.room if state and state.room is not None else sensor(0xBB),
        "outdoor": state.outdoor if state and state.outdoor is not None else sensor(0xBE),
        "smartAvailable": state is not None,
        "humiditySupported": bool(state and state.humidity_supported),
        "drying": bool(state and state.drying and power == 0x31),
        "standby": bool(state and state.standby), "special": bool(state and state.special),
        "offline": not values and state is None, "echonetAvailable": bool(values),
        "energy": energy / 1000 if energy is not None and energy <= 999999999 else None,
        "fault": {0x41: True, 0x42: False}.get(reading(0x88)),
    }


def get_unit(sock, unit, state=None):
    host = UNITS[unit]
    try:
        values = ac.read_status(sock, host, WEB_FIELDS)
    except (OSError, ValueError):
        values = {}
    if state is None:
        try:
            state = smart.read_status(host, ac.DEVICES[host])
        except (OSError, ValueError):
            pass
    return unit_status(unit, values, state)


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(5)
        super().setup()

    def send(self, status, data, content_type):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        self.end_headers()
        self.wfile.write(data)

    def json(self, data, status=200):
        self.send(status, json.dumps(data, ensure_ascii=False).encode(), "application/json; charset=utf-8")

    def do_GET(self):
        if self.headers.get("Host") not in HOSTS:
            self.json({"error": "このアドレスは使用できません"}, 403)
        elif self.path in FILES:
            name, content_type = FILES[self.path]
            self.send(200, (ROOT / "web" / name).read_bytes(), content_type)
        elif self.path == "/api/units":
            try:
                with LOCK, socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                    sock.bind(("", ac.PORT))
                    self.json({"units": [get_unit(sock, unit) for unit in UNITS]})
            except OSError:
                self.json({"error": "エアコンの通信を開始できませんでした"}, 503)
        else:
            self.json({"error": "ページが見つかりません"}, 404)

    def do_POST(self):
        host, origin = self.headers.get("Host"), self.headers.get("Origin")
        scheme = "http" if host == f"127.0.0.1:{WEB_PORT}" else "https"
        if host not in HOSTS or origin != f"{scheme}://{host}":
            self.json({"error": "同じページから操作してください"}, 403)
            return

        parts = self.path.split("/")
        if len(parts) != 5 or parts[:3] != ["", "api", "units"] or parts[3] not in UNITS:
            self.json({"error": "機器が見つかりません"}, 404)
            return
        unit, action = parts[3:]
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 1 <= size <= 1024 or self.headers.get_content_type() != "application/json":
                raise ValueError("JSONデータを確認してください")
            body = json.loads(self.rfile.read(size))
            if not isinstance(body, dict):
                raise ValueError("JSONデータを確認してください")

            if action == "name":
                name = body.get("name")
                if not isinstance(name, str) or len(name.strip()) > 30 or any(ord(c) < 32 for c in name):
                    raise ValueError("名前は30文字以内で入力してください")
                name = name.strip()
                with LOCK:
                    saved = names()
                    saved[unit] = name or f"エアコン {unit}"
                    temp = NAMES.with_suffix(".tmp")
                    temp.write_text(json.dumps(saved, ensure_ascii=False), encoding="utf-8")
                    temp.replace(NAMES)
                self.json({"name": saved[unit]})
            elif action == "settings":
                changes, smart_changes = setting_changes(body)
                with LOCK, socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                    sock.bind(("", ac.PORT))
                    try:
                        state = ac.apply_controls(sock, UNITS[unit], changes, smart_changes)
                    except (ValueError, OSError) as error:
                        self.json({"error": str(error) if isinstance(error, ValueError) else "機器から応答がありません",
                                   "unit": get_unit(sock, unit)}, 502)
                        return
                    self.json({"unit": get_unit(sock, unit, state)})
            else:
                self.json({"error": "操作が見つかりません"}, 404)
        except (ValueError, UnicodeError) as error:
            self.json({"error": str(error)}, 400)
        except OSError:
            self.json({"error": "操作を完了できませんでした"}, 503)


if __name__ == "__main__":
    if not UNITS:
        raise SystemExit(".kirigamine.json に機器を設定してください")
    with ThreadingHTTPServer(("127.0.0.1", WEB_PORT), Handler) as server:
        print(f"Listening at http://127.0.0.1:{WEB_PORT}", flush=True)
        server.serve_forever()
