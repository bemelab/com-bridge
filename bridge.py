# -*- coding: utf-8 -*-
"""
COM Bridge core: reads one or more serial ports (devices) and copies every byte
to output ports, so several programs can listen to one device and one program
can listen to several devices (each line tagged with its source).

Virtual output ports are com0com pairs created as "COMnn <-> hidden CNCBn":
programs open COMnn, this tool writes to the hidden end \\\\.\\CNCBn.

Command line:
  python -I bridge.py --list
  python -I bridge.py COM3 COM20 COM21 --baud 9600
  python -I bridge.py COM3 COM20 COM21 --baud 9600 --listen-only --log traffic.txt
"""
import argparse
import ctypes
import datetime
import os
import queue
import sys
import threading
import time

FOLDER = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(FOLDER, "pylib"))  # local pyserial install (not in the repo)

import serial  # noqa: E402
import serial.tools.list_ports  # noqa: E402

VERSION = "1.0.0"

PARITY_MAP = {"N": serial.PARITY_NONE, "E": serial.PARITY_EVEN, "O": serial.PARITY_ODD,
              "M": serial.PARITY_MARK, "S": serial.PARITY_SPACE}
STOPBITS_MAP = {"1": serial.STOPBITS_ONE, "1.5": serial.STOPBITS_ONE_POINT_FIVE, "2": serial.STOPBITS_TWO}

COM0COM_DIRS = [os.path.join(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"), "com0com"),
                os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), "com0com")]
# com0com\setup.exe from com0com-2.2.2.0-x64-fre-signed.zip (see com0com\SOURCE.txt)
COM0COM_SETUP_SHA256 = "64cf92e5b56f94c1ca14bbbbdcf0cb38b866241c6400e67b5e41c58daec39c12"


# ---------------------------------------------------------------- port info

def _com_number(name):
    digits = "".join(c for c in name if c.isdigit())
    return int(digits) if name.upper().startswith("COM") and digits else 10 ** 6


def _registry_ports():
    """{COM name: driver device} from HARDWARE\\DEVICEMAP\\SERIALCOMM (lists virtual ports too)."""
    found = {}
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DEVICEMAP\SERIALCOMM") as key:
            i = 0
            while True:
                try:
                    device, name, _ = winreg.EnumValue(key, i)
                except OSError:
                    break
                found[str(name).upper()] = device
                i += 1
    except Exception:
        pass
    return found


def _is_hidden(port_name):
    return not port_name.upper().startswith("COM")


def virtual_pairs():
    """Installed (present) com0com pairs: [{"index", "a", "b"}], a / b = current port names.
    Read from SERIALCOMM, which lists only present ports: \\Device\\com0com1<n> = CNCA<n>,
    \\Device\\com0com2<n> = CNCB<n>. (com0com's Parameters key keeps removed pairs too.)"""
    pairs = {}
    for name, device in _registry_ports().items():
        dev = device.lower()
        prefix = "\\device\\com0com"
        if not dev.startswith(prefix) or len(dev) < len(prefix) + 2:
            continue
        side, index = dev[len(prefix)], dev[len(prefix) + 1:]
        if side in "12" and index.isdigit():
            pairs.setdefault(int(index), {})["a" if side == "1" else "b"] = name
    return [{"index": n, "a": p.get("a", f"CNCA{n}"), "b": p.get("b", f"CNCB{n}")} for n, p in sorted(pairs.items())]


def managed_virtual_ports():
    """{COMnn: (pair index, hidden partner name)} for pairs with exactly one COM end."""
    result = {}
    for p in virtual_pairs():
        if not _is_hidden(p["a"]) and _is_hidden(p["b"]):
            result[p["a"]] = (p["index"], p["b"])
        elif _is_hidden(p["a"]) and not _is_hidden(p["b"]):
            result[p["b"]] = (p["index"], p["a"])
    return result


def resolve_output(name):
    """Device to open for an output: the hidden partner for a managed virtual port, else the port itself."""
    managed = managed_virtual_ports()
    key = name.strip().upper()
    if key in managed:
        return "\\\\.\\" + managed[key][1]
    return name.strip()


