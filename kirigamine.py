"""Read and control the three Kirigamine units over ECHONET Lite and /smart."""

import argparse
import json
from pathlib import Path
import secrets
import socket
import sys
import time

import smart


try:
    CONFIG = json.loads(Path(__file__).with_name(".kirigamine.json").read_text(encoding="utf-8"))
except FileNotFoundError:
    CONFIG = {}
DEVICES = {ip: bytes.fromhex(device_id) for ip, device_id in CONFIG.get("devices", {}).items()}
PORT = 3610
CONTROLLER = bytes.fromhex("05ff01")
AIR_CONDITIONER = bytes.fromhex("013001")
POWER = {"on": 0x30, "off": 0x31}
MODES = {"auto": 0x41, "cool": 0x42, "heat": 0x43, "dry": 0x44, "fan": 0x45}
MODE_LABELS = {0x40: "その他", 0x41: "自動", 0x42: "冷房", 0x43: "暖房", 0x44: "除湿", 0x45: "送風"}
FANS = {"auto": 0x41, **{str(level): 0x30 + level for level in range(1, 9)}}
GET, SET = 0x62, 0x61
STATUS_FIELDS = (0x83, 0x80, 0xB0, 0xBB, 0xBE, 0xA0)
SMART_MODES = {
    MODES["auto"]: {0x08, 0x1B, 0x19},
    MODES["cool"]: {0x03, 0x0B},
    MODES["heat"]: {0x01, 0x09},
    MODES["dry"]: smart.DRY_MODES,
    MODES["fan"]: {0x07},
}


def decode_properties(data):
    count = data[11]
    pos = 12
    values = {}
    for _ in range(count):
        if pos + 2 > len(data):
            raise ValueError("ECHONET Liteの応答が途中で切れています")
        prop, size = data[pos:pos + 2]
        pos += 2
        if pos + size > len(data) or prop in values:
            raise ValueError("ECHONET Liteの応答に不正な項目があります")
        values[prop] = data[pos:pos + size]
        pos += size
    if pos != len(data):
        raise ValueError("ECHONET Liteの応答長が一致しません")
    return values


def exchange(sock, host, service, properties):
    header = b"\x10\x81" + secrets.token_bytes(2)
    payload = b"".join(bytes([prop, len(value)]) + value for prop, value in properties.items())
    request = header + CONTROLLER + AIR_CONDITIONER + bytes([service, len(properties)]) + payload
    sock.sendto(request, (host, PORT))
    deadline = time.monotonic() + 1.5
    response_header = header + AIR_CONDITIONER + CONTROLLER
    while (remaining := deadline - time.monotonic()) > 0:
        sock.settimeout(remaining)
        data, (peer, _) = sock.recvfrom(2048)
        if peer != host or len(data) < 12 or data[:10] != response_header:
            continue
        response = data[10]
        if response == (service | 0x10) or (service == GET and response == 0x52):
            return decode_properties(data)
        if service == SET and response == 0x51:
            raise ValueError("機器が変更要求を一部または全部拒否しました。状態を再確認してください")
    raise TimeoutError("応答がありません")


def read_status(sock, host, fields=STATUS_FIELDS):
    values = {}
    fields = [prop for prop in dict.fromkeys(fields) if prop != 0x83]
    # The installed adapters return up to ten properties per request.
    for offset in range(0, len(fields), 9):
        requested = dict.fromkeys((0x83, *fields[offset:offset + 9]), b"")
        reply = exchange(sock, host, GET, requested)
        if reply.get(0x83) != DEVICES[host]:
            raise ValueError("登録した機器の識別番号と一致しません")
        values.update(reply)
    return values


def apply_settings(sock, host, changes):
    fields = (*STATUS_FIELDS, *changes)
    values = read_status(sock, host, fields)
    if all(values.get(prop) == value for prop, value in changes.items()):
        return values

    changes = {prop: value for prop, value in changes.items() if values.get(prop) != value}

    try:
        acknowledged = exchange(sock, host, SET, changes)
        if acknowledged != dict.fromkeys(changes, b""):
            raise ValueError("変更要求への応答項目が一致しません")
        for attempt in range(6):
            if attempt:
                time.sleep(0.25)
            values = read_status(sock, host, fields)
            if all(values.get(prop) == value for prop, value in changes.items()):
                return values
    except TimeoutError as error:
        raise ValueError("変更要求の反映を確認できません。状態を再確認してください") from error

    raise ValueError(f"変更要求の反映を確認できません。読み取った状態は {format_status(values)} です")


