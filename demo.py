import argparse
import socket
import struct
import time


def main():
    parser = argparse.ArgumentParser(description="16S Lab loopback demo client")
    parser.add_argument("--interval", type=float, default=0.25)
    parser.add_argument("--port", type=int, default=1502)
    parser.add_argument("--unit", type=int, default=1)
    args = parser.parse_args()
    if not 0.05 <= args.interval <= 30 or not 1 <= args.unit <= 247:
        parser.error("Use --interval 0.05..30 and --unit 1..247")
    with socket.create_connection(("127.0.0.1", args.port), timeout=3) as sock:
        with sock.makefile("rb") as stream:
            tid = 0
            previous = None
            print("Reading 8..10 on loopback. Stop this client before HMI tests.", flush=True)
            while True:
                tid = (tid + 1) & 65535
                sock.sendall(struct.pack(">HHHBBHH", tid, 0, 6, args.unit, 3, 8, 3))
                header = stream.read(9)
                if header != struct.pack(">HHHBBB", tid, 0, 9, args.unit, 3, 6):
                    raise OSError("Unexpected response")
                raw = stream.read(6)
                if len(raw) != 6:
                    raise OSError("Incomplete response")
                values = struct.unpack(">HHH", raw)
                if values != previous:
                    print(time.strftime("%H:%M:%S"), " ".join(
                        f"{name}=0x{v:04X}" for name, v in zip(("high", "low", "hot"), values)
                    ), flush=True)
                    previous = values
                time.sleep(args.interval)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
    except OSError as exc:
        raise SystemExit(f"{exc}. Start server.py on loopback and check port and unit.")