def list_ports():
    """[(name, description)] of usable COM ports, physical and virtual, sorted by number."""
    ports = {}
    for p in serial.tools.list_ports.comports():
        if not _is_hidden(p.device):
            ports[p.device.upper()] = (p.device, p.description)
    managed = managed_virtual_ports()
    for name, device in _registry_ports().items():
        if _is_hidden(name):
            continue
        if name in managed:
            ports[name] = (name, f"Virtual port (com0com) ({name})")
        elif name not in ports:
            label = "com0com virtual port" if "com0com" in device.lower() else device
            ports[name] = (name, f"{label} ({name})")
    for name in managed:
        ports.setdefault(name, (name, f"Virtual port (com0com) ({name})"))
    return sorted(ports.values(), key=lambda item: (_com_number(item[0]), item[0]))


def used_com_numbers():
    """COM numbers reserved in the Windows COM database (COM Name Arbiter\\ComDB)."""
    used = set()
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\COM Name Arbiter") as k:
            data = winreg.QueryValueEx(k, "ComDB")[0]
        for i in range(len(data) * 8):
            if data[i // 8] & (1 << (i % 8)):
                used.add(i + 1)
    except Exception:
        pass
    for name, _ in list_ports():
        if _com_number(name) < 10 ** 6:
            used.add(_com_number(name))
    return used


def first_free_com(start=10):
    used = used_com_numbers()
    n = start
    while n in used:
        n += 1
    return f"COM{n}"


# ---------------------------------------------------------------- com0com setup (elevated)

def find_setupc():
    for d in COM0COM_DIRS:
        path = os.path.join(d, "setupc.exe")
        if os.path.isfile(path):
            return path
    return None


class _ShellExecuteInfo(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_ulong), ("fMask", ctypes.c_ulong), ("hwnd", ctypes.c_void_p),
                ("lpVerb", ctypes.c_wchar_p), ("lpFile", ctypes.c_wchar_p), ("lpParameters", ctypes.c_wchar_p),
                ("lpDirectory", ctypes.c_wchar_p), ("nShow", ctypes.c_int), ("hInstApp", ctypes.c_void_p),
                ("lpIDList", ctypes.c_void_p), ("lpClass", ctypes.c_wchar_p), ("hkeyClass", ctypes.c_void_p),
                ("dwHotKey", ctypes.c_ulong), ("hIconOrMonitor", ctypes.c_void_p), ("hProcess", ctypes.c_void_p)]


def run_setupc(params):
    """Run com0com setupc.exe elevated (UAC prompt) and wait. Returns exit code; raises on failure to start."""
    exe = find_setupc()
    if exe is None:
        raise RuntimeError("com0com is not installed (setupc.exe not found)")
    return _run_elevated(exe, params)


def bundled_installer_status():
    """(path, problem) of the com0com installer shipped in com0com\\; problem is None when it can be used."""
    if not sys.maxsize > 2 ** 32 and not os.environ.get("PROCESSOR_ARCHITEW6432"):
        return None, "The bundled com0com driver is for 64-bit Windows only"
    path = os.path.join(FOLDER, "com0com", "setup.exe")
    if not os.path.isfile(path):
        return None, f"com0com installer not found: {path}"
    import hashlib
    with open(path, "rb") as f:
        digest = hashlib.sha256(f.read()).hexdigest()
    if digest != COM0COM_SETUP_SHA256:
        return None, "The com0com installer has been modified (SHA-256 mismatch); not installed"
    return path, None


def install_com0com():
    """Install the bundled com0com 2.2.2.0 driver silently (UAC prompt). Silent install creates no pairs."""
    if find_setupc() is not None:
        return
    path, problem = bundled_installer_status()
    if problem:
        raise RuntimeError(problem)
    code = _run_elevated(path, "/S")
    if find_setupc() is None:
        raise RuntimeError(f"com0com could not be installed (setup exit code {code})")


