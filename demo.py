import argparse
import socket
import struct
import time

from regmap import load_map


def poll(sock, stream, unit, tid, address, count):
    sock.sendall(struct.pack(">HHHBBHH", tid, 0, 6, unit, 3, address, count))
    header = stream.read(9)
    size = 2 * count
    if header != struct.pack(">HHHBBB", tid, 0, size + 3, unit, 3, size):
        raise OSError(f"Unexpected response at register {address}. Check the active map")
    raw = stream.read(size)
    if len(raw) != size:
        raise OSError("Incomplete response")
    return struct.unpack(f">{count}H", raw)


def main():
    parser = argparse.ArgumentParser(description="16S Lab loopback demo client")
    parser.add_argument("--interval", type=float, default=0.25)
    parser.add_argument("--port", type=int, default=1502)
    parser.add_argument("--unit", type=int, default=1)
    parser.add_argument("--map", metavar="FILE", help="Same register map as the simulator")
    args = parser.parse_args()
    if not 0.05 <= args.interval <= 30 or not 1 <= args.unit <= 247:
        parser.error("Use --interval 0.05..30 and --unit 1..247")
    addresses = load_map(args.map).addresses[8:11] if args.map else (8, 9, 10)
    requests = ([(addresses[0], 3)] if addresses == tuple(range(addresses[0], addresses[0] + 3))
                else [(address, 1) for address in addresses])
    with socket.create_connection(("127.0.0.1", args.port), timeout=3) as sock:
        with sock.makefile("rb") as stream:
            tid = 0
            previous = None
            print(f"Reading {addresses} on loopback. Stop this client before HMI tests.", flush=True)
            while True:
                values = []
                for address, count in requests:
                    tid = (tid + 1) & 65535
                    values.extend(poll(sock, stream, args.unit, tid, address, count))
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
    except (OSError, ValueError) as exc:
        raise SystemExit(f"{exc}. Check the map, loopback server, port and unit.")
