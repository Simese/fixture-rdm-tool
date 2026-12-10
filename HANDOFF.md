# Handoff: Fixture RDM reset tool

## Goal
Reset smart lighting fixtures on a test truss to their "ship default" DMX personality and DMX address 1
over RDM, then test them in ONYX onPC. Must run on Windows.

## Fixtures
Robe iFORTE, iFORTE LTX, MegaPointe; Elation Rayzor Blade L; ACME Pixel Line, Blinder Line;
Martin MAC Axiom Hybrid (and others later).

## Hardware
- Obsidian NETRON EN6 IP (Art-Net, 6 RDM ports): the supported interface. Seen on the network at
  2.144.182.10, long name "NETRON EN6IP(42:4C:87:D2:B6:0A)", one ArtPollReply per port (6 ports).
- Obsidian NX DMX 2-port USB: NOT usable (closed protocol). Robe Universal Interface: no RDM on Windows.

## State (2026-12-09, rebuilt in this folder)
- `rdm_reset.py`: stdlib-only Python 3; list / learn / reset; flags --bind --node --dry-run --yes
  --no-flush --discovery-wait -v. Mode is set before address; result verified by re-reading DEVICE_INFO.
  Default mode is matched by description if the number moved (firmware change).
- `personalities.csv`: header only. Model IDs/modes were NOT pre-filled (not guessing); use `learn`.
- Launchers: list.bat, learn.bat, reset.bat, reset_dry_run.bat, run_tests.bat; settings in _config.bat.
- Tests: tests/ (23 unittest cases against tests/sim_node.py). All pass.
- Python is not installed on this PC; FreeCAD's bundled Python 3.13 works and the .bat files fall back to it.
- ArtPoll against the real EN6 works. RDM not yet tried on real hardware: the PC has no 2.x.x.x address,
  so unicast to the node goes out over Wi-Fi.

## Next steps
1. Give the Ethernet adapter to the EN6 a static 2.x.x.x/255.0.0.0 IP, set --bind in _config.bat, close ONYX.
2. Run list.bat, then learn.bat with each model in ship-default mode; check the CSV.
3. reset_dry_run.bat, then reset.bat. Fix whatever real fixtures do differently from the simulator.
4. (Paused) Possibly a Windows desktop app with Learn/Reset/List buttons and an editable table.