def _run_elevated(exe, params):
    info = _ShellExecuteInfo()
    info.cbSize = ctypes.sizeof(info)
    info.fMask = 0x00000040  # SEE_MASK_NOCLOSEPROCESS
    info.lpVerb = "runas"
    info.lpFile = exe
    info.lpParameters = params
    info.lpDirectory = os.path.dirname(exe)
    info.nShow = 0  # SW_HIDE
    if not ctypes.windll.shell32.ShellExecuteExW(ctypes.byref(info)):
        raise RuntimeError(f"Administrator rights were not granted or {os.path.basename(exe)} could not start")
    kernel32 = ctypes.windll.kernel32
    kernel32.WaitForSingleObject(ctypes.c_void_p(info.hProcess), 0xFFFFFFFF)
    code = ctypes.c_ulong()
    kernel32.GetExitCodeProcess(ctypes.c_void_p(info.hProcess), ctypes.byref(code))
    kernel32.CloseHandle(ctypes.c_void_p(info.hProcess))
    return code.value


def create_virtual_port(com_name):
    """New pair COMnn <-> hidden CNCBn. Overrun emulation on: writes never block when nobody listens."""
    com_name = com_name.strip().upper()
    if not com_name.startswith("COM") or not com_name[3:].isdigit():
        raise ValueError("The port name must be COM followed by a number (e.g. COM20)")
    if int(com_name[3:]) in used_com_numbers():
        raise ValueError(f"{com_name} is in use or reserved in the Windows COM port database")
    # com0com takes the lowest free pair index and keeps old port names in the registry,
    # so the hidden end is named explicitly (CNCBn = not a COM name, hidden from programs).
    taken = {p["index"] for p in virtual_pairs()}
    n = 0
    while n in taken:
        n += 1
    code = run_setupc(f"--silent install PortName={com_name},EmuOverrun=yes PortName=CNCB{n},EmuOverrun=yes")
    if com_name not in managed_virtual_ports():
        for p in virtual_pairs():  # index guess was wrong: hide the partner afterwards
            if p["a"] == com_name and not _is_hidden(p["b"]):
                code = run_setupc(f"--silent change CNCB{p['index']} PortName=CNCB{p['index']}")
    if com_name not in managed_virtual_ports():
        raise RuntimeError(f"Virtual port could not be created (setupc exit code {code})")


def remove_virtual_port(com_name):
    managed = managed_virtual_ports()
    key = com_name.strip().upper()
    if key not in managed:
        raise ValueError(f"{com_name} is not a virtual port of the kind this program creates")
    code = run_setupc(f"--silent remove {managed[key][0]}")
    if key in managed_virtual_ports():
        raise RuntimeError(f"Virtual port could not be removed (setupc exit code {code})")


# ---------------------------------------------------------------- formatting

def format_hex(data):
    return " ".join(f"{b:02X}" for b in data)


def format_text(data):
    return "".join(chr(b) if 32 <= b < 127 else "." for b in data)


def parse_escapes(text):
    r"""Text to bytes: \r \n \t \\ \0 and \xNN escapes are converted, other characters are UTF-8."""
    out = bytearray()
    i = 0
    simple = {"r": b"\r", "n": b"\n", "t": b"\t", "\\": b"\\", "0": b"\x00"}
    while i < len(text):
        c = text[i]
        if c == "\\" and i + 1 < len(text):
            nxt = text[i + 1]
            if nxt in simple:
                out += simple[nxt]
                i += 2
                continue
            hex_digits = text[i + 2:i + 4]
            if nxt in "xX" and len(hex_digits) == 2 and all(h in "0123456789abcdefABCDEF" for h in hex_digits):
                out.append(int(text[i + 2:i + 4], 16))
                i += 4
                continue
        out += c.encode("utf-8")
        i += 1
    return bytes(out)


# ---------------------------------------------------------------- router

