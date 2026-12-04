# Changelog

## v1.0.0 - 2026-12-04
First public release.
- Several bridges at once; each bridge reads one input port and copies it to any number of output ports.
- One output may be shared by several bridges (data is merged).
- Optional per-bridge tag: complete lines are sent with the tag in front, so lines from different devices never mix.
- Per-output "can write to device": data a program sends on an output goes back to the device.
- Create and delete named virtual ports from the GUI (com0com pairs `COMnn <-> hidden CNCBn`).
- Bundled com0com 2.2.2.0 x64 signed driver, installed on first use after a SHA-256 check.
- Hex / text display, traffic filter per bridge, log file, manual send to a device.
- Command line interface for a single bridge, port listing and virtual port create / remove.
