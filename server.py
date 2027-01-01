import argparse
import json
import socketserver
import struct
import threading
import webbrowser
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from rtu import RTU, open_port, ports
from lab import Lab
from regmap import MAX_BYTES, load_map, register_csv


def reply(lab, pdu):
    fc = pdu[0]
    if fc not in (3, 4):
        return bytes([fc | 128, 1])
    if len(pdu) != 5:
        return bytes([fc | 128, 3])
    start, count = struct.unpack(">HH", pdu[1:])
    if not 1 <= count <= 125:
        return bytes([fc | 128, 3])
    words = lab.snapshot((start, count))
    if words is None:
        return bytes([fc | 128, 2])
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
            state = dict(self.server.lab.snapshot(), **self.server.config)
            if self.server.rtu:
                state["serial_stats"] = self.server.rtu.stats.copy()
            self.send(json.dumps(state))
        elif self.path == "/report.csv":
            self.send(self.server.lab.report(), "text/csv")
        elif self.path == "/map.csv":
            self.send(register_csv(self.server.lab.mapping), "text/csv")
        elif self.path == "/map":
            lab = self.server.lab
            with lab.lock:
                result = dict(revision=lab.revision, profile=lab.mapping.profile(),
                              signals=lab.mapping.metadata[:len(lab.mapping.addresses)])
            self.send(json.dumps(result))
        elif self.path == "/editor":
            self.send(self.server.editor, "text/html")
        else:
            self.send_error(404)

    def do_POST(self):
        if not self.valid_host():
            return
        if (self.path not in ("/control", "/map") or self.headers.get_content_type() != "application/json"
                or self.headers.get("Origin") != "http://" + self.headers["Host"]):
            self.send_error(403)
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 1 <= size <= (MAX_BYTES + 128 if self.path == "/map" else 512):
                raise ValueError()
            params = json.loads(self.rfile.read(size))
            if self.path == "/map":
                if type(params) is not dict or type(params.get("profile")) is not dict:
                    raise ValueError("Нужен JSON с картой.")
                self.server.lab.apply_map(params["profile"], params.get("revision"))
                self.send('{"ok":true}')
                return
            with self.server.lab.lock:
                if self.server.rtu and self.server.rtu.stats["error"]:
                    self.send('{"ok":false}', status=503)
                    return
                self.server.lab.command(**params)
        except RuntimeError as exc:
            self.send(json.dumps(dict(error=str(exc))), status=409)
            return
        except (ValueError, TypeError) as exc:
            self.send(json.dumps(dict(error=str(exc) or "Некорректный запрос.")), status=400)
            return
        self.send('{"ok":true}')


def main():
    parser = argparse.ArgumentParser(description="16S Lab / synthetic Modbus TCP or RTU")
    parser.add_argument("--bind", default="127.0.0.1", help="Modbus IPv4 interface")
    parser.add_argument("--port", type=int, default=1502)
    parser.add_argument("--unit", type=int, default=1, choices=range(1, 248), metavar="1..247")
    parser.add_argument("--web", type=int, default=8765)
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--rtu", nargs="?", const="", metavar="PORT",
                        help="Use serial RTU instead of TCP. Omit PORT to choose interactively.")
    parser.add_argument("--list-ports", action="store_true")
    parser.add_argument("--baud", type=int, default=9600)
    parser.add_argument("--parity", type=str.upper, choices=("N", "E", "O"), default="N")
    parser.add_argument("--stopbits", type=int, choices=(1, 2), default=1)
    parser.add_argument("--map", metavar="FILE", help="Load a register map JSON at startup")
    args = parser.parse_args()
    if args.list_ports:
        ports()
        return
    if not 300 <= args.baud <= 1000000:
        parser.error("--baud must be between 300 and 1000000")
    with ExitStack() as stack:
        web = stack.enter_context(ThreadingHTTPServer(("127.0.0.1", args.web), Dashboard))
        web.lab = Lab(mapping=load_map(args.map) if args.map else None)
        web.rtu = None
        web.config = dict(unit=args.unit)
        if args.rtu is not None:
            port = stack.enter_context(open_port(args))
            web.rtu = stack.enter_context(RTU(port, args.unit, web.lab, reply))
            mode = f"8{args.parity}{args.stopbits}"
            web.config.update(device=port.port, baud=args.baud, framing=mode)
            endpoint = f"RTU {port.port} {args.baud} {mode}"
        else:
            tcp = stack.enter_context(TCP((args.bind, args.port), Modbus))
            tcp.lab = web.lab
            tcp.unit = args.unit
            web.config.update(bind=tcp.server_address[0], port=tcp.server_address[1])
            endpoint = f"TCP {tcp.server_address}"
            threading.Thread(target=tcp.serve_forever, daemon=True).start()
            stack.callback(tcp.shutdown)
        web.page = Path(__file__).with_name("index.html").read_text(encoding="utf-8")
        web.editor = Path(__file__).with_name("editor.html").read_text(encoding="utf-8")
        web.hosts = [f"{h}:{web.server_port}" for h in ("127.0.0.1", "localhost")]
        url = "http://" + web.hosts[0]
        print(f"16S Lab  |  {url}  |  Modbus {endpoint}  |  ID {args.unit}", flush=True)
        if not args.no_browser:
            webbrowser.open(url)
        web.serve_forever()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
    except (OSError, ValueError, EOFError) as exc:
        raise SystemExit(f"Cannot start 16S Lab: {exc}")