class PortConfig:
    def __init__(self, name, baud=9600, bits=8, parity="N", stop="1", rtscts=False):
        self.name = name
        self.baud = int(baud)
        self.bits = int(bits)
        self.parity = parity.upper()
        self.stop = str(stop)
        self.rtscts = bool(rtscts)

    def describe(self):
        return f"{self.name} {self.baud} {self.bits}{self.parity}{self.stop}"

    def short(self):
        return f"{self.baud} {self.bits}{self.parity}{self.stop}"

    def open(self, device=None):
        return serial.Serial(port=device or self.name, baudrate=self.baud, bytesize=self.bits,
                             parity=PARITY_MAP[self.parity], stopbits=STOPBITS_MAP[self.stop],
                             timeout=0.05, write_timeout=0.5, rtscts=self.rtscts, xonxoff=False)


class Route:
    """One input (device) copied to its outputs. outputs: [(port name, can_write)].
    tag: bytes put in front of every line (empty = raw copy, no buffering)."""

    def __init__(self, in_cfg, outputs, tag=b""):
        self.in_cfg = in_cfg
        self.outputs = [(name.strip().upper(), bool(w)) for name, w in outputs]
        self.tag = tag
        self.port = None
        self.lock = threading.Lock()
        self.received = 0   # bytes read from the device
        self.alive = False
        self._pending = bytearray()
        self._last_data = 0.0

    @property
    def name(self):
        return self.in_cfg.name.upper()


class OutputPort:
    def __init__(self, name):
        self.name = name
        self.port = None
        self.lock = threading.Lock()  # one writer at a time: lines from different inputs never mix
        self.writers = []   # routes whose device receives what the program on this port sends
        self.sent = 0
        self.received = 0
        self.alive = False
        self.stalled = False


def check_routes(routes):
    """Return an error text for an invalid set of routes, else None."""
    inputs = [r.name for r in routes]
    if not routes:
        return "Add at least one bridge."
    for name in inputs:
        if inputs.count(name) > 1:
            return f"{name} cannot be the input of more than one bridge."
    for r in routes:
        if not r.outputs:
            return f"Bridge {r.name} has no outputs."
        for out, _ in r.outputs:
            if out in inputs:
                return f"{out} cannot be both an input and an output."
    return None


