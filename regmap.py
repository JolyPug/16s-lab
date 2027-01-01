import csv
import io
import json
import re
from pathlib import Path

MAP = [
    ("tick", "s", 1), ("pack_voltage", "V", 0.001), ("current", "A", 0.1),
    ("min_voltage", "V", 0.001), ("max_voltage", "V", 0.001), ("spread", "mV", 1),
    ("max_temperature", "degC", 0.1), ("active_cell", "index", 1),
    ("high_mask", "bits", 1), ("low_mask", "bits", 1), ("hot_mask", "bits", 1),
    ("step", "index", 1), ("run", "id", 1), ("state", "enum", 1),
    ("min_cell", "index", 1), ("max_cell", "index", 1)
] + [(f"voltage_{i:02}", "V", 0.001) for i in range(1, 17)] + [
    (f"temperature_{i:02}", "degC", 0.1) for i in range(1, 17)]


def table(header, rows):
    stream = io.StringIO(newline="")
    writer = csv.writer(stream)
    writer.writerow(header)
    writer.writerows(rows)
    return stream.getvalue()


NAMES = tuple(item[0] for item in MAP)
LIMIT = 128
MAX_BYTES = 65536
RANGES = {"int16": (-32768, 32767), "uint16": (0, 65535)}


def default_profile():
    return dict(version=1, addresses={name: i for i, name in enumerate(NAMES)}, constants=[])


def load_map(path):
    with Path(path).open("rb") as stream:
        raw = stream.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("Размер карты превышает 64 КиБ.")
    profile = json.loads(raw.decode("utf-8-sig"))
    if not isinstance(profile, dict):
        raise ValueError("Ожидается JSON-объект.")
    return RegisterMap(profile)


class RegisterMap:
    def __init__(self, profile=None):
        if profile is None:
            profile = default_profile()
        if (type(profile) is not dict or set(profile) != {"version", "addresses", "constants"}
                or type(profile["version"]) is not int or profile["version"] != 1):
            raise ValueError("Нужна карта формата 16S Lab версии 1.")
        addresses, constants = profile["addresses"], profile["constants"]
        if type(addresses) is not dict or set(addresses) != set(NAMES):
            raise ValueError("Нужны адреса всех 48 базовых сигналов.")
        if type(constants) is not list or len(constants) > LIMIT:
            raise ValueError(f"Допустимо до {LIMIT} дополнительных регистров.")
        self.slots = {}
        self.addresses = tuple(addresses[name] for name in NAMES)
        self.constants = []
        self.values = []
        self.metadata = []
        for i, (name, unit, scale) in enumerate(MAP):
            self.add(self.addresses[i], i, name, "int16" if i == 2 else "uint16", unit, scale)
        names = set(NAMES)
        for row in constants:
            if type(row) is not dict or set(row) != {"name", "address", "type", "value"}:
                raise ValueError("Проверь поля дополнительных регистров.")
            name, kind, value = row["name"], row["type"], row["value"]
            if type(name) is not str or not re.fullmatch(r"[a-zA-Z_][a-zA-Z_0-9]{0,47}", name):
                raise ValueError("Имя регистра должно быть идентификатором из 1–48 символов.")
            if name.lower() in names:
                raise ValueError(f"Имя {name} уже используется.")
            names.add(name.lower())
            if type(kind) is not str or kind not in RANGES:
                raise ValueError("Доступны типы int16 и uint16.")
            lo, hi = RANGES[kind]
            if type(value) is not int or not lo <= value <= hi:
                raise ValueError(f"Для {name} допустимо целое число от {lo} до {hi}.")
            self.add(row["address"], len(MAP) + len(self.values), name, kind, "raw", 1)
            self.values.append(value & 65535)
            self.constants.append(row.copy())
        self.custom = bool(constants) or self.addresses != tuple(range(len(MAP)))

    def add(self, address, index, name, kind, unit, scale):
        if type(address) is not int or not 0 <= address <= 65535:
            raise ValueError(f"Для {name} нужен целый адрес от 0 до 65535.")
        if address in self.slots:
            raise ValueError(f"Адрес {address} занят другим сигналом.")
        self.slots[address] = index
        self.metadata.append((address, name, kind, unit, scale))

    def resolve(self, start, count):
        try:
            return [self.slots[a] for a in range(start, start + count)]
        except KeyError:
            return None

    def profile(self):
        return dict(version=1, addresses=dict(zip(NAMES, self.addresses)),
                    constants=[row.copy() for row in self.constants])


def register_csv(mapping=None):
    return table(["address", "name", "type", "unit", "multiplier"],
                 sorted((mapping or RegisterMap()).metadata))
