# COM Bridge

A small Windows GUI tool (Python + tkinter) that reads serial COM ports and copies every byte to other ports in real time.

- **One device, several programs:** Windows lets only one program open a COM port. COM Bridge opens the device port and copies the data to several virtual ports, one per program.
- **Several devices, one program:** several devices can be routed to the same virtual port. An optional tag in front of every line shows which device the line came from.
- **Virtual ports with any name:** create `COM20`, `COM21`, ... from the GUI. The com0com driver they need is bundled and installed on first use.

```
One device, two programs:                 Two devices, one program (tagged):
                  +--> COM20 -- Program A   COM3 --+  "GPS:$GPGGA,..."
COM3 --> Bridge --+                                +--> COM22 -- Program
                  +--> COM21 -- Program B   COM4 --+  "TEMP:23.5C"
```

![COM Bridge main window: three running bridges and live traffic](docs/images/main-window.png)

*Three bridges running: COM3 is shared by two programs on COM20 and COM21; COM4 and COM6 are merged into COM22 with the tags `TEMP:` and `GPS:`. Blue is device data, red is data a program sent to the device, green is a manual send.*

## Requirements
- Windows 10 / 11, 64-bit
- Python 3.10 or newer (with `pythonw` and tkinter, as in the python.org installer)
- [pyserial](https://pypi.org/project/pyserial/) (installed automatically by `Start.bat`)

## Getting started
1. Download or clone this repository.
2. Double-click `Start.bat`. On the first run it installs pyserial into a local `pylib\` folder, then opens the GUI.

## Usage
The main window shows a **list of bridges**. Each bridge copies one input to its own outputs. Use **Add bridge...**, **Edit...** (or double-click) and **Delete**.

In the bridge dialog:

![Bridge dialog: input port, tag and outputs](docs/images/bridge-dialog.png)

1. **Input:** the port the device is connected to, and its baud / data bits / parity / stop bits. No other program may open this port, and a port can be the input of only one bridge.
2. **Tag** (optional): text put in front of every line, e.g. `GPS:` (**Use port name** fills in the input port name; use `\xNN` for a byte). A tagged bridge waits for the line end (`\n`) and sends the whole line with its tag, so lines from two devices on the same output never mix. If no line end arrives within 1 s, the partial line is sent as well. Leave the tag empty to pass the data through unchanged and without delay.
3. **Outputs:** the ports your programs will open.
   - Type any port name and press **Add** (or Enter). If the port does not exist, COM Bridge offers to create a virtual port with that name (Windows asks for administrator rights). **Create virtual port...** does the same and suggests the first free number.
   - An output may belong to several bridges; their data is merged (the list shows "also COM4"). Give those bridges different tags. The input of one bridge cannot be the output of another.
   - **Can write to device:** data that the program on this output sends goes to this bridge's device (to every writing bridge's device on a shared output). Turn it off for listen-only programs (double-click or **Toggle write access**).
   - **Delete selected virtual port** removes the virtual port from Windows (administrator rights).

Then press **Start** (all bridges start together) and open the output ports in your programs. Baud rate does not matter on a virtual port.

If an input fails (e.g. the cable is unplugged), only that bridge stops and shows "Stopped (error)"; the others keep running. Data for an output that nobody has opened is dropped without affecting the others.

On screen, blue is data from a device, red is data a program sent to a device, and green is data sent manually. **Show** filters the traffic of one bridge. Other options:
- **Log file:** when set, all traffic is appended to it (the screen keeps the last 5000 lines).
- **Group packets (ms):** bytes arriving closer together than this are shown on one line. This only affects the display, not forwarding.
- **Send to device:** select a bridge, then type hex (`01 A0 FF`) or text (`AT\r\n`).

Bridges and options are saved in `settings.json` next to the program.

## How virtual ports work
Virtual ports are provided by the [com0com](https://sourceforge.net/projects/com0com/) null-modem driver. Each com0com pair is a "virtual cable" with two ends: what is written to one end is read from the other.
When COM Bridge creates a virtual port, it gives one end the name you chose (e.g. `COM20`, which programs see) and keeps the other end hidden (`CNCB0`: not a COM name, so it does not appear in programs' port lists). COM Bridge writes to the hidden end.
Overrun emulation is enabled (`EmuOverrun=yes`), so writing never blocks while no program has the port open.

com0com is a driver, not a running program: it is installed once, Windows loads it at startup, and the ports survive reboots. COM Bridge uses com0com's `setupc.exe` only to create or remove ports. A COM port that other programs can open can only be provided by a driver, which is why the driver ships next to the program instead of inside it.

### com0com notes
- Bundled package: `com0com\setup.exe` from `com0com-2.2.2.0-x64-fre-signed.zip` (driver signed by Steven William Hatchett, GPL; details in `com0com\SOURCE.txt`). COM Bridge verifies its SHA-256 before installing. The silent install (`/S`) creates no pairs; COM Bridge creates them.
- The signed **3.0.0.0** package does not load while Secure Boot is enabled (Device Manager error code 52). Use 2.2.2.0. If 3.0.0.0 is installed, uninstall it first.
- If Windows says a port number is in use, it is reserved in the Windows COM port database by an old device. COM Bridge checks that database and suggests the first free number.
- Manual commands (elevated): `setupc.exe install PortName=COM20,EmuOverrun=yes PortName=CNCB0,EmuOverrun=yes`, remove with `setupc.exe remove 0`. com0com remembers the names of removed pairs, so the hidden end is always named explicitly.
- Uninstall com0com: Control Panel > Programs > com0com.

## Troubleshooting
- **"Port is busy" in your terminal program:** another process still has the port open. Some terminal programs keep running in the background after their window is closed; disconnect before closing, or end the process in Task Manager.
- **Could not open an input port:** close every other program that uses the device port. Only COM Bridge should open the inputs.

## Command line
```
python -I bridge.py --list
python -I bridge.py COM3 COM20 COM21 --baud 9600
python -I bridge.py COM3 COM20 COM21 --baud 9600 --listen-only --log traffic.txt
python -I bridge.py COM4 COM22 --baud 4800 --tag "TEMP:"
python -I bridge.py --create COM22
python -I bridge.py --remove COM22
```
The command line runs a single bridge; use the GUI for several bridges.

## Files
| File | Description |
|---|---|
| `com_bridge.pyw` | GUI (tkinter) |
| `bridge.py` | Core (several inputs, several outputs, tags), virtual port handling, command line |
| `Start.bat` | Launcher; installs pyserial into `pylib\` if needed |
| `com0com\` | Bundled com0com 2.2.2.0 x64 signed installer (GPL) and `SOURCE.txt` |
| `pylib\`, `settings.json` | Created locally, not part of the repository |

## License
COM Bridge is released under the [MIT License](LICENSE). The bundled com0com installer is a separate program under the GNU GPL; see `com0com\SOURCE.txt`.
