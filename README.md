# Fixture RDM reset tool

Puts the fixtures on the test truss back to their **ship-default DMX mode** and **DMX address 1**
over RDM, through an Art-Net node (an Obsidian NETRON EN6 IP here). Then you can patch them in ONYX and test.
It also has a **DMX** view with faders and the ONYX test show's cues, so you can check a fixture
without opening ONYX.

Windows only. Plain Python 3: nothing else to install.

## Install

1. **Install Python 3** from https://www.python.org/downloads/. In the installer, tick
   **"Add python.exe to PATH"**. (Without it, the launchers fall back to the Python that ships with FreeCAD.)
2. **Get the app**, either way:
   - **Download:** on the [Releases page](https://github.com/Simese/fixture-rdm-tool/releases/latest), click
     **Source code (zip)** and unzip it to a folder you can write to, e.g. `C:\RDM Tool`
     (not `C:\Program Files`: the app updates itself in its own folder).
   - **Git:** `git clone https://github.com/Simese/fixture-rdm-tool.git "C:\RDM Tool"`
3. **Start it:** double-click **`RDM Tool.bat`**. For a desktop icon, right-click `RDM Tool.bat` >
   **Send to** > **Desktop (create shortcut)**.
4. **Check it works without hardware (optional):** double-click `run_tests.bat`. It drives a simulated node;
   every test should say `ok`.

Then do the network setup below once per PC.

## Standards and fixture library

Every PC can change the standards (`personalities.csv`, `settings.csv`) and the fixture library (`library\`):
Learn models, edit settings and modes, and add, edit or remove library fixtures. The changes are saved on that PC.

The shared copy lives in this GitHub repository. **Update standards** merges its changes into the PC's own copy.
Whatever was changed or learned on the PC stays. If a model or fixture was changed in both places, the PC's version
stays. A table that can't be read (say, damaged by another program) is replaced by GitHub's as a whole.
The old files go to `backup\`.

To go back to GitHub's copy, close the app, delete `.standards_base.json`, start the app and click
**Update standards**; this PC's own changes are then replaced. In a `git clone`, run
`git checkout origin/main -- personalities.csv settings.csv library` instead.

**Publish...** (Settings > Standards) sends a PC's copy to GitHub, so every other PC gets it at its next update.
GitHub only accepts that from an account that can change the repository: the app folder must be a `git clone`,
with the GitHub CLI signed in (`gh auth login`). To let someone else publish, add them as a collaborator on the
GitHub repository. No new version is needed. What other PCs published meanwhile is merged in first.

## Updates

The app checks GitHub each time it starts (a quick request; nothing happens if the PC is offline). If there
is something new, a key appears in the top bar:
- **Update to vX.Y.Z**: a new version of the app,
- **Update standards**: newer standards or library fixtures,
- **Update to vX.Y.Z + standards**: both.

Click it, read what changes, and click **Yes**. New standards load straight away; a new app version
restarts the app. To look for one yourself: **Settings > Updates > Check for updates**.

An update never overwrites `_config.bat` (this PC's network settings). The files it replaces are copied to
`backup\` first, so you can look at the old ones. If you installed with `git clone`, the app is
updated with git, and this PC's own standards are kept there too.

The version you have is shown next to the button and in the window title.

### Publishing an update (for whoever maintains the app)

Needs [git](https://git-scm.com/download/win) and the [GitHub CLI](https://cli.github.com/)
(sign in once with `gh auth login`). Make your changes in a git clone, then run:

```
release.bat 1.1.0 "Faster scan; new fixture: Robe Spiider"
```

It runs the tests (and stops if any fail), sets the version in `version.py`, commits, tags `v1.1.0`,
pushes and creates the GitHub release with your notes. Every copy of the app offers the update the next
time it starts. (Standards and library changes don't need a release: use **Publish...** in Settings > Standards.) Version numbers must go up: `1.0.0` < `1.0.1` < `1.1.0` < `2.0.0`.

The repository the app checks is set in `version.py` (`REPO = "owner/name"`). Updates only work while the
repository is public: a private one answers "No releases found" to the app.

## Network setup (once per PC)

1. **Close ONYX.** ONYX and this tool both use UDP port 6454, so they can't run at the same time.
2. **Network:** the PC's Ethernet port that goes to the EN6 IP needs an address on the node's network
   (the EN6 IP is at `2.144.182.10`). Either:
   - **DHCP (easiest):** turn on the EN6 IP's DHCP *server* and leave the PC's adapter on "Obtain an IP
     address automatically". Check with `ipconfig` that the adapter gets a `2.x.x.x` address
     (`169.254.x.x` means it got nothing). Leave `_config.bat` as it is. Only do this when the node is on
     its own network, not plugged into the office LAN, so it doesn't hand out addresses there.
   - **Fixed IP:** set the adapter to e.g. `2.0.0.10`, mask `255.0.0.0`, then in `_config.bat` set
     `set "RDM_OPTS=--bind 2.0.0.10"`.

   If the PC has no address on the node's network, `list` prints a warning under the node.
3. **RDM must be on** for each EN6 output (in the node's web page or settings). The tool prints a warning
   for any output where it's off.

## Desktop app

Double-click **`RDM Tool.bat`**. It has three views, on the keys at the top (or Ctrl+1, Ctrl+2, Ctrl+3). The white
key at the bottom is the next thing to do.

**FIXTURES**: the daily job.

- **SCAN** (F5) lists every fixture, worst first: ✕ Failed, ▲ Needs reset, – Not checked, ● At standard. It changes
  nothing. Press a count above the list to see only those fixtures.
- **RESET n TO STANDARD** lights up when a scan finds work. It names the fixtures and asks before it changes
  anything. Each one gets a factory reset (if the model allows it), then the standard mode, address 1, and each
  setting's standard value. Every change is read back. It resets every fixture that needs it, whatever the list is
  filtered to, and stops a running DMX output first.
- **Open in DMX** (or double-click a fixture) shows its faders. It never starts the output.

**DMX**: faders and cues, see [DMX view](#dmx-view).

**SETTINGS**: everything that isn't day-to-day.

- **Network**: this PC's IP address (remembered) and where DMX is sent.
- **Standards**: pick a model, choose its standard mode, and for each setting choose **Apply on reset** and the
  **standard value** (it starts out equal to the factory value; values you changed are blue). **Save**, then
  **Publish...**. **Learn new models** factory-resets one fixture of each unknown model (after you confirm), then
  records its modes and settings. See [Standards and fixture library](#standards-and-fixture-library).
- **Fixture library**: the fixtures the DMX view knows.
- **Updates**: a key also appears in the top bar when there is one.
- **Log**: everything the tool did, and **Preview reset**.

While DMX is going out, an orange **OUTPUT LIVE: STOP** key shows in every view. It, or Ctrl+B, stops the output
with a blackout. If the PC crashes or loses power the node may hold the last look.

The standards live in `personalities.csv` (modes) and `settings.csv` (settings), next to the app.

## Command line (double-click)

| File | What it does |
|---|---|
| `list.bat` | Shows every fixture: where it is, its mode, its address, and whether it needs a reset. Changes nothing. |
| `reset_dry_run.bat` | Shows exactly what `reset` would change. Changes nothing. |
| `reset.bat` | Shows the plan, asks you to type `YES`, then sets each fixture to its default mode and address 1, and checks the result. |
| `learn.bat` | Adds fixture models it doesn't know yet to `personalities.csv`. |

A fixture is only touched if its model is in `personalities.csv` with exactly one `ship_default=Y`.
Everything else is listed as SKIP. The mode is changed first and the address second, because some
fixtures move their address when the mode changes.

## Adding a new fixture model

1. Put **one** fixture of that model in its ship-default mode (factory reset from its menu, or check the manual).
2. Run `learn.bat`. It reads every mode the fixture has and writes them to `personalities.csv`,
   marking the mode the fixture is in **now** as `ship_default=Y`.
3. Open `personalities.csv` (Excel is fine) and check the `Y` is on the right mode. Move it if not.
   Only one `Y` per model.

`learn` never changes models that are already in the file.

### personalities.csv columns

| Column | Meaning |
|---|---|
| `manufacturer_id`, `model_id` | RDM IDs, in hex (`0x5253`). These identify the model, not the names. |
| `manufacturer`, `model` | Names reported by the fixture (for reading only). |
| `personality` | Mode number on the fixture (1 = first). |
| `footprint` | DMX channels in that mode. |
| `description` | Mode name reported by the fixture. Leave it empty to go by the mode number and `footprint` instead. |
| `ship_default` | `Y` on the one mode to reset to. |
| `notes` | Anything you like. `learn` records the date, the fixture's UID and its firmware. |

Rows whose note says "default from ... manual" come from the maker's manual, not from a real fixture. To replace
them with what a fixture reports, use **Re-learn...** on the Standards page (or `learn --relearn MMMM:DDDD`).

If a firmware update renumbers the modes, `reset` finds the default mode by its **name** and uses the
new number (it prints a note). If the name is gone too, that fixture is reported as FAILED and left alone.

## Command line

```
python rdm_reset.py list  [--bind IP] [--node IP] [-v]
python rdm_reset.py learn [--dry-run]
python rdm_reset.py reset [--dry-run] [--yes]
```

- `--bind IP` this PC's IP on the lighting network.
- `--node IP` talk to one node instead of broadcasting (repeatable).
- `--no-flush` use the node's existing fixture list instead of running a fresh RDM discovery (faster).
- `--discovery-wait SEC` how long to let the node run RDM discovery (default 6 s). Raise it if fixtures are missed.
- `-v` print every Art-Net packet (useful when something doesn't answer).

Exit code: 0 = OK, 1 = at least one fixture failed, 2 = setup problem (network, CSV, port busy).

## Troubleshooting

- **Scan is quick after the first time**: the app remembers the node it found and asks it directly. If that node
  doesn't answer, or you change "This PC's IP", it searches the network again.
- **"UDP port 6454 is already in use"**: ONYX (or another Art-Net program) is still running.
- **"No Art-Net node answered"**: check the cable and the PC's IP, then use `--bind`.
- **Node found, 0 fixtures**: usually the PC has no 2.x.x.x address (see step 2), RDM is off on that
  output, or the fixtures' DMX cable/termination is bad. Try `--discovery-wait 15`.
- **A fixture is "no response"**: it answered discovery but not commands. Check DMX termination and run with `-v`.
- **Still wrong after reset**: some fixtures need a power cycle after a mode change. Run `list` again.

## Tests

`run_tests.bat` runs the automated tests against a simulated node (no hardware needed).

## DMX view

Check a fixture after its reset, with ONYX closed.

- **Fixture / Address / to**: a scan fills these in: the profile (matched by the fixture's RDM name), its address, and the node and universe it sits on. Open a single fixture from the FIXTURES view.
- **START OUTPUT**: sends Art-Net DMX 40 times a second. Stopping sends a blackout, so the node doesn't hold the last look.
- **Channel sections**: the keys above the faders (Intensity, Colour, Position, Beam, Effects, Control, each with its fader count) choose which faders are shown. All are on to start with. Press one to hide or show it, double-click to see only that one, or press **All**. The choice is kept when you switch fixtures.
- **Hidden faders**: right-click a fader and pick **Hide this fader**, or press **Choose faders...** (next to the section keys) for a list to tick ("some": part of its cells are hidden). Hidden faders stay hidden for that fixture model, in every mode, each time you test one on this PC (`gui_settings.json`, never published or changed by an update). Their channels stay at the home value, also with **All to zero**; cues can still use them. **Reset hidden** shows them all again.
- **Faders**: one per channel, up to 24 side by side. Fewer faders are wider: they share the whole window.
  - **Faders per page** (8, 12, 16 or 24) sets how many are on screen. Wider faders have room for longer names. The choice is remembered.
  - **Pages** slide in: use the page keys, ◀ ▶, the scroll bar, Page Up / Page Down, or the mouse wheel over a fader's name (or with Shift, anywhere).
  - **Set a value**: drag or click in the fader, turn the mouse wheel over it (Ctrl: steps of 10), or click the number and type (Enter sets it, Tab goes on to the next fader).
  - **Keyboard**: Left / Right choose a fader, Up / Down change it (Shift: steps of 10), or just type a number.
  - **Hover** over a fader to read what each value does. Right-click it (or click the text under the number) for all its ranges, to jump to one.
  - **Cells together** (for fixtures with cells): one fader per colour drives that colour in every cell. Untick it for a fader per cell.
- **Fader colours**, each in its own place:
  - The **bar on top** is the channel's section, in the same colour as the section's key.
  - A **colour fader or dimmer** is a gradient of the light it gives, over its whole height: black to red, black to cyan, black to white for a dimmer. Colour temperature goes between cool and warm white. "Fine" channels are darker.
  - Any **other level** (pan, zoom, speed...) fills up in its section's colour.
  - The **blocks** of a fader with ranges show what each range does: open is green, closed grey, strobe yellow, rotate blue, lamp tan, reset red. The key at the bottom right lists the ones on screen. Colour wheel slots show the colour they are named after. The block in use is brighter. Where a name has no room, a letter stands in for it (O = open, see the key).
  - The **white line** is the fader's value. A **blue line** is the value a cue is sending.
- **Lamp on / Lamp off** (next to Home all, only for fixtures with a lamp to switch: MAC Axiom Hybrid and MegaPointe): sends the lamp command for 10 seconds with the shutter closed, then goes back to the faders. If the output is off, the button starts it, so the light also gets every other fader's value. Lamp off asks first, because a hot lamp has to cool down before it strikes again. Cues that were running on the faders only are released first. The LAMP ON and LAMP OFF cues send the same, but they don't start the output or ask.
- **Cues**: the cuelists of the ONYX test show (`onyx_test_macros.json`). Only the cues this fixture can play are shown. Step and stop them with **GO**, **Back**, **Release** and **Release all**. The **Cues** key next to START OUTPUT hides the whole panel, which leaves more room for faders, and brings it back. It stays that way on this PC (`gui_settings.json`), for every fixture. Hiding it releases the cues that are running, except a lamp command. The line under CUES says where they come from:
  - From the ONYX show: exact DMX values, ONYX tracking, follow times and releases. FX are drawn as sine waves, so the rainbow and dimmer waves play at roughly ONYX's speed.
  - Copied from another show fixture, by channel function (**Copy cues from** in Settings > Fixture library). Dimmer, colour, pan/tilt, zoom, focus, frost and iris are copied; shutter values go open to open and strobe to strobe. Wheel, gobo and control values differ on every fixture and are never copied.
  - From the channel chart: LAMP ON and LAMP OFF, for fixtures whose chart has them. The MegaPointe's RESET ALL comes from its chart too: it closes the shutter for 10 seconds, which the light needs and the show leaves out.

### Fixture library

`library/` comes from GitHub with the standards. It holds the truss fixtures, with every mode their manuals list:

| Fixture | Modes | Channel chart from |
|---|---|---|
| ACME Blinder Line 10 IP | 55CH | the manual (rev H): every range labelled |
| ACME Pixel Line IP | all 15 (7CH to 125CH) | the manual (rev N). Not in the show: the Blinder Line's cues are carried across |
| Robe iForte | Mode 1 (54 ch, in the show), Mode 2 (56 ch) | the user manual's DMX protocol v1.4 |
| Robe iForte LTX | Mode 1 (54 ch) | the user manual's DMX protocol v1.7. Not in the show, and laid out differently from the iForte on channels 23-31, so the iForte's cues are carried across by function |
| Elation Rayzor Blade L | Standard 28CH (in the show), Pixel 76CH, Pixel Plus 140CH, Extended 188CH | the user manual |
| Ayrton MagicPanel FX | Standard 22CH (in the show), Basic 19CH, Extended 118CH | `MagicPanel-FX_Manual.pdf`, a generic manual that names no maker; its Standard mode matches the show channel for channel |
| Elation Cuepix Blinder WW4 | 1, 2, 4, 5, 7 and 9CH (the show uses 9CH) | the user manual v1.21 |
| Martin MAC Axiom Hybrid | Standard, 23 ch | Open Fixture Library (no manual yet) |
| Elation ZW19 | 14 ch | Open Fixture Library (no manual yet) |
| GLP JDC1 | Normal, 23 ch | Open Fixture Library (no manual yet) |
| Robe MegaPointe | Mode 1 (39 ch, 16-bit, in the show), Mode 2 (34 ch, 8-bit) | Robe's DMX chart, protocol v1.6 |
| Martin MAC Quantum Wash | as in the show | the ONYX show: only the channels the show uses are named (no DMX chart yet) |

Modes other than the one in the show get the show's cues carried across by channel function. A scan picks the mode the fixture is set to.

The DMX view lists one mode per fixture: the mode it ships in (Pixel Line IP: 15CH; iForte: Mode 1; Rayzor Blade L: Standard 28CH, all from the manuals) or, where the manual marks none, the mode the show uses (MagicPanel FX: Standard 22CH; WW4: 9CH; MegaPointe: Mode 1). A fixture a scan finds is listed in whatever mode it is set to. To pick any mode, tick **List every mode** in Settings > Fixture library (remembered).

To fill in a fixture's full chart, double-click its channel names and type the ranges from the manual. Changes are saved to its file in `library/`; **Remove this fixture...** (Settings > Fixture library) deletes it. **Publish...** in Settings > Standards sends the changes to every PC (see above).

To add a fixture that isn't in the library:
- **Add from Open Fixture Library...**: paste the fixture's page address (e.g. `https://open-fixture-library.org/robe/robin-t1-profile`) or type `robe/robin-t1-profile`.
- **Add from a file...**: an OFL JSON download, or a profile saved by this app.

Either way, pick the mode and the words of its RDM name that identify it. Then pick a similar show fixture to carry its cues across.
