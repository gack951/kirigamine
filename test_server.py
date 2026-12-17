import http.client
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import patch

import server


class WebTest(unittest.TestCase):
    def test_names_and_controls_use_the_same_origin(self):
        device_host = "192.0.2.31"
        device_id = bytes.fromhex("fe0000060105020000fffe000001013001")
        with TemporaryDirectory() as directory, server.ThreadingHTTPServer(
            ("127.0.0.1", 0), server.Handler,
        ) as httpd:
            port = httpd.server_port
            host = f"127.0.0.1:{port}"
            thread = Thread(target=httpd.serve_forever, daemon=True)
            thread.start()
            self.addCleanup(thread.join, 2)
            try:
                with (
                    patch.object(server, "WEB_PORT", port),
                    patch.object(server, "HOSTS", {host}),
                    patch.object(server, "UNITS", {"31": device_host}),
                    patch.object(server.ac, "DEVICES", {device_host: device_id}),
                    patch.object(server, "NAMES", Path(directory) / "names.json"),
                    patch.object(server, "socket"),
                    patch.object(server.ac, "read_status", return_value={0xB3: b"\x12"}),
                    patch.object(server.ac, "apply_settings") as apply,
                    patch.object(server.smart, "read_status") as smart_status,
                    patch.object(server.smart, "apply_settings") as smart_apply,
                ):
                    before = server.smart.State("ON", 1, 9, 18, 19.5, 8.5, None, True, False, False)
                    after = server.smart.State("ON", 1, 9, 18.5, 19.5, 8.5, None, True, False, False)
                    smart_status.return_value = before
                    smart_apply.return_value = after
                    client = http.client.HTTPConnection(host, timeout=2)
                    self.addCleanup(client.close)

                    def post(path, payload, origin=f"http://{host}"):
                        client.request("POST", path, json.dumps(payload),
                                       {"Content-Type": "application/json", "Origin": origin})
                        response = client.getresponse()
                        return response.status, json.loads(response.read())

                    path = "/api/units/31/settings"
                    status, _ = post(path, {"power": "off"}, origin="https://example.net")
                    self.assertEqual(status, 403)
                    status, _ = post(path, {"temp": "99"})
                    self.assertEqual(status, 400)
                    status, _ = post(path, {"temp": "18.25"})
                    self.assertEqual(status, 400)
                    status, _ = post(path, {"temp": "18.5", "mode": "dry"})
                    self.assertEqual(status, 502)
                    apply.assert_not_called()
                    smart_apply.assert_not_called()

                    self.assertEqual(post("/api/units/31/name", {"name": "リビング"}),
                                     (200, {"name": "リビング"}))
                    status, reply = post(path, {"temp": "18.5", "mode": "heat", "power": "on"})
                    self.assertEqual(status, 200)
                    self.assertEqual(reply["unit"]["name"], "リビング")
                    self.assertEqual(reply["unit"]["target"], 18.5)
                    self.assertEqual(reply["unit"]["settings"]["temp"], "18.5")
                    self.assertEqual(reply["unit"]["room"], 19.5)
                    self.assertEqual(apply.call_args.args[1:],
                                     (device_host, {0xB0: b"\x43", 0x80: b"\x30"}))
                    smart_apply.assert_called_once_with(device_host, device_id, before, {"temp": 18.5})

                    smart_status.side_effect = OSError
                    client.request("GET", "/api/units")
                    response = client.getresponse()
                    units = json.loads(response.read())["units"]
                    self.assertFalse(units[0]["smartAvailable"])
                    self.assertIsNone(units[0]["target"])
                    self.assertFalse(units[0]["offline"])
            finally:
                httpd.shutdown()