class Router:
    """
    Runs several routes at once. An output port may belong to several routes (data is merged;
    give those routes a tag so the program can tell the sources apart).
    Events in self.events:
      ("data", "in", route name, timestamp, bytes)      read from a device
      ("data", "out", output name, timestamp, bytes)    sent by a program to the device(s)
      ("data", "manual", route name, timestamp, bytes)
      ("warning", message)                               the rest keeps running
    """

    LINE_FLUSH_S = 1.0  # a tagged route sends an unfinished line after this much silence

    def __init__(self, routes, gap=0.005):
        self.routes = routes
        self.gap = gap
        self.events = queue.Queue()
        self.outputs = {}
        for r in routes:
            for name, can_write in r.outputs:
                out = self.outputs.setdefault(name, OutputPort(name))
                if can_write:
                    out.writers.append(r)
        self._stop = threading.Event()
        self._threads = []

    @property
    def running(self):
        return any(t.is_alive() for t in self._threads)

    def start(self):
        """Open every port and start. Raises with the failing port name in the message."""
        problem = check_routes(self.routes)
        if problem:
            raise ValueError(problem)
        try:
            for r in self.routes:
                try:
                    r.port = r.in_cfg.open()
                    r.alive = True
                except Exception as exc:
                    raise serial.SerialException(f"Input {r.name}: {exc}")
            for out in self.outputs.values():
                cfg = next(r.in_cfg for r in self.routes if out.name in (n for n, _ in r.outputs))
                try:
                    out.port = cfg.open(resolve_output(out.name))
                    out.alive = True
                except Exception as exc:
                    raise serial.SerialException(f"Output {out.name}: {exc}")
        except Exception:
            self.stop()
            raise
        self._stop.clear()
        self._threads = [threading.Thread(target=self._pump_in, args=(r,), daemon=True) for r in self.routes]
        self._threads += [threading.Thread(target=self._pump_out, args=(o,), daemon=True)
                          for o in self.outputs.values() if o.writers]
        for t in self._threads:
            t.start()

    def stop(self):
        self._stop.set()
        for t in self._threads:
            t.join(timeout=1)
        self._threads = []
        for port in [r.port for r in self.routes] + [o.port for o in self.outputs.values()]:
            try:
                if port is not None:
                    port.close()
            except Exception:
                pass
        for r in self.routes:
            r.port, r.alive = None, False
            r._pending.clear()
        for o in self.outputs.values():
            o.port, o.alive = None, False

    def send_to_device(self, route_name, data):
        route = next((r for r in self.routes if r.name == route_name.upper()), None)
        if route is None or not route.alive:
            raise serial.SerialException(f"{route_name} is not running")
        with route.lock:
            route.port.write(data)
        self.events.put(("data", "manual", route.name, time.time(), bytes(data)))

    # ---- internals
    def _write_output(self, out, data):
        if not out.alive:
            return
        with out.lock:
            try:
                out.port.write(data)
                out.sent += len(data)
                if out.stalled:
                    out.stalled = False
                    self.events.put(("warning", f"{out.name} is receiving data again"))
            except serial.SerialTimeoutException:
                # Nobody reads this port and overrun emulation is off: drop data, keep the output
                try:
                    out.port.reset_output_buffer()
                except Exception:
                    pass
                if not out.stalled:
                    out.stalled = True
                    self.events.put(("warning", f"Nobody is reading {out.name}; data is dropped"))
            except Exception as exc:
                out.alive = False
                self.events.put(("warning", f"{out.name} closed: {exc}"))

    def _deliver(self, route, chunk):
        """Raw route: copy at once. Tagged route: send complete lines, each with the tag in front."""
        targets = [self.outputs[n] for n, _ in route.outputs]
        if not route.tag:
            for out in targets:
                self._write_output(out, chunk)
            return
        route._pending += chunk
        while True:
            end = route._pending.find(b"\n")
            if end < 0:
                break
            line = bytes(route._pending[:end + 1])
            del route._pending[:end + 1]
            for out in targets:
                self._write_output(out, route.tag + line)

    def _flush_pending(self, route):
        if route._pending:
            line = bytes(route._pending)
            route._pending.clear()
            for n, _ in route.outputs:
                self._write_output(self.outputs[n], route.tag + line)

    def _read_burst(self, port, on_chunk):
        """Read one burst; every chunk is handled at once, the whole burst is returned for display."""
        data = port.read(port.in_waiting or 1)
        if not data:
            return b""
        on_chunk(data)
        if self.gap > 0:
            deadline = time.monotonic() + self.gap
            while time.monotonic() < deadline and not self._stop.is_set():
                more = port.read(port.in_waiting or 1)
                if more:
                    on_chunk(more)
                    data += more
                    deadline = time.monotonic() + self.gap
        return data

    def _pump_in(self, route):
        try:
            while not self._stop.is_set():
                stamp = time.time()
                data = self._read_burst(route.port, lambda c: self._deliver(route, c))
                if data:
                    route.received += len(data)
                    route._last_data = time.monotonic()
                    self.events.put(("data", "in", route.name, stamp, data))
                elif route._pending and time.monotonic() - route._last_data > self.LINE_FLUSH_S:
                    self._flush_pending(route)
        except Exception as exc:
            if not self._stop.is_set():
                route.alive = False
                self._flush_pending(route)
                self.events.put(("warning", f"Input {route.name} stopped: {exc}"))

    def _pump_out(self, out):
        def to_devices(chunk):
            for r in out.writers:
                if r.alive:
                    with r.lock:
                        r.port.write(chunk)
            out.received += len(chunk)
        try:
            while not self._stop.is_set() and out.alive:
                stamp = time.time()
                data = self._read_burst(out.port, to_devices)
                if data:
                    self.events.put(("data", "out", out.name, stamp, data))
        except Exception as exc:
            if not self._stop.is_set():
                out.alive = False
                self.events.put(("warning", f"{out.name} closed: {exc}"))


