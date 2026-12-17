import unittest
from unittest.mock import Mock, patch

import kirigamine


class KirigamineTest(unittest.TestCase):
    def setUp(self):
        self.host = "192.0.2.31"
        self.device_id = bytes.fromhex("fe0000060105020000fffe000001013001")
        self.enterContext(patch.object(kirigamine, "DEVICES", {self.host: self.device_id}))

    def test_write_uses_device_identity_and_reads_back_setting(self):
        host = self.host
        transaction = bytes.fromhex("1081abcd")
        response = transaction + bytes.fromhex("01300105ff01")
        status = response + bytes.fromhex("72028311") + self.device_id + bytes.fromhex("b301")
        acknowledgement = response + bytes.fromhex("7101b300")
        sock = Mock()
        sock.recvfrom.side_effect = [
            (status + b"\x11", (host, 49153)),
            (acknowledgement, (host, 49153)),
            (status + b"\x16", (host, 49153)),
        ]

        with patch("kirigamine.secrets.token_bytes", return_value=transaction[2:]):
            values = kirigamine.apply_settings(sock, host, {0xB3: b"\x16"})

        packets = [call.args[0] for call in sock.sendto.call_args_list]
        self.assertEqual([packet[10] for packet in packets], [0x62, 0x61, 0x62])
        self.assertEqual(packets[1], transaction + bytes.fromhex("05ff010130016101b30116"))
        self.assertEqual(values[0xB3], b"\x16")

    def test_identity_mismatch_blocks_write(self):
        sock = Mock()
        with patch("kirigamine.exchange", return_value={0x83: b"\x00"}) as exchange:
            with self.assertRaises(ValueError):
                kirigamine.apply_settings(sock, self.host, {0x80: b"\x30"})
        exchange.assert_called_once()
        self.assertEqual(exchange.call_args.args[2], kirigamine.GET)


if __name__ == "__main__":
    unittest.main()
