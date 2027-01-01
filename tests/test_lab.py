import csv
import io
import socket
import struct
import threading
import unittest

from lab import Lab, register_csv
from server import TCP, Modbus, reply


class LabTests(unittest.TestCase):
    def setUp(self):
        self.t = 0
        self.lab = Lab(lambda: self.t)

    def test_map(self):
        mapped = list(csv.DictReader(io.StringIO(register_csv())))
        self.assertEqual(list(range(48)), [int(x["address"]) for x in mapped])
        self.assertEqual(mapped[2]["type"], "int16")
        self.assertEqual(mapped[-1]["name"], "temperature_16")

    def test_pack_consistency(self):
        for i in range(100):
            self.t = i
            r = self.lab.snapshot()["regs"]
            self.assertEqual(len(r), 48)
            self.assertEqual(sum(r[16:32]), r[1])
            self.assertEqual(r[3], r[15 + r[14]])
            self.assertEqual(r[4], r[15 + r[15]])
            self.assertEqual(max(r[32:]), r[6])
            self.assertEqual(r[4] - r[3], r[5])
            self.assertTrue(all(0 <= v <= 65535 for v in r))

    def test_signed_current(self):
        self.t = 66
        self.assertEqual(self.lab.snapshot()["regs"][2], 65536 - 100)

    def test_all_48(self):
        self.lab.command("sweep", "all", dwell=1)
        for i in range(48):
            self.t = i + .125
            cell = i % 16
            group = i // 16
            r = self.lab.snapshot((0, 48))
            self.assertEqual(r[7], cell + 1)
            self.assertEqual(r[11], i + 1)
            self.assertEqual(r[8:11], [1 << cell if j == group else 0 for j in range(3)])
            self.assertEqual(r[(32 if group == 2 else 16) + cell], [3750, 2600, 650][group])
        self.t = 48
        final = self.lab.snapshot()
        self.assertEqual(final["state"], "done")
        self.assertEqual(final["regs"][7:12], [0]*5)
        self.assertTrue(all(x["first_ms"] == 125 for x in final["rows"]))
        self.assertEqual(self.lab.report().count(",read"), 48)

    def test_adjacent_address_does_not_count(self):
        self.lab.command("sweep", "low", dwell=2)
        self.lab.snapshot((0, 9))
        self.lab.snapshot((10, 4))
        self.lab.snapshot()
        self.t = 2
        self.lab.snapshot((9, 1))
        self.t = 32
        report = list(csv.DictReader(io.StringIO(self.lab.report())))
        self.assertEqual(report[0]["status"], "missed")
        self.assertEqual(report[1]["status"], "read")
        self.assertEqual(report[1]["first_ms"], "0")
        self.assertEqual(len(report), 16)

    def test_manual_stop(self):
        self.lab.command("manual", "hot", cell=16)
        self.t = 3600
        self.assertEqual(self.lab.snapshot((10, 1)), [32768])
        with self.assertRaises(ValueError):
            self.lab.command("sweep")
        self.lab.command("stop")
        self.assertEqual(self.lab.snapshot((7, 4)), [0]*4)
        self.assertIn("interrupted", self.lab.report())
        self.lab.command("sweep")
        self.assertEqual(self.lab.snapshot()["regs"][12], 2)

    def test_invalid_args(self):
        for kwargs in (dict(cell=17), dict(cell=0), dict(cell=True), dict(kind="all"),
                       dict(kind="bad"), dict(dwell=0)):
            with self.assertRaises(ValueError):
                self.lab.command("manual", **kwargs)

    def test_read_only(self):
        for request, expected in [("0600080001","8601"), ("0300000000","8303"),
                                  ("04002f0002","8402"), ("03","8303")]:
            self.assertEqual(reply(self.lab, bytes.fromhex(request)).hex(), expected)
        self.assertFalse(self.lab.reads)

    def test_tcp_stream(self):
        self.lab.command("manual", "high", cell=16)
        with TCP(("127.0.0.1", 0), Modbus) as server:
            server.lab, server.unit = self.lab, 1
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with socket.create_connection(server.server_address, timeout=2) as client:
                    p1 = struct.pack(">HHHBBHH", 42, 0, 6, 1, 3, 8, 1)
                    p2 = struct.pack(">HHHBBHH", 43, 0, 6, 1, 4, 8, 1)
                    client.sendall(p1[:4])
                    client.sendall(p1[4:] + p2)
                    with client.makefile("rb") as stream:
                        self.assertEqual(stream.read(22).hex(),
                                         "002a000000050103028000002b000000050104028000")
            finally:
                server.shutdown()
                thread.join()


if __name__ == "__main__":
    unittest.main()
