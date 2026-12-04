# -*- coding: utf-8 -*-
# COM Bridge GUI: several bridges, each reads one COM port (device) and copies it to output ports.
# An output may belong to several bridges; a tag in front of each line tells the sources apart.
# Run: Start.bat. Core: bridge.py.
import datetime
import json
import os
import queue
import sys
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

FOLDER = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(FOLDER, "pylib"))  # local pyserial install (not in the repo)
sys.path.insert(0, FOLDER)

import bridge  # noqa: E402

TITLE = "COM Bridge"
SETTINGS_FILE = os.path.join(FOLDER, "settings.json")
BAUDS = ["300", "1200", "2400", "4800", "9600", "19200", "38400", "57600", "115200", "230400", "460800", "921600"]
MAX_LINES = 5000  # screen buffer; the log file keeps everything
COLORS = {"in": "#1a5fb4", "out": "#a51d2d", "manual": "#26a269", "info": "#5e5c64"}
ALL = "(all)"
NOT_FOUND = "Not found!"


def read_settings():
    try:
        with open(SETTINGS_FILE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def default_bridge(port=""):
    return {"input": {"port": port, "baud": "9600", "bits": "8", "parity": "N", "stop": "1", "rtscts": False},
            "tag": "", "outputs": []}


def load_bridges(s):
    bridges = s.get("bridges")
    return bridges if isinstance(bridges, list) else []


def parse_send_text(text, as_hex):
    """Hex mode: '01 A0 ff' -> bytes. Text mode: \\r \\n \\t \\xNN escapes."""
    if as_hex:
        cleaned = text.replace(",", " ").replace("0x", " ").replace("0X", " ")
        return bytes(int(tok, 16) for tok in cleaned.split())
    return bridge.parse_escapes(text)


def bridge_input_cfg(b):
    i = b["input"]
    return bridge.PortConfig(i["port"].strip().upper(), i.get("baud", "9600"), i.get("bits", "8"),
                             i.get("parity", "N"), i.get("stop", "1"), i.get("rtscts", False))


# ================================================================ virtual port helper

class VirtualPorts:
    """Creates / removes com0com ports (elevated, in a thread) and reports back on the Tk thread."""

    def __init__(self, app):
        self.app = app
        self.busy = False

    def driver_ready(self, parent):
        if bridge.find_setupc() is not None:
            return True
        _, problem = bridge.bundled_installer_status()
        if problem:
            messagebox.showerror(TITLE, f"The virtual port driver (com0com) is not installed and cannot be "
                                        f"installed:\n{problem}", parent=parent)
            return False
        return messagebox.askyesno(
            TITLE, "Virtual ports need the com0com 2.2.2.0 driver, which is not installed on this computer.\n\n"
                   "Install the driver that comes with this program? It is installed once; Windows asks for "
                   "administrator rights (twice: driver install and port creation).", parent=parent)

    def create(self, name, parent, done):
        """done(ok: bool) is called on the Tk thread."""
        def work():
            installed = bridge.find_setupc() is None
            if installed:
                bridge.install_com0com()
            bridge.create_virtual_port(name)
            return ("com0com driver installed. " if installed else "") + f"Virtual port {name} created."
        self._run(work, parent, done)

    def remove(self, name, parent, done):
        def work():
            bridge.remove_virtual_port(name)
            return f"Virtual port {name} removed."
        self._run(work, parent, done)

    def _run(self, work, parent, done):
        if self.app.router is not None:
            messagebox.showinfo(TITLE, "Stop the bridges first.", parent=parent)
            return
        if self.busy:
            return
        self.busy = True
        self.app.status.set("Waiting for administrator rights...")
        self.app.info("Confirm the Windows administrator prompt.")
        result = {}

        def run():
            try:
                result["ok"] = work()
            except Exception as exc:
                result["err"] = str(exc)
        t = threading.Thread(target=run, daemon=True)
        t.start()

        def check():
            if t.is_alive():
                self.app.after(200, check)
                return
            self.busy = False
            self.app.status.set("Stopped")
            self.app.refresh_ports()
            if "err" in result:
                self.app.info(f"ERROR: {result['err']}")
                messagebox.showerror(TITLE, result["err"], parent=parent)
            else:
                self.app.info(result["ok"])
            done("ok" in result)
        check()


# ================================================================ bridge editor

class BridgeDialog(tk.Toplevel):
    """Edit one bridge: input port + settings, tag, outputs. self.result is the bridge dict or None."""

    def __init__(self, app, bridge_data, title):
        super().__init__(app)
        self.app = app
        self.title(title)
        self.transient(app)
        self.resizable(True, False)
        self.result = None
        b = json.loads(json.dumps(bridge_data))  # deep copy
        i = b["input"]
        self.port = tk.StringVar(value=i.get("port", ""))
        self.baud = tk.StringVar(value=i.get("baud", "9600"))
        self.bits = tk.StringVar(value=i.get("bits", "8"))
        self.parity = tk.StringVar(value=i.get("parity", "N"))
        self.stop = tk.StringVar(value=i.get("stop", "1"))
        self.rtscts = tk.BooleanVar(value=i.get("rtscts", False))
        self.tag = tk.StringVar(value=b.get("tag", ""))
        self.desc = tk.StringVar()
        self.outputs = b.get("outputs", [])
        self.add_port = tk.StringVar()
        self._build()
        self._update_desc()
        self.refresh_tree()
        self.grab_set()
        self.geometry(f"+{app.winfo_rootx() + 60}+{app.winfo_rooty() + 60}")
        self.wait_window(self)

    def _build(self):
        names = [p for p, _ in self.app.ports]
        f = ttk.Frame(self, padding=10)
        f.pack(fill="both", expand=True)

        inf = ttk.LabelFrame(f, text="Input: the port the device is connected to", padding=6)
        inf.pack(fill="x")
        ttk.Label(inf, text="Port").grid(row=0, column=0, sticky="w")
        box = ttk.Combobox(inf, textvariable=self.port, values=names, width=10)
        box.grid(row=0, column=1, sticky="w", padx=4)
        box.bind("<<ComboboxSelected>>", lambda e: self._update_desc())
        box.bind("<KeyRelease>", lambda e: self._update_desc())
        ttk.Label(inf, text="Baud").grid(row=0, column=2, sticky="w", padx=(12, 0))
        ttk.Combobox(inf, textvariable=self.baud, values=BAUDS, width=9).grid(row=0, column=3, sticky="w", padx=4)
        ttk.Label(inf, text="Bits/Parity/Stop").grid(row=0, column=4, sticky="w", padx=(12, 0))
        sub = ttk.Frame(inf)
        sub.grid(row=0, column=5, sticky="w", padx=4)
        ttk.Combobox(sub, textvariable=self.bits, values=["5", "6", "7", "8"], width=2, state="readonly").pack(
            side="left")
        ttk.Combobox(sub, textvariable=self.parity, values=["N", "E", "O", "M", "S"], width=2,
                     state="readonly").pack(side="left", padx=2)
        ttk.Combobox(sub, textvariable=self.stop, values=["1", "1.5", "2"], width=3, state="readonly").pack(
            side="left")
        ttk.Checkbutton(inf, text="RTS/CTS", variable=self.rtscts).grid(row=0, column=6, sticky="w", padx=(12, 0))
        ttk.Label(inf, textvariable=self.desc, foreground=COLORS["info"]).grid(row=1, column=0, columnspan=7,
                                                                             sticky="w", pady=(4, 0))

        tagf = ttk.LabelFrame(f, text="Tag: put in front of every line (empty = no tag, data passes as is)",
                              padding=6)
        tagf.pack(fill="x", pady=(8, 0))
        ttk.Entry(tagf, textvariable=self.tag, width=24).pack(side="left")
        ttk.Button(tagf, text="Use port name", command=lambda: self.tag.set(f"{self.port.get().strip().upper()}:")
                   ).pack(side="left", padx=6)
        ttk.Label(tagf, foreground=COLORS["info"], wraplength=430, justify="left",
                  text="E.g. GPS:  ->  GPS:$GPGGA,...  -  When the line end (\\n) arrives, the line is sent "
                       "together with its tag. Type \\xNN for a byte (e.g. \\x02). If several bridges share "
                       "an output, give each one a different tag.").pack(side="left", padx=6)

        outf = ttk.LabelFrame(f, text="Outputs: the ports the programs will listen to", padding=6)
        outf.pack(fill="both", expand=True, pady=(8, 0))
        self.tree = ttk.Treeview(outf, columns=("port", "kind", "write"), show="headings", height=5,
                                 selectmode="browse")
        for col, text, width in (("port", "Port", 80), ("kind", "Type", 220), ("write", "Can write to device", 130)):
            self.tree.heading(col, text=text)
            self.tree.column(col, width=width, anchor="w")
        self.tree.grid(row=0, column=0, sticky="nsew")
        self.tree.bind("<Double-1>", lambda e: self.toggle_write())
        outf.columnconfigure(0, weight=1)
        side = ttk.Frame(outf, padding=(6, 0, 0, 0))
        side.grid(row=0, column=1, sticky="n")
        row = ttk.Frame(side)
        row.pack(fill="x")
        self.add_box = ttk.Combobox(row, textvariable=self.add_port, values=names, width=8)
        self.add_box.pack(side="left")
        self.add_box.bind("<Return>", lambda e: self.add_output())
        ttk.Button(row, text="Add", width=6, command=self.add_output).pack(side="left", padx=(4, 0))
        ttk.Button(side, text="Remove from list", command=self.remove_output).pack(fill="x", pady=(4, 0))
        ttk.Button(side, text="Toggle write access", command=self.toggle_write).pack(fill="x", pady=(4, 0))
        ttk.Separator(side).pack(fill="x", pady=6)
        ttk.Button(side, text="Create virtual port...", command=self.create_virtual).pack(fill="x")
        ttk.Button(side, text="Delete selected virtual port", command=self.delete_virtual).pack(fill="x", pady=(4, 0))
        ttk.Label(outf, foreground=COLORS["info"], wraplength=560, justify="left",
                  text="Type any port name in the box and press Add (e.g. COM20): if the port does not exist, a "
                       "virtual port with that name is created. Another bridge's output can be added too; the "
                       "data is merged.").grid(row=1, column=0, columnspan=2, sticky="w", pady=(6, 0))

        btns = ttk.Frame(f)
        btns.pack(fill="x", pady=(10, 0))
        ttk.Button(btns, text="Cancel", command=self.destroy).pack(side="right")
        ttk.Button(btns, text="OK", command=self.ok).pack(side="right", padx=6)

    def _update_desc(self):
        self.desc.set(dict(self.app.ports).get(self.port.get().strip().upper(), ""))

    def refresh_tree(self):
        sel = self.tree.selection()
        self.tree.delete(*self.tree.get_children())
        shared = self.app.shared_outputs(exclude=self.app.editing_index)
        for idx, o in enumerate(self.outputs):
            kind = self.app.port_kind(o["port"])
            if o["port"].upper() in shared:
                kind += f" - also {', '.join(shared[o['port'].upper()])}"
            self.tree.insert("", "end", iid=str(idx), values=(o["port"], kind, "Yes" if o["write"] else "No"))
        if sel and self.tree.exists(sel[0]):
            self.tree.selection_set(sel[0])

    def _selected(self):
        sel = self.tree.selection()
        return int(sel[0]) if sel else None

    def add_output(self, name=None):
        name = (name or self.add_port.get()).strip().upper()
        if not name:
            messagebox.showinfo(TITLE, "Select or type the port to add (e.g. COM20).", parent=self)
            return
        if name == self.port.get().strip().upper():
            messagebox.showwarning(TITLE, "The input port cannot be an output.", parent=self)
            return
        if name in self.app.input_names(exclude=self.app.editing_index):
            messagebox.showwarning(TITLE, f"{name} is the input of another bridge; it cannot be an output.",
                                   parent=self)
            return
        if any(o["port"].upper() == name for o in self.outputs):
            return
        if name not in (p.upper() for p, _ in self.app.ports):
            if not name.startswith("COM") or not name[3:].isdigit():
                messagebox.showwarning(TITLE, "The port name must be COM followed by a number (e.g. COM20).",
                                       parent=self)
                return
            if not self.app.vports.driver_ready(self):
                return
            if not messagebox.askyesno(TITLE, f"{name} does not exist on this computer.\n\nCreate a new virtual "
                                              f"port named {name}? (Windows asks for administrator rights)",
                                       parent=self):
                return
            self._create(name)
            return
        self.outputs.append(dict(port=name, write=True))
        self.add_port.set("")
        self.refresh_tree()

    def _create(self, name):
        self.add_port.set("")

        def done(ok):
            self._refresh_names()
            if ok:
                self.add_output(name)
        self.app.vports.create(name, self, done)

    def create_virtual(self):
        if not self.app.vports.driver_ready(self):
            return
        name = simpledialog.askstring(TITLE, "Name of the new virtual port (select this port in your program):",
                                      initialvalue=bridge.first_free_com(10), parent=self)
        if name:
            self._create(name.strip().upper())

    def delete_virtual(self):
        idx = self._selected()
        if idx is None:
            messagebox.showinfo(TITLE, "Select the virtual port to delete in the output list.", parent=self)
            return
        name = self.outputs[idx]["port"]
        if name.upper() not in bridge.managed_virtual_ports():
            messagebox.showinfo(TITLE, f"{name} is not a virtual port of the kind this program creates.",
                                parent=self)
            return
        if not messagebox.askyesno(TITLE, f"Remove virtual port {name} from Windows?\nPrograms and other bridges "
                                          f"using this port lose their connection.", parent=self):
            return

        def done(ok):
            if ok:
                self.outputs = [o for o in self.outputs if o["port"].upper() != name.upper()]
            self._refresh_names()
        self.app.vports.remove(name, self, done)

    def _refresh_names(self):
        names = [p for p, _ in self.app.ports]
        self.add_box["values"] = names
        self.refresh_tree()

    def remove_output(self):
        idx = self._selected()
        if idx is not None:
            del self.outputs[idx]
            self.refresh_tree()

    def toggle_write(self):
        idx = self._selected()
        if idx is not None:
            self.outputs[idx]["write"] = not self.outputs[idx]["write"]
            self.refresh_tree()

    def ok(self):
        port = self.port.get().strip().upper()
        if not port:
            messagebox.showwarning(TITLE, "Select the input port.", parent=self)
            return
        if port in self.app.input_names(exclude=self.app.editing_index):
            messagebox.showwarning(TITLE, f"{port} is already the input of another bridge.", parent=self)
            return
        if port in self.app.output_names(exclude=self.app.editing_index):
            messagebox.showwarning(TITLE, f"{port} is an output of another bridge; it cannot be an input.",
                                   parent=self)
            return
        if not self.outputs:
            messagebox.showwarning(TITLE, "Add at least one output.", parent=self)
            return
        try:
            int(self.baud.get())
        except ValueError:
            messagebox.showwarning(TITLE, "Baud must be a number.", parent=self)
            return
        self.result = {"input": {"port": port, "baud": self.baud.get(), "bits": self.bits.get(),
                                 "parity": self.parity.get(), "stop": self.stop.get(),
                                 "rtscts": self.rtscts.get()},
                       "tag": self.tag.get(), "outputs": self.outputs}
        self.destroy()


# ================================================================ main window

class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title(f"{TITLE} {bridge.VERSION}")
        self.geometry("1000x700")
        self.minsize(860, 540)
        s = read_settings()
        self.router = None
        self.log_file = None
        self.line_count = 0
        self.ports = []
        self.editing_index = None
        self.vports = VirtualPorts(self)
        self.bridges = load_bridges(s)

        self.show_hex = tk.BooleanVar(value=s.get("show_hex", True))
        self.show_text = tk.BooleanVar(value=s.get("show_text", True))
        self.show_time = tk.BooleanVar(value=s.get("show_time", True))
        self.autoscroll = tk.BooleanVar(value=True)
        self.filter = tk.StringVar(value=ALL)
        self.gap_ms = tk.StringVar(value=str(s.get("gap_ms", 5)))
        self.log_path = tk.StringVar(value=s.get("log_path", ""))
        self.send_text = tk.StringVar(value=s.get("send_text", ""))
        self.send_hex = tk.BooleanVar(value=s.get("send_hex", True))
        self.send_target = tk.StringVar()
        self.status = tk.StringVar(value="Stopped")

        self._build_ui()
        self.refresh_ports()
        self.protocol("WM_DELETE_WINDOW", self.on_close)
        self.after(100, self.poll_events)

    # ------------------------------------------------------------ helpers used by the dialog
    def input_names(self, exclude=None):
        return {b["input"]["port"].upper() for i, b in enumerate(self.bridges) if i != exclude}

    def output_names(self, exclude=None):
        return {o["port"].upper() for i, b in enumerate(self.bridges) if i != exclude for o in b["outputs"]}

    def shared_outputs(self, exclude=None):
        """{output: [input names of the other bridges using it]}"""
        res = {}
        for i, b in enumerate(self.bridges):
            if i == exclude:
                continue
            for o in b["outputs"]:
                res.setdefault(o["port"].upper(), []).append(b["input"]["port"].upper())
        return res

    def port_kind(self, name):
        key = name.upper()
        if key in bridge.managed_virtual_ports():
            return "Virtual port"
        if key in (p.upper() for p, _ in self.ports):
            return "Physical / other port"
        return NOT_FOUND

    # ------------------------------------------------------------ UI
    def _build_ui(self):
        top = ttk.LabelFrame(self, text="Bridges: each bridge copies one input (device) to its outputs",
                             padding=6)
        top.pack(fill="x", padx=6, pady=6)
        self.tree = ttk.Treeview(top, columns=("input", "cfg", "tag", "outputs", "state"), show="headings",
                                 height=5, selectmode="browse")
        for col, text, width in (("input", "Input", 70), ("cfg", "Settings", 90), ("tag", "Tag", 90),
                                 ("outputs", "Outputs", 300), ("state", "State", 220)):
            self.tree.heading(col, text=text)
            self.tree.column(col, width=width, anchor="w")
        self.tree.grid(row=0, column=0, sticky="nsew")
        self.tree.bind("<Double-1>", lambda e: self.edit_bridge())
        top.columnconfigure(0, weight=1)
        side = ttk.Frame(top, padding=(6, 0, 0, 0))
        side.grid(row=0, column=1, sticky="n")
        self.add_btn = ttk.Button(side, text="Add bridge...", command=self.add_bridge)
        self.add_btn.pack(fill="x")
        self.edit_btn = ttk.Button(side, text="Edit...", command=self.edit_bridge)
        self.edit_btn.pack(fill="x", pady=(4, 0))
        self.del_btn = ttk.Button(side, text="Delete", command=self.delete_bridge)
        self.del_btn.pack(fill="x", pady=(4, 0))
        ttk.Label(top, foreground=COLORS["info"], wraplength=760, justify="left",
                  text="Several programs listening to one port: add several outputs to its bridge. Several "
                       "devices going to one program: give the bridges the same output and different tags.").grid(
            row=1, column=0, columnspan=2, sticky="w", pady=(6, 0))

        ctl = ttk.Frame(self, padding=(6, 0))
        ctl.pack(fill="x")
        self.start_btn = ttk.Button(ctl, text="▶  Start", command=self.toggle, width=16)
        self.start_btn.pack(side="left", ipady=4)
        self.refresh_btn = ttk.Button(ctl, text="Refresh ports", command=self.refresh_ports)
        self.refresh_btn.pack(side="left", padx=6)
        ttk.Label(ctl, textvariable=self.status, font=("Segoe UI", 10, "bold")).pack(side="left", padx=8)

        opts = ttk.Frame(self, padding=(6, 6, 6, 0))
        opts.pack(fill="x")
        ttk.Checkbutton(opts, text="Hex", variable=self.show_hex).pack(side="left")
        ttk.Checkbutton(opts, text="Text", variable=self.show_text).pack(side="left", padx=6)
        ttk.Checkbutton(opts, text="Time", variable=self.show_time).pack(side="left")
        ttk.Checkbutton(opts, text="Auto scroll", variable=self.autoscroll).pack(side="left", padx=6)
        ttk.Label(opts, text="Show").pack(side="left", padx=(10, 2))
        self.filter_box = ttk.Combobox(opts, textvariable=self.filter, width=9, state="readonly")
        self.filter_box.pack(side="left")
        ttk.Label(opts, text="Group packets (ms)").pack(side="left", padx=(10, 2))
        ttk.Spinbox(opts, from_=0, to=1000, textvariable=self.gap_ms, width=5).pack(side="left")
        ttk.Button(opts, text="Clear", command=self.clear).pack(side="right")
        ttk.Button(opts, text="Save screen...", command=self.save_screen).pack(side="right", padx=6)

        logf = ttk.Frame(self, padding=(6, 4))
        logf.pack(fill="x")
        ttk.Label(logf, text="Log file (empty = no log)").pack(side="left")
        ttk.Entry(logf, textvariable=self.log_path).pack(side="left", fill="x", expand=True, padx=4)
        ttk.Button(logf, text="Browse...", command=self.pick_log).pack(side="left")

        body = ttk.Frame(self, padding=(6, 0))
        body.pack(fill="both", expand=True)
        self.text = tk.Text(body, font=("Consolas", 10), wrap="none", undo=False, height=8)
        ys = ttk.Scrollbar(body, orient="vertical", command=self.text.yview)
        xs = ttk.Scrollbar(body, orient="horizontal", command=self.text.xview)
        self.text.configure(yscrollcommand=ys.set, xscrollcommand=xs.set)
        self.text.grid(row=0, column=0, sticky="nsew")
        ys.grid(row=0, column=1, sticky="ns")
        xs.grid(row=1, column=0, sticky="ew")
        body.rowconfigure(0, weight=1)
        body.columnconfigure(0, weight=1)
        for tag, color in COLORS.items():
            self.text.tag_configure(tag, foreground=color)
        self.text.configure(state="disabled")

        send = ttk.Frame(self, padding=6)
        send.pack(fill="x")
        ttk.Label(send, text="Send to device").pack(side="left")
        self.send_box = ttk.Combobox(send, textvariable=self.send_target, width=8, state="readonly")
        self.send_box.pack(side="left", padx=4)
        entry = ttk.Entry(send, textvariable=self.send_text)
        entry.pack(side="left", fill="x", expand=True, padx=4)
        entry.bind("<Return>", lambda e: self.manual_send())
        ttk.Checkbutton(send, text="Hex", variable=self.send_hex).pack(side="left")
        ttk.Button(send, text="Send", command=self.manual_send).pack(side="left", padx=(6, 0))

    # ------------------------------------------------------------ bridges
    def refresh_ports(self):
        try:
            self.ports = bridge.list_ports()
        except Exception as exc:
            self.ports = []
            self.info(f"Could not list ports: {exc}")
        self.refresh_tree()

    def refresh_tree(self):
        sel = self.tree.selection()
        self.tree.delete(*self.tree.get_children())
        live_routes = {r.name: r for r in self.router.routes} if self.router else {}
        live_outs = self.router.outputs if self.router else {}
        for idx, b in enumerate(self.bridges):
            cfg = bridge_input_cfg(b)
            outs = []
            for o in b["outputs"]:
                name = o["port"].upper()
                txt = name + ("" if o["write"] else " (listen only)")
                lo = live_outs.get(name)
                if lo is not None:
                    txt += f" {lo.sent}" + (" closed" if not lo.alive else "")
                elif self.port_kind(name) == NOT_FOUND:
                    txt += " (missing!)"
                outs.append(txt)
            r = live_routes.get(cfg.name)
            if r is None:
                state = "Stopped" if self.router is None else "-"
            else:
                state = f"Running - {r.received} bytes" if r.alive else f"Stopped (error) - {r.received} bytes"
            self.tree.insert("", "end", iid=str(idx),
                             values=(cfg.name, cfg.short(), b.get("tag", "") or "-", ", ".join(outs), state))
        if sel and self.tree.exists(sel[0]):
            self.tree.selection_set(sel[0])
        names = [b["input"]["port"].upper() for b in self.bridges]
        self.filter_box["values"] = [ALL] + names
        if self.filter.get() not in self.filter_box["values"]:
            self.filter.set(ALL)
        self.send_box["values"] = names
        if self.send_target.get() not in names:
            self.send_target.set(names[0] if names else "")

    def _selected(self):
        sel = self.tree.selection()
        return int(sel[0]) if sel else None

    def add_bridge(self):
        self.refresh_ports()
        self.editing_index = None
        dlg = BridgeDialog(self, default_bridge(), "Add bridge")
        if dlg.result:
            self.bridges.append(dlg.result)
            self.refresh_tree()
            self.save_settings()

    def edit_bridge(self):
        idx = self._selected()
        if idx is None or self.router is not None:
            return
        self.refresh_ports()
        self.editing_index = idx
        dlg = BridgeDialog(self, self.bridges[idx], "Edit bridge")
        self.editing_index = None
        if dlg.result:
            self.bridges[idx] = dlg.result
            self.refresh_tree()
            self.save_settings()

    def delete_bridge(self):
        idx = self._selected()
        if idx is None or self.router is not None:
            return
        name = self.bridges[idx]["input"]["port"]
        if messagebox.askyesno(TITLE, f"Delete bridge {name} from the list? (Virtual ports are not removed.)"):
            del self.bridges[idx]
            self.refresh_tree()
            self.save_settings()

    # ------------------------------------------------------------ run
    def toggle(self):
        if self.router is None:
            self.start()
        else:
            self.stop()

    def start(self):
        if self.vports.busy:
            return
        try:
            gap = max(0.0, float(self.gap_ms.get().replace(",", "."))) / 1000.0
        except ValueError:
            gap = 0.005
        routes = [bridge.Route(bridge_input_cfg(b), [(o["port"], o["write"]) for o in b["outputs"]],
                               bridge.parse_escapes(b.get("tag", ""))) for b in self.bridges]
        problem = bridge.check_routes(routes)
        if problem:
            messagebox.showwarning(TITLE, problem)
            return
        router = bridge.Router(routes, gap)
        try:
            router.start()
        except Exception as exc:
            messagebox.showerror(TITLE, f"Could not open port:\n{exc}\n\nThe port may be open in another program. "
                                        f"Only this program should open the input ports; your programs open the "
                                        f"output ports.")
            return
        path = self.log_path.get().strip()
        if path:
            try:
                self.log_file = open(path, "a", encoding="utf-8")
                self.log_file.write(f"\n=== {datetime.datetime.now():%Y-%m-%d %H:%M:%S} ===\n")
            except OSError as exc:
                self.log_file = None
                self.info(f"Could not open the log file: {exc}")
        self.router = router
        self.start_btn.configure(text="■  Stop")
        for w in (self.add_btn, self.edit_btn, self.del_btn, self.refresh_btn):
            w.configure(state="disabled")
        self.status.set(f"Running: {len(routes)} bridge(s)")
        for b, r in zip(self.bridges, routes):
            msg = f"Started: {r.in_cfg.describe()} -> {', '.join(n for n, _ in r.outputs)}"
            if r.tag:
                msg += f"  (tag: {b['tag']})"
            self.info(msg)
        self.save_settings()

    def stop(self):
        if self.router is None:
            return
        rt = self.router
        rt.stop()
        self._drain()
        self.info("Stopped. " + "; ".join(f"{r.name}: {r.received} bytes" for r in rt.routes))
        self.router = None
        self.refresh_tree()
        if self.log_file:
            self.log_file.close()
            self.log_file = None
        self.start_btn.configure(text="▶  Start")
        for w in (self.add_btn, self.edit_btn, self.del_btn, self.refresh_btn):
            w.configure(state="normal")
        self.status.set("Stopped")

    def manual_send(self):
        if self.router is None:
            messagebox.showinfo(TITLE, "Start the bridges first.")
            return
        try:
            data = parse_send_text(self.send_text.get(), self.send_hex.get())
        except ValueError as exc:
            messagebox.showwarning(TITLE, f"Could not read the data to send:\n{exc}")
            return
        if data:
            try:
                self.router.send_to_device(self.send_target.get(), data)
            except Exception as exc:
                messagebox.showerror(TITLE, f"Send failed:\n{exc}")

    # ------------------------------------------------------------ events / display
    def poll_events(self):
        self._drain()
        if self.router is not None:
            self.refresh_tree()
            if not any(r.alive for r in self.router.routes):
                self.info("All inputs stopped.")
                self.stop()
        self.after(250, self.poll_events)

    def _drain(self):
        if self.router is None:
            return
        for _ in range(500):  # keep the GUI responsive under heavy traffic
            try:
                ev = self.router.events.get_nowait()
            except queue.Empty:
                break
            if ev[0] == "data":
                self._show_data(*ev[1:])
            elif ev[0] == "warning":
                self.info(f"WARNING: {ev[1]}")

    def _show_data(self, kind, source, stamp, data):
        t = datetime.datetime.fromtimestamp(stamp).strftime("%H:%M:%S.%f")[:-3]
        if kind == "in":
            route = next((r for r in self.router.routes if r.name == source), None)
            outs = ", ".join(n for n, _ in route.outputs) if route else ""
            where, tag, related = f"{source} -> {outs}", "in", {source}
        elif kind == "manual":
            where, tag, related = f"MANUAL -> {source}", "manual", {source}
        else:
            out = self.router.outputs.get(source)
            devs = [r.name for r in out.writers] if out else []
            where, tag, related = f"{source} -> {', '.join(devs)}", "out", set(devs)
        if self.log_file:
            self.log_file.write(f"{t} {where} ({len(data):4d}) {bridge.format_hex(data)}  |  "
                                f"{bridge.format_text(data)}\n")
            self.log_file.flush()
        if self.filter.get() != ALL and self.filter.get() not in related:
            return
        parts = []
        if self.show_time.get():
            parts.append(t)
        parts.append(f"{where:20s} ({len(data):4d})")
        if self.show_hex.get():
            parts.append(bridge.format_hex(data))
        if self.show_text.get():
            parts.append(("|  " if self.show_hex.get() else "") + bridge.format_text(data))
        self._append(" ".join(parts), tag)

    def info(self, msg):
        t = datetime.datetime.now().strftime("%H:%M:%S")
        self._append(f"--- {t} {msg}", "info")
        if self.log_file:
            self.log_file.write(f"--- {t} {msg}\n")

    def _append(self, line, tag):
        self.text.configure(state="normal")
        self.text.insert("end", line + "\n", tag)
        self.line_count += 1
        if self.line_count > MAX_LINES:
            self.text.delete("1.0", f"{self.line_count - MAX_LINES + 1}.0")
            self.line_count = MAX_LINES
        self.text.configure(state="disabled")
        if self.autoscroll.get():
            self.text.see("end")

    def clear(self):
        self.text.configure(state="normal")
        self.text.delete("1.0", "end")
        self.text.configure(state="disabled")
        self.line_count = 0

    def save_screen(self):
        path = filedialog.asksaveasfilename(defaultextension=".txt", filetypes=[("Text", "*.txt")],
                                            initialfile=f"com_bridge_{datetime.datetime.now():%Y%m%d_%H%M%S}.txt")
        if path:
            with open(path, "w", encoding="utf-8") as f:
                f.write(self.text.get("1.0", "end"))

    def pick_log(self):
        path = filedialog.asksaveasfilename(defaultextension=".txt", filetypes=[("Text", "*.txt")],
                                            initialfile="com_bridge_log.txt")
        if path:
            self.log_path.set(path)

    # ------------------------------------------------------------ settings
    def save_settings(self):
        try:
            gap = int(float(self.gap_ms.get().replace(",", ".")))
        except ValueError:
            gap = 5
        data = {"bridges": self.bridges,
                "show_hex": self.show_hex.get(), "show_text": self.show_text.get(),
                "show_time": self.show_time.get(), "gap_ms": gap, "log_path": self.log_path.get(),
                "send_text": self.send_text.get(), "send_hex": self.send_hex.get()}
        try:
            with open(SETTINGS_FILE, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
        except OSError:
            pass

    def on_close(self):
        self.stop()
        self.save_settings()
        self.destroy()


if __name__ == "__main__":
    App().mainloop()
