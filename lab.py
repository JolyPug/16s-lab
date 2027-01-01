import math
import threading
import time

from regmap import RegisterMap, register_csv, table

KINDS = {"high": 8, "low": 9, "hot": 10}

def telemetry(t, kind, cell):
    current = round(100 * math.sin(t / 14))
    volts = [3300 + round(5 * math.sin(t / 6 + i * 1.4) + current / 9)
             for i in range(16)]
    temps = [240 + round(12 * math.sin(t / 18 + i / 3) + abs(current) / 8)
             for i in range(16)]
    if kind == "high":
        volts[cell - 1] = 3750
    elif kind == "low":
        volts[cell - 1] = 2600
    elif kind == "hot":
        temps[cell - 1] = 650
    return current, volts, temps


class Lab:
    def __init__(self, clock=time.monotonic, mapping=None):
        self.mapping = mapping or RegisterMap()
        self.revision = 0
        self.lock = threading.RLock()
        self.clock = clock
        self.origin = clock()
        self.run = self.reads = 0
        self.last = None
        self.plan = []
        self.rows = []
        self.start = self.origin
        self.dwell = 1
        self.state = "idle"

    def apply_map(self, profile, revision):
        mapping = RegisterMap(profile)
        with self.lock:
            self.advance(self.clock())
            if self.state in ("manual", "sweep"):
                raise RuntimeError("Останови текущий сценарий перед сменой карты.")
            if type(revision) is not int or revision != self.revision:
                raise RuntimeError("Карта уже изменилась. Загрузи действующую карту заново.")
            self.mapping = mapping
            self.revision += 1
            self.reads = 0
            self.last = None

    def command(self, action, kind="high", cell=1, dwell=2):
        with self.lock:
            now = self.clock()
            self.advance(now)
            if action == "stop":
                if self.state in ("manual", "sweep"):
                    self.rows[-1]["end"] = round(now - self.start, 3)
                    self.state = "stopped"
                return
            if action not in ("manual", "sweep") or kind not in (*KINDS, "all"):
                raise ValueError("Invalid scenario")
            if type(cell) is not int or not 1 <= cell <= 16:
                raise ValueError("Invalid cell")
            if type(dwell) is not int or dwell not in (1, 2, 5, 10):
                raise ValueError("Invalid interval")
            if action == "manual" and kind == "all":
                raise ValueError("Select one fault")
            if self.state in ("manual", "sweep"):
                raise ValueError("Stop the running scenario first")
            self.plan = ([(kind, cell)] if action == "manual" else
                         [(k, i) for k in (KINDS if kind == "all" else [kind])
                          for i in range(1, 17)])
            self.start, self.dwell, self.state = now, dwell, action
            self.run = self.run % 65535 + 1
            self.rows = []
            self.advance(now)

    def advance(self, now):
        if self.state not in ("manual", "sweep"):
            return
        manual = self.state == "manual"
        index = 0 if manual else int((now - self.start) / self.dwell)
        while len(self.rows) <= index and len(self.rows) < len(self.plan):
            i = len(self.rows)
            kind, cell = self.plan[i]
            self.rows.append(dict(run=self.run, step=i + 1, start=i * self.dwell,
                                  end=None if manual else (i + 1) * self.dwell,
                                  kind=kind, cell=cell, address=self.mapping.addresses[KINDS[kind]],
                                  mask=1 << (cell - 1), hits=0, first_ms=None))
        if index >= len(self.plan):
            self.state = "done"

    def snapshot(self, request=None):
        with self.lock:
            now = self.clock()
            self.advance(now)
            row = self.rows[-1] if self.state in ("manual", "sweep") else None
            if request:
                address, count = request
                slots = self.mapping.resolve(address, count)
                if slots is None:
                    return None
                self.reads += 1
                self.last = now
                if row and address <= row["address"] < address + count:
                    if not row["hits"]:
                        row["first_ms"] = int(1000 * (now - self.start - row["start"]))
                    row["hits"] += 1
            kind, cell = (row["kind"], row["cell"]) if row else (None, 0)
            t = now - self.origin
            amps, volts, temps = telemetry(t, kind, cell)
            lo, hi = min(volts), max(volts)
            masks = [row["mask"] if kind == k else 0 for k in KINDS]
            code = ("idle", "manual", "sweep", "done", "stopped").index(self.state)
            regs = [int(t) & 65535, sum(volts), amps & 65535, lo, hi, hi - lo,
                    max(temps), cell, *masks, len(self.rows) if row else 0, self.run,
                    code, volts.index(lo) + 1, volts.index(hi) + 1, *volts, *temps]
            if request:
                regs.extend(self.mapping.values)
                return [regs[i] for i in slots]
            return dict(state=self.state, regs=regs, reads=self.reads, total=len(self.plan),
                        revision=self.revision, masks=self.mapping.addresses[8:11],
                        custom=self.mapping.custom,
                        age=None if self.last is None else round(now - self.last, 1),
                        rows=[r.copy() for r in self.rows])

    def report(self):
        snap = self.snapshot()
        fields = ["run", "step", "start", "end", "kind", "cell", "address",
                  "mask", "hits", "first_ms"]
        def records():
            for row in snap["rows"]:
                status = "read" if row["hits"] else "missed"
                if row["step"] == snap["regs"][11]:
                    status = "active"
                elif row == snap["rows"][-1] and snap["state"] == "stopped":
                    status = "interrupted"
                yield [row[k] for k in fields] + [status]
        return table(fields + ["status"], records())