def apply_controls(sock, host, changes, smart_changes):
    if not smart_changes:
        apply_settings(sock, host, changes)
        return None

    device_id = DEVICES[host]
    state = smart.read_status(host, device_id)
    mode = changes[0xB0][0] if 0xB0 in changes else None
    power = changes.get(0x80)
    smart.validate(state, smart_changes, mode)
    if changes:
        apply_settings(sock, host, changes)
        # The adapter can report the new mode over ECHONET before /smart catches up.
        for _ in range(8):
            state = smart.read_status(host, device_id)
            mode_matches = mode is None or state.mode in SMART_MODES[mode]
            power_matches = power is None or (state.power in (1, 2)) == (power == b"\x30")
            if mode_matches and power_matches:
                break
            time.sleep(0.4)
        else:
            raise ValueError("/smart で運転状態の変更を確認できません")
    return smart.apply_settings(host, device_id, state, smart_changes)


def format_status(values, state=None):
    def single(prop):
        raw = values.get(prop, b"")
        return raw[0] if len(raw) == 1 else -1

    def sensor(prop, smart_value):
        if smart_value is not None:
            return f"{smart_value:g}℃"
        value = single(prop)
        if value in (-1, 0x7E, 0x7F, 0x80):
            return "取得不可"
        return f"{value - 256 if value >= 0x81 else value}℃"

    power = {0x30: "運転中", 0x31: "停止"}.get(single(0x80), "電源不明")
    mode = MODE_LABELS.get(single(0xB0), "モード不明")
    target = f"{state.temp:g}℃" if state and state.temp is not None else "取得不可"
    fan_levels = {value: key for key, value in FANS.items()}
    fan_levels[0x41] = "自動"
    fan = fan_levels.get(single(0xA0), "取得不可")
    room = sensor(0xBB, state.room if state else None)
    outdoor = sensor(0xBE, state.outdoor if state else None)
    humidity = f" / 設定湿度 {state.humidity}%" if state and state.humidity is not None else ""
    return f"{power} / {mode} / 設定 {target} / 室温 {room} / 外気 {outdoor} / 風量 {fan}{humidity}"


def main():
    parser = argparse.ArgumentParser(description="LAN内の霧ヶ峰3台を確認・操作")
    commands = parser.add_subparsers(dest="command", required=True)
    status = commands.add_parser("status", help="現在の状態を表示")
    status.add_argument("ip", nargs="?", choices=DEVICES)
    settings = commands.add_parser("set", help="1台の運転設定を変更")
    settings.add_argument("ip", choices=DEVICES)
    settings.add_argument("--power", choices=POWER)
    settings.add_argument("--mode", choices=MODES)
    settings.add_argument("--temp", metavar="[16–31]", help="設定温度（0.5℃刻み）")
    settings.add_argument("--humidity", type=int, choices=smart.HUMIDITIES, help="除湿の設定湿度（%%）")
    settings.add_argument("--fan", choices=FANS)
    args = parser.parse_args()
    if not DEVICES:
        parser.exit(1, ".kirigamine.json に機器を設定してください\n")

    changes, smart_changes = {}, {}
    if args.command == "set":
        requested = {0x80: POWER.get(args.power), 0xB0: MODES.get(args.mode), 0xA0: FANS.get(args.fan)}
        changes = {prop: bytes([value]) for prop, value in requested.items() if value is not None}
        if args.temp is not None:
            try:
                smart_changes["temp"] = smart.temperature(args.temp)
            except ValueError as error:
                settings.error(str(error))
        if args.humidity is not None:
            smart_changes["humidity"] = args.humidity
        if not changes and not smart_changes:
            settings.error("--power / --mode / --temp / --humidity / --fan のいずれかを指定してください")

    failed = False
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.bind(("", PORT))
            for host in [args.ip] if args.ip else DEVICES:
                try:
                    state = apply_controls(sock, host, changes, smart_changes) if args.command == "set" else None
                    try:
                        state = state or smart.read_status(host, DEVICES[host])
                    except (OSError, ValueError) as error:
                        print(host, error, file=sys.stderr)
                    print(host, format_status(read_status(sock, host), state))
                except (OSError, ValueError) as error:
                    print(host, error, file=sys.stderr)
                    failed = True
    except OSError as error:
        parser.exit(1, f"UDP {PORT}を開けません。{error}\n")
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
