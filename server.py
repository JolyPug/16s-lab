import argparse
import json
import socketserver
import struct
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from lab import Lab, MAP, register_csv


def reply(lab, pdu):
    fc = pdu[0]
    if fc not in (3, 4):
        return bytes([fc | 128, 1])
    if len(pdu) != 5:
        return bytes([fc | 128, 3])
    start, count = struct.unpack(">HH", pdu[1:])
    if not 1 <= count <= 125:
        return bytes([fc | 128, 3])
    if start + count > len(MAP):
        return bytes([fc | 128, 2])
    words = lab.snapshot((start, count))
    return struct.pack(f">BB{count}H", fc, 2 * count, *words)


class Modbus(socketserver.StreamRequestHandler):
    timeout = 60

    def handle(self):
        try:
            while True:
                header = self.rfile.read(7)
                if len(header) != 7:
                    return
                tid, protocol, length, unit = struct.unpack(">HHHB", header)
                if protocol or not 2 <= length <= 254:
                    return
                pdu = self.rfile.read(length - 1)
                if len(pdu) != length - 1:
                    return
                if unit != self.server.unit:
                    continue
                data = reply(self.server.lab, pdu)
                self.wfile.write(struct.pack(">HHHB", tid, 0, 1 + len(data), unit) + data)
        except OSError:
            return


class TCP(socketserver.ThreadingTCPServer):
    daemon_threads = True


class Dashboard(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send(self, body, mime="application/json", status=200):
        data = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; frame-ancestors 'none'")
        if mime == "text/csv":
            self.send_header("Content-Disposition", "attachment; filename=" + self.path[1:])
        self.end_headers()
        self.wfile.write(data)

    def valid_host(self):
        if self.headers.get("Host") not in self.server.hosts:
            self.send_error(403)
            return False
        return True

    def do_GET(self):
        if not self.valid_host():
            return
        if self.path == "/":
            self.send(self.server.page, "text/html")
        elif self.path == "/state":
            self.send(json.dumps(dict(self.server.lab.snapshot(), **self.server.config)))
        elif self.path == "/report.csv":
            self.send(self.server.lab.report(), "text/csv")
        elif self.path == "/map.csv":
            self.send(register_csv(), "text/csv")
        else:
            self.send_error(404)

    def do_POST(self):
        if not self.valid_host():
            return
        if (self.path != "/control" or self.headers.get_content_type() != "application/json"
                or self.headers.get("Origin") != "http://" + self.headers["Host"]):
            self.send_error(403)
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 1 <= size <= 512:
                raise ValueError()
            self.server.lab.command(**json.loads(self.rfile.read(size)))
        except (ValueError, TypeError):
            self.send('{"ok":false}', status=400)
            return
        self.send('{"ok":true}')


def main():
    parser = argparse.ArgumentParser(description="16S Lab / synthetic Modbus TCP")
    parser.add_argument("--bind", default="127.0.0.1", help="Modbus IPv4 interface")
    parser.add_argument("--port", type=int, default=1502)
    parser.add_argument("--unit", type=int, default=1, choices=range(1, 248), metavar="1..247")
    parser.add_argument("--web", type=int, default=8765)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    with TCP((args.bind, args.port), Modbus) as tcp, ThreadingHTTPServer(("127.0.0.1", args.web), Dashboard) as web:
        tcp.lab = web.lab = Lab()
        tcp.unit = args.unit
        web.page = Path(__file__).with_name("index.html").read_text(encoding="utf-8")
        web.config = dict(bind=tcp.server_address[0], port=tcp.server_address[1], unit=args.unit)
        web.hosts = [f"{h}:{web.server_port}" for h in ("127.0.0.1", "localhost")]
        url = "http://" + web.hosts[0]
        print(f"16S Lab  |  {url}  |  Modbus TCP {tcp.server_address}  |  ID {tcp.unit}", flush=True)
        threading.Thread(target=tcp.serve_forever, daemon=True).start()
        try:
            if not args.no_browser:
                webbrowser.open(url)
            web.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            tcp.shutdown()


if __name__ == "__main__":
    main()
