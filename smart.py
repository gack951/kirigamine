"""Read and control Kirigamine adapters through their local /smart endpoint."""

import base64
import http.client
import secrets
import time
from dataclasses import dataclass
from xml.etree import ElementTree

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes


TEMPERATURE_MODES = {0x01, 0x09, 0x03, 0x0B, 0x08, 0x1B, 0x19}
DRY_MODES = {0x00, 0x02, 0x0A, 0x0C}
HUMIDITIES = (40, 50, 60, 70)
ADAPTER_KEY = b"unregistered".ljust(16, b"\0")


@dataclass(frozen=True)
class State:
    connect: str
    power: int
    mode: int
    temp: float | None
    room: float | None
    outdoor: float | None
    humidity: int | None
    humidity_supported: bool
    standby: bool
    special: bool
    drying: bool = False


def temperature(value):
    try:
        value = float(value)
    except (TypeError, ValueError, OverflowError):
        value = -1
    if not 16 <= value <= 31 or not (value * 2).is_integer():
        raise ValueError("設定温度は16〜31℃の0.5℃刻みで指定してください")
    return value


def exchange(host, xml):
    plaintext = xml.encode()
    iv = secrets.token_bytes(16)
    encryptor = Cipher(algorithms.AES(ADAPTER_KEY), modes.CBC(iv)).encryptor()
    ciphertext = encryptor.update(plaintext + b"\0" * (-len(plaintext) % 16)) + encryptor.finalize()
    payload = b'<?xml version="1.0" encoding="UTF-8"?><ESV>' + base64.b64encode(iv + ciphertext) + b"</ESV>"
    connection = http.client.HTTPConnection(host, 80, timeout=1.5)
    try:
        connection.request("POST", "/smart", payload, {"Content-Type": "text/plain;chrset=UTF-8"})
        response = connection.getresponse()
        if response.status != 200:
            raise ValueError(f"/smart が HTTP {response.status} を返しました")
        data = response.read(32769)
    except (OSError, http.client.HTTPException) as error:
        raise OSError("/smart から応答がありません") from error
    finally:
        connection.close()

    try:
        if len(data) > 32768:
            raise ValueError
        root = ElementTree.fromstring(data)
        if root.tag == "ESV":
            wrapped = base64.b64decode((root.text or "").strip(), validate=True)
            if len(wrapped) < 32 or len(wrapped) % 16:
                raise ValueError
            decryptor = Cipher(algorithms.AES(ADAPTER_KEY), modes.CBC(wrapped[:16])).decryptor()
            plaintext = decryptor.update(wrapped[16:]) + decryptor.finalize()
            root = ElementTree.fromstring(plaintext.rstrip(b"\0").removesuffix(b"\x80"))
    except (ValueError, ElementTree.ParseError) as error:
        raise ValueError("/smart の応答を読み取れません") from error
    if root.tag != "LSV" or root.findtext("STATUS") != "NORMAL":
        raise ValueError("/smart が要求を拒否しました")
    return root


def read_status(host, device_id):
    root = exchange(host, "<CSV></CSV>")
    mac = root.findtext("MAC", "").replace(":", "").lower()
    if mac != (device_id[6:9] + device_id[11:14]).hex():
        raise ValueError("/smart の機器識別番号が一致しません")
    connect = root.findtext("CONNECT")
    if connect not in {"ON", "OFF"}:
        raise ValueError("/smart の接続設定を確認できません")

    frames = {}
    for value in root.findall("./CODE/VALUE") + root.findall("./PROFILECODE/VALUE"):
        raw = bytes.fromhex(value.text or "")
        if len(raw) == 22 and raw[0] == 0xFC and sum(raw[1:]) % 256 == 0:
            frames[raw[5]] = raw
    if 0x02 not in frames:
        raise ValueError("/smart の運転状態を確認できません")

    operation = frames[0x02]
    sensors = frames.get(0x03, bytes(22))
    features = frames.get(0xCD, bytes(22))[12]
    flags = frames.get(0x09, bytes(22))
    # This bit cleared when the bedroom's post-stop drying cycle finished.
    cleaning = frames.get(0x63, bytes(22))
    mode = operation[9]
    target = (operation[16] - 128) / 2
    room = sensors[12] if features & 0x10 else sensors[11]
    humidity = operation[17]
    return State(
        connect, operation[8], mode,
        target if mode in TEMPERATURE_MODES and 16 <= target <= 31 else None,
        (room - 128) / 2 if 16 <= room < 255 else None,
        (sensors[10] - 128) / 2 if 16 <= sensors[10] < 255 else None,
        humidity if mode in DRY_MODES and humidity in HUMIDITIES else None,
        bool(features & 1),
        bool(flags[8] & 0x08),
        bool(flags[10] & 0x04),
        drying=bool(cleaning[15] & 0x01),
    )


def command(service, kind, fields):
    data = bytes((service, 0x01, 0x30, 0x10, kind, *fields)).ljust(20, b"\0")
    return "<VALUE>" + (b"\xfc" + data + bytes([-sum(data) & 0xFF])).hex() + "</VALUE>"


def validate(state, changes, mode=None):
    if "temp" in changes and (mode in (0x44, 0x45) or (mode is None and state.mode not in TEMPERATURE_MODES)):
        raise ValueError("設定温度は暖房・冷房・自動で変更できます")
    dry = mode == 0x44 if mode is not None else state.mode in DRY_MODES
    if "humidity" in changes and (not state.humidity_supported or not dry):
        raise ValueError("設定湿度を変更するには除湿モードを選んでください")


def apply_settings(host, device_id, state, changes):
    validate(state, changes)
    changes = {key: value for key, value in changes.items() if getattr(state, key) != value}
    if not changes:
        return state

    commands = []
    if "temp" in changes:
        target = changes["temp"]
        encoded = (31 - int(target)) | (0x10 if target % 1 else 0)
        fields = [0x04, 0, state.power, state.mode, encoded, *[0] * 8, int(128 + 2 * target), 0x41]
        commands.append(command(0x41, 0x01, fields))
    if "humidity" in changes:
        commands.append(command(0x41, 0x08, [0x04, 0, 0, changes["humidity"]]))
    exchange(host, f"<CSV><CONNECT>{state.connect}</CONNECT><CODE>{''.join(commands)}</CODE></CSV>")

    deadline = time.monotonic() + 13
    while time.monotonic() < deadline:
        try:
            current = read_status(host, device_id)
        except OSError:
            time.sleep(0.4)
            continue
        if (current.power, current.mode) != (state.power, state.mode):
            raise ValueError("運転状態が変わりました。設定を再確認してください")
        if all(getattr(current, key) == value for key, value in changes.items()):
            return current
        time.sleep(0.4)
    raise ValueError("/smart の変更を確認できません。状態を再確認してください")
