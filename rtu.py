import threading


def crc16(data):
    value = 0xFFFF
    for byte in data:
        value ^= byte
        for _ in range(8):
            value = (value >> 1) ^ (0xA001 if value & 1 else 0)
    return value.to_bytes(2, "little")


def gap_seconds(baud, parity, stops):
    bits = 1 + 8 + int(parity != "N") + stops
    return 0.00175 if baud > 19200 else 3.5 * bits / baud


def serial_module():
    try:
        import serial
        import serial.tools.list_ports
        return serial
    except ImportError:
        raise SystemExit("Install RTU support: python -m pip install -r requirements-rtu.txt")


def ports():
    devices = sorted(serial_module().tools.list_ports.comports())
    for index, port in enumerate(devices, 1):
        print(f"{index}. {port.device}  {port.description}")
    if not devices:
        print("No serial ports detected. You can still supply a path with --rtu PORT.")
    return [port.device for port in devices]


def open_port(args):
    serial = serial_module()
    name = args.rtu
    if not name:
        choices = ports()
        name = input("Port name or list number: ").strip()
        if name.isdecimal() and 1 <= int(name) <= len(choices):
            name = choices[int(name) - 1]
        elif not name or name.isdecimal():
            raise SystemExit("Invalid serial port")
    return serial.Serial(name, baudrate=args.baud, bytesize=8, parity=args.parity,
                         stopbits=args.stopbits, timeout=gap_seconds(args.baud, args.parity, args.stopbits),
                         write_timeout=1)


class RTU:
    def __init__(self, port, unit, lab, reply):
        self.port = port
        self.unit = unit
        self.lab = lab
        self.reply = reply
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self.serve, name="modbus-rtu", daemon=True)
        self.stats = dict(rx=0, tx=0, bad_crc=0, malformed=0, other=0, error=None)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.stop.set()
        self.thread.join()

    def process(self, frame):
        self.stats["rx"] += 1
        if not 4 <= len(frame) <= 256:
            self.stats["malformed"] += 1
            return
        if crc16(frame[:-2]) != frame[-2:]:
            self.stats["bad_crc"] += 1
            return
        if frame[0] != self.unit:
            self.stats["other"] += 1
            return
        if not 1 <= frame[1] <= 127 or (frame[1] in (3, 4) and len(frame) != 8):
            self.stats["malformed"] += 1
            return
        payload = frame[:1] + self.reply(self.lab, frame[1:-2])
        response = payload + crc16(payload)
        if self.port.write(response) != len(response):
            raise OSError("Incomplete serial write")
        self.stats["tx"] += 1

    def serve(self):
        try:
            while not self.stop.is_set():
                first = self.port.read(1)
                if not first:
                    continue
                frame = bytearray(first)
                while not self.stop.is_set():
                    chunk = self.port.read(min(256, self.port.in_waiting or 1))
                    if not chunk:
                        break
                    frame.extend(chunk[:257 - len(frame)])
                if not self.stop.is_set():
                    self.process(bytes(frame))
        except OSError as exc:
            with self.lab.lock:
                self.stats["error"] = str(exc) or "Serial I/O error"
                self.lab.command("stop")
            print(f"RTU stopped: {exc}", flush=True)
