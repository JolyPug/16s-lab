import importlib.util
import os
import select
import struct
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from lab import Lab
from rtu import RTU, crc16, gap_seconds, open_port
from server import reply


def frame(body):
    return body + crc16(body)


def request(unit=5, fc=3, start=8, count=3):
    return frame(struct.pack(">BBHH", unit, fc, start, count))


class FrameTests(unittest.TestCase):
    def setUp(self):
        self.lab = Lab()
        self.lab.command("manual", "hot", cell=16)
        self.port = Mock()
        self.port.write.side_effect = len
        self.rtu = RTU(self.port, 5, self.lab, reply)

    def test_wire_order(self):
        self.assertEqual(crc16(b"123456789"), b"\x37\x4b")
        self.assertEqual(request(1, 3, 0, 10).hex(), "01030000000ac5cd")

    def test_gaps(self):
        self.assertAlmostEqual(gap_seconds(9600, "N", 1), 35 / 9600)
        self.assertAlmostEqual(gap_seconds(9600, "E", 1), 38.5 / 9600)
        self.assertAlmostEqual(gap_seconds(9600, "N", 2), 38.5 / 9600)
        self.assertEqual(gap_seconds(115200, "O", 1), .00175)

    def test_reads(self):
        for fc in (3, 4):
            self.rtu.process(request(fc=fc))
            self.port.write.assert_called_with(frame(bytes([5, fc, 6, 0, 0, 0, 0, 128, 0])))
        self.assertEqual(self.rtu.stats["tx"], 2)
        self.assertEqual(self.lab.snapshot()["rows"][0]["hits"], 2)

    def test_silence(self):
        for packet in (request(0), request(6), request()[:-1] + b"\x00",
                       b"\x05\x03", b"\x05" * 257):
            self.rtu.process(packet)
        self.port.write.assert_not_called()
        self.assertEqual(self.rtu.stats["other"], 2)
        self.assertEqual(self.rtu.stats["malformed"], 2)
        self.assertEqual(self.rtu.stats["bad_crc"], 1)
        self.assertEqual(self.lab.reads, 0)

    def test_exceptions(self):
        for packet, expected in ((request(fc=6), "058601"), (request(start=47), "058302"),
                                 (request(count=0), "058303")):
            self.rtu.process(packet)
            self.port.write.assert_called_with(frame(bytes.fromhex(expected)))
        self.assertEqual(self.lab.reads, 0)

    def test_no_reply_to_echo(self):
        for body in ("0503020001", "058302"):
            self.rtu.process(frame(bytes.fromhex(body)))
        self.port.write.assert_not_called()
        self.assertEqual(self.lab.reads, 0)

    def test_disconnect(self):
        self.port.read.side_effect = OSError("Port removed")
        self.rtu.serve()
        self.assertEqual(self.rtu.stats["error"], "Port removed")
        self.assertEqual(self.lab.state, "stopped")
        self.assertIn("interrupted", self.lab.report())


@unittest.skipUnless(os.name == "posix" and importlib.util.find_spec("serial"),
                     "Needs POSIX pseudoterminals and pyserial")
class VirtualPortTests(unittest.TestCase):
    def test_round_trip(self):
        master, slave = os.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        args = SimpleNamespace(rtu=os.ttyname(slave), baud=9600, parity="N", stopbits=1)
        lab = Lab()
        lab.command("manual", "low", cell=3)
        with open_port(args) as port, RTU(port, 5, lab, reply) as rtu:
            os.write(master, request(4))
            self.assertFalse(select.select([master], [], [], .08)[0])
            os.write(master, bytes.fromhex("0503000800030000"))
            self.assertFalse(select.select([master], [], [], .08)[0])
            for fc in (3, 4):
                os.write(master, request(fc=fc))
                data = bytearray()
                deadline = time.monotonic() + 2
                while len(data) < 11:
                    timeout = max(0, deadline - time.monotonic())
                    self.assertTrue(select.select([master], [], [], timeout)[0])
                    data.extend(os.read(master, 11 - len(data)))
                self.assertEqual(data, frame(bytes([5, fc, 6, 0, 0, 0, 4, 0, 0])))
                time.sleep(.025)
        self.assertEqual(rtu.stats["rx"], 4)
        self.assertEqual(rtu.stats["tx"], 2)
        self.assertEqual(lab.reads, 2)