# ---------------------------------------------------------------- command line

def main():
    ap = argparse.ArgumentParser(description=f"COM Bridge {VERSION}: reads one port and copies it to all given ports.")
    ap.add_argument("input", nargs="?", help="Port the device is connected to (e.g. COM3)")
    ap.add_argument("outputs", nargs="*", help="Ports the programs will listen to (e.g. COM20 COM21)")
    ap.add_argument("--list", action="store_true", help="List COM ports and virtual port pairs")
    ap.add_argument("--baud", type=int, default=9600)
    ap.add_argument("--bits", type=int, default=8, choices=[5, 6, 7, 8])
    ap.add_argument("--parity", default="N", choices=list("NEOMSneoms"))
    ap.add_argument("--stop", default="1", choices=["1", "1.5", "2"])
    ap.add_argument("--rtscts", action="store_true")
    ap.add_argument("--tag", default="", help="Tag put in front of every line (e.g. 'GPS:'; \\xNN allowed)")
    ap.add_argument("--listen-only", action="store_true", help="Programs cannot write to the device")
    ap.add_argument("--gap", type=float, default=0.005, help="Display grouping gap in seconds (0 = off)")
    ap.add_argument("--log", default=None, help="Append the traffic to this file")
    ap.add_argument("--create", metavar="COMnn", help="Create a virtual port (asks for administrator rights)")
    ap.add_argument("--remove", metavar="COMnn", help="Remove a virtual port (asks for administrator rights)")
    args = ap.parse_args()

    if args.create or args.remove:
        try:
            if args.create:
                if find_setupc() is None:
                    print("com0com is not installed; installing the bundled driver (administrator rights)...")
                    install_com0com()
                create_virtual_port(args.create)
            if args.remove:
                remove_virtual_port(args.remove)
            print("Done.")
        except Exception as exc:
            print(f"ERROR: {exc}")
        return

    if args.list or not args.input or not args.outputs:
        for dev, desc in list_ports():
            print(f"{dev:8s} {desc}")
        pairs = virtual_pairs()
        if pairs:
            print("\ncom0com pairs:")
            for p in pairs:
                print(f"  {p['index']}: {p['a']} <-> {p['b']}")
        if not args.list:
            print("\nUsage: python -I bridge.py <INPUT> <OUTPUT1> [OUTPUT2 ...] --baud 9600 [--tag GPS:] "
                  "[--listen-only] [--log file.txt]")
        return

    in_cfg = PortConfig(args.input, args.baud, args.bits, args.parity, args.stop, args.rtscts)
    route = Route(in_cfg, [(n, not args.listen_only) for n in args.outputs], parse_escapes(args.tag))
    router = Router([route], args.gap)
    try:
        router.start()
    except Exception as exc:
        print(f"Could not open port: {exc}")
        return
    log_file = open(args.log, "a", encoding="utf-8") if args.log else None
    print(f"{in_cfg.describe()} -> {', '.join(n for n, _ in route.outputs)}  (Ctrl+C stops)")
    try:
        while route.alive:
            try:
                ev = router.events.get(timeout=0.2)
            except queue.Empty:
                continue
            if ev[0] == "data":
                _, kind, source, stamp, data = ev
                t = datetime.datetime.fromtimestamp(stamp).strftime("%H:%M:%S.%f")[:-3]
                where = f"{source}>outputs" if kind == "in" else f"{source}>{in_cfg.name}"
                line = f"{t} {where} ({len(data):4d}) {format_hex(data)}  |  {format_text(data)}"
                print(line, flush=True)
                if log_file:
                    log_file.write(line + "\n")
                    log_file.flush()
            elif ev[0] == "warning":
                print(f"WARNING: {ev[1]}")
    except KeyboardInterrupt:
        pass
    finally:
        router.stop()
        print(f"\nStopped. Read from {in_cfg.name}: {route.received} bytes; "
              + ", ".join(f"{o.name}: {o.sent} bytes" for o in router.outputs.values()))
        if log_file:
            log_file.close()


if __name__ == "__main__":
    main()
