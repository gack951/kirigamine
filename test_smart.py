import unittest
from dataclasses import replace
from unittest.mock import patch
from xml.etree import ElementTree

import smart


class SmartTest(unittest.TestCase):
    host = "192.0.2.31"
    device = bytes.fromhex("fe0000060105020000fffe000001013001")

    def test_reads_fractional_values_and_checks_adapter_identity(self):
        reply = ElementTree.fromstring("""
          <LSV><MAC>02:00:00:00:00:01</MAC><CONNECT>ON</CONNECT><CODE>
            <VALUE>fc6201301002000001091e0001000083a332000001d9</VALUE>
            <VALUE>fc62013010030000092d90a7a8fe42000413c100002d</VALUE>
          </CODE><PROFILECODE>
            <VALUE>fc7b013010cda0bea0bea0be1fd1039614c0400300bd</VALUE>
          </PROFILECODE></LSV>
        """)
        with patch.object(smart, "exchange", return_value=reply):
            state = smart.read_status(self.host, self.device)
            with self.assertRaisesRegex(ValueError, "識別番号"):
                smart.read_status(self.host, bytes(17))
        self.assertEqual((state.temp, state.room, state.outdoor), (17.5, 20, 8))
        self.assertTrue(state.humidity_supported)
        self.assertFalse(state.drying)

    def test_reads_internal_drying_while_power_is_off(self):
        reply = ElementTree.fromstring("""
          <LSV><MAC>02:00:00:00:00:01</MAC><CONNECT>ON</CONNECT><CODE>
            <VALUE>fc6201301002000000090e0001000083a228000001f5</VALUE>
            <VALUE>fc620130106300000002000000ff000100000000fff9</VALUE>
          </CODE></LSV>
        """)
        with patch.object(smart, "exchange", return_value=reply):
            state = smart.read_status(self.host, self.device)
            self.assertEqual(state.power, 0)
            self.assertTrue(state.drying)
            reply.find("./CODE/VALUE[2]").text = "fc620130106300000002000000ff000000000000fffa"
            self.assertFalse(smart.read_status(self.host, self.device).drying)

    def test_temperature_and_humidity_set_only_the_requested_field(self):
        heat = smart.State("ON", 1, 9, 18, 19, 8, None, True, False, False)
        dry = replace(heat, mode=0x0A, temp=None, humidity=40)
        cases = (
            (heat, {"temp": 18.5}, replace(heat, temp=18.5), "fc4101301001040001091d0000000000000000a5416c"),
            (dry, {"humidity": 50}, replace(dry, humidity=50), "fc410130100804000032000000000000000000000040"),
        )
        for before, changes, after, frame in cases:
            with (
                self.subTest(changes=changes),
                patch.object(smart, "exchange") as exchange,
                patch.object(smart, "read_status", return_value=after) as read,
            ):
                state = smart.apply_settings(self.host, self.device, before, changes)
                self.assertEqual(state, after)
                exchange.assert_called_once_with(
                    self.host, f"<CSV><CONNECT>ON</CONNECT><CODE><VALUE>{frame}</VALUE></CODE></CSV>"
                )
                read.assert_called_once_with(self.host, self.device)
