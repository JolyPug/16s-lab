import csv
import io
import json
import struct
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from lab import Lab
from regmap import RegisterMap, default_profile, load_map, register_csv
from rtu import RTU, crc16
from server import Dashboard, reply


def example():
    profile = default_profile()
    profile["addresses"].update(high_mask=500, low_mask=65535, hot_mask=502)
    profile["constants"] = [
        dict(name="offset", address=501, type="int16", value=-123),
        dict(name="flags", address=8, type="uint16", value=65535)]
    return profile


def read(lab, addr, count=1, fc=3):
    return reply(lab, struct.pack(">BHH", fc, addr, count))


class MappingTests(unittest.TestCase):
    def setUp(self):
        self.t = 0
        self.lab = Lab(lambda: self.t, RegisterMap(example()))

    def test_remapped_hits_and_history(self):
        self.lab.command("sweep", "high", dwell=1)
        self.assertEqual(read(self.lab, 8).hex(), "0302ffff")
        self.assertEqual(self.lab.snapshot()["rows"][0]["hits"], 0)
        self.assertEqual(read(self.lab, 500, 3, 4).hex(), "04060001ff850000")
        self.assertEqual(self.lab.snapshot()["rows"][0]["hits"], 1)
        self.t = 16
        self.lab.apply_map(default_profile(), 0)
        self.assertEqual(self.lab.reads, 0)
        self.assertIn(",500,1,1,0,read", self.lab.report())
        self.lab.command("manual")
        self.assertEqual(read(self.lab, 8).hex(), "03020001")

    def test_sparse_and_boundary(self):
        self.lab.command("manual", "low", cell=16)
        self.assertEqual(read(self.lab, 65535).hex(), "03028000")
        for addr, count in ((8, 2), (499, 3), (65535, 2), (9, 1)):
            self.assertEqual(read(self.lab, addr, count).hex(), "8302")
        self.assertEqual(self.lab.reads, 1)
        self.assertEqual(self.lab.snapshot()["rows"][0]["hits"], 1)

    def test_rtu_shares_map(self):
        port = Mock()
        port.write.side_effect = len
        self.lab.command("manual", "hot", cell=3)
        rtu = RTU(port, 5, self.lab, reply)
        body = struct.pack(">BBHH", 5, 4, 502, 1)
        rtu.process(body + crc16(body))
        response = bytes.fromhex("0504020004")
        port.write.assert_called_once_with(response + crc16(response))
        self.assertEqual(self.lab.snapshot()["rows"][0]["hits"], 1)

    def test_conflicts_and_invalid_types(self):
        for change in (dict(name="HIGH_mask"), dict(name="=1+1"), dict(value=32768),
                       dict(type="float"), dict(value=-32769), dict(address=True),
                       dict(value=1.5), dict(address=500), dict(address=65536)):
            profile = example()
            profile["constants"][0].update(change)
            with self.assertRaises(ValueError):
                self.lab.apply_map(profile, 0)
        self.assertEqual(self.lab.mapping.profile(), example())
        self.assertEqual(self.lab.revision, 0)

    def test_locked_during_run_and_stale_editor(self):
        self.lab.command("manual")
        with self.assertRaises(RuntimeError):
            self.lab.apply_map(default_profile(), 0)
        self.lab.command("stop")
        self.lab.apply_map(default_profile(), 0)
        with self.assertRaises(RuntimeError):
            self.lab.apply_map(example(), 0)

    def test_files(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "map.json"
            path.write_text(json.dumps(example()), encoding="utf-8-sig")
            mapping = load_map(path)
            self.assertEqual(mapping.profile(), example())
            rows = list(csv.DictReader(io.StringIO(register_csv(mapping))))
            self.assertEqual(rows[-1]["address"], "65535")
            self.assertEqual(rows[-1]["name"], "low_mask")
            self.assertEqual(rows[-3]["type"], "int16")
            path.write_text("null")
            with self.assertRaises(ValueError):
                load_map(path)

    def test_editor_api(self):
        with ThreadingHTTPServer(("127.0.0.1", 0), Dashboard) as web:
            web.hosts = [f"127.0.0.1:{web.server_port}"]
            web.lab = self.lab
            url = "http://" + web.hosts[0]
            thread = threading.Thread(target=web.serve_forever, daemon=True)
            thread.start()
            try:
                def post(revision, profile):
                    request = Request(url + "/map", json.dumps(dict(
                        revision=revision, profile=profile)).encode(), headers={
                            "Content-Type": "application/json", "Origin": url})
                    with urlopen(request, timeout=2) as res:
                        return json.load(res)
                self.assertTrue(post(0, default_profile())["ok"])
                for version, data, code in ((0, example(), 409), (1, {}, 400)):
                    with self.assertRaises(HTTPError) as exc:
                        post(version, data)
                    self.assertEqual(exc.exception.code, code)
                    exc.exception.close()
                with urlopen(url + "/map", timeout=2) as res:
                    result = json.load(res)
                self.assertEqual(result["profile"], default_profile())
                self.assertEqual(result["revision"], 1)
            finally:
                web.shutdown()
                thread.join()
