"""The test macros from the ONYX show (onyx_test_macros.json, extracted from simontest.OnyxShow).

Each macro number is one cuelist of that show. For a fixture, a macro's cues come from (first that exists):

1. the show's own cues for the fixture (profile.onyx_model): exact DMX values and FX, replayed with ONYX tracking;
2. the show's cues for another fixture (profile.macros_from), carried across by channel function: dimmer to
   dimmer, red to red in the same cell, pan to pan... Wheel, gobo and control values mean different things on
   every fixture, so those are not copied; shutter values are mapped open-to-open and strobe-to-strobe.

Otherwise the macro is not available for that fixture. LAMP ON and LAMP OFF come from the fixture's own channel
chart instead, when it has them (lamp_cues), and so does the MegaPointe's RESET ALL (reset_cues).
"""

from __future__ import annotations

import json
import os
import re

import dmx_output as dmx
import fixture_profiles as fp

# The ONYX test show's cuelists (used for the button names when the show file is missing).
DEFAULT_NAMES = {1: "LAMP ON", 2: "LAMP OFF", 3: "RESET ALL", 4: "PAN/TILT TEST", 5: "DIMMER TEST",
                 6: "COLOR TEST", 7: "GOBO TEST", 8: "BEAM TEST", 9: "DIMMER", 10: "STROBE", 11: "ZOOM",
                 12: "FOCUS", 13: "GOBO", 14: "PAN", 15: "TILT", 16: "RGB", 17: "PIXEL TEST"}

LAMP_MACROS = {1: "lamp_on", 2: "lamp_off"}  # macro number -> the range action it sends
LAMP_HOLD = 10.0  # seconds, as in the show; the MegaPointe needs the value and a closed shutter for at least 3
RESET_MACRO = 3
CLOSED_FOR_RESET = {("Robe", "MegaPointe")}  # their chart wants the shutter closed for a reset; the show leaves it open

# Channel functions whose values mean the same on every fixture, so they can be copied across.
COPYABLE = set(fp.ADDITIVE) | set(fp.SUBTRACTIVE) | {"dimmer", "cto", "pan", "tilt", "zoom", "focus", "frost",
                                                      "iris", "saturation", "hue"}


class OnyxShow:
    def __init__(self, data: dict, path: str = ""):
        self.path = path
        self.cuelists = sorted(data.get("cuelists", []), key=lambda c: c.get("number", 0))
        self.channel_names = {}     # show fixture -> {offset: channel name in the show}
        for cl in self.cuelists:
            for cue in cl.get("cues", []):
                for f in cue.get("fixtures", []):
                    names = self.channel_names.setdefault(f["onyx_name"], {})
                    for name, v in f.get("channels", {}).items():
                        names[v["offset"]] = name
        self.models = sorted(self.channel_names, key=str.lower)

    @property
    def names(self):
        return {c["number"]: c.get("name", "") for c in self.cuelists}

    def cuelist(self, number):
        return next((c for c in self.cuelists if c.get("number") == number), None)

    def cues_for(self, cuelist: dict, model: str):
        """dmx_output.Cue list for one show fixture, or [] if the show has nothing for it in this cuelist."""
        cues = sorted(cuelist.get("cues", []), key=lambda c: c.get("row", 0))
        if not any(f["onyx_name"] == model for c in cues for f in c.get("fixtures", [])):
            return []
        tracked = {}
        out = []
        for i, cue in enumerate(cues):
            units = sorted((f for f in cue.get("fixtures", []) if f["onyx_name"] == model),
                           key=lambda f: f.get("fixture_no", 0))
            if units:  # every unit of a model gets the same values in this show; use the first
                for v in units[0]["channels"].values():
                    state = tracked.setdefault(v["offset"], [None, None, v.get("bits", 8)])
                    if "dmx" in v:
                        state[0] = v["dmx"]
                    if "fx" in v:
                        state[1] = v["fx"] if v["fx"].get("size") else None
            command = (cue.get("onyx_command") or "").upper()
            follow = None
            if i + 1 < len(cues):  # ONYX stores "follow after N s" on the cue that is triggered
                m = re.search(r"follow after ([\d.]+)", cues[i + 1].get("trigger", ""))
                follow = float(m.group(1)) if m else None
            out.append(dmx.Cue(
                name=cue.get("name") or f"Cue {cue.get('row', i + 1)}", follow=follow,
                home_others=command.startswith("REL ALL"),
                raw={off: tuple(s) for off, s in tracked.items()},
                # "REL ALL NormalRelease EXCEPT IL 24" lets go of the other cues, not of this one
                release=command.startswith(("RELEASE ", "REL THIS"))))
        return out


def load_show(path):
    if not path or not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as f:
        return OnyxShow(json.load(f), path)


# --- carrying cues across to another fixture -------------------------------------------------

def _action_fraction(profile: fp.Profile | None, offset: int, value: int):
    """(action, position 0..1 inside that range) for a shutter value on a known fixture."""
    ch = profile.channel(offset) if profile else None
    r = ch.range_at(value) if ch else None
    if r is None:
        return "open", 0.5
    span = max(r.end - r.start, 1)
    return (r.action or "open"), (value - r.start) / span


def _shutter_value(target: fp.Channel, action: str, fraction: float):
    ranges = [r for r in target.ranges if r.action == action] or [r for r in target.ranges if r.action == "open"]
    if not ranges:
        return None
    r = ranges[0]
    return round(r.start + fraction * (r.end - r.start))


def translate(cues, source_names: dict, profile: fp.Profile, source_profile: fp.Profile | None = None):
    """Show cues for one fixture -> cues for another fixture, matching channels by function and cell."""
    mapping = {}  # source offset -> [(target channel, kind)]
    for offset, name in source_names.items():
        role, cell, fine = fp.show_role(name)
        if fine:
            continue
        if role == "shutter":
            targets = [c for c in profile.by_role("shutter") if c.ranges and c.cell == cell] or \
                      [c for c in profile.by_role("shutter") if c.ranges]
            mapping[offset] = [(c, "shutter") for c in targets[:1]]
        elif role in COPYABLE:
            targets = [c for c in profile.by_role(role) if c.cell == cell]
            if not targets and cell == 0:
                targets = profile.by_role(role)  # a whole-fixture value drives every cell
            mapping[offset] = [(c, "level") for c in targets]
    out = []
    for cue in cues:
        raw = {}
        for offset, (value, fx, bits) in (cue.raw or {}).items():
            for target, kind in mapping.get(offset, []):
                if kind == "shutter":
                    if value is None:
                        continue
                    action, fraction = _action_fraction(source_profile, offset, value)
                    v = _shutter_value(target, action, fraction)
                    if v is not None:
                        raw[target.offset] = (v, None, 8)
                    continue
                fine = profile.fine_for(target)
                wide_target = fine is not None and fine.offset == target.offset + 1
                if bits == 16 and not wide_target:
                    value = None if value is None else value // 257
                elif bits != 16 and wide_target:
                    value = None if value is None else value * 257
                raw[target.offset] = (value, fx, 16 if wide_target else 8)
        out.append(dmx.Cue(cue.name, follow=cue.follow, home_others=cue.home_others, raw=raw,
                           release=cue.release))
    if not any(c.raw for c in out):
        return []
    return out


def _held_with_shutter_closed(profile: fp.Profile, action: str, name: str, home_others=False):
    """Cues that hold the chart's value for an action with the shutter closed, or None if the chart has none."""
    raw = {}
    for ch in profile.channels:
        for r in ch.ranges:
            if r.action == action or (ch.role == "shutter" and r.action == "closed"):
                raw.setdefault(ch.offset, (r.middle, None, 8))
    if not any(r.action == action for ch in profile.channels for r in ch.ranges):
        return None
    return [dmx.Cue(name, follow=LAMP_HOLD, home_others=home_others, raw=raw), dmx.Cue("Off Cue", release=True)]


def lamp_cues(profile: fp.Profile, action: str):
    """LAMP ON or LAMP OFF from the chart, or None. Robe fixtures ignore lamp commands while the shutter is open."""
    return _held_with_shutter_closed(profile, action, "Lamp On" if action == "lamp_on" else "Lamp Off")


def reset_cues(profile: fp.Profile):
    """RESET ALL for a fixture that ignores the show's version, or None if that one is fine."""
    if (profile.manufacturer, profile.model) not in CLOSED_FOR_RESET:
        return None
    return _held_with_shutter_closed(profile, "reset", "RESET", home_others=True)


# --- the macro list for a fixture -------------------------------------------------------------

def macro_names(show: OnyxShow | None):
    names = dict(DEFAULT_NAMES)
    if show:
        names.update(show.names)
    return dict(sorted(names.items()))


def macros_for(profile: fp.Profile | None, show: OnyxShow | None, library=()):
    """[(Macro, source)] for every macro number. source: 'ONYX show', 'from <fixture>' or ''
    (not available - Macro.unavailable says why)."""
    out = []
    source_profile = next((p for p in library if profile and profile.macros_from
                           and p.onyx_model == profile.macros_from), None)
    for number, name in macro_names(show).items():
        cl = show.cuelist(number) if show else None
        full = (cl or {}).get("full_name", name)
        cues, source, why = [], "", ""
        charted = None
        if profile and number in LAMP_MACROS:
            charted = lamp_cues(profile, LAMP_MACROS[number])
        elif profile and number == RESET_MACRO:
            charted = reset_cues(profile)
        if profile is None:
            why = "no fixture chosen"
        elif charted:
            cues, source = charted, "channel chart"
        elif show is None:
            why = "onyx_test_macros.json not found"
        elif cl is None:
            why = "not in the ONYX show"
        elif profile.onyx_model:
            cues, source = show.cues_for(cl, profile.onyx_model), "ONYX show"
            if not cues:
                why = "the ONYX show doesn't use this fixture in this macro"
        elif profile.macros_from:
            src = show.cues_for(cl, profile.macros_from)
            cues = translate(src, show.channel_names.get(profile.macros_from, {}), profile, source_profile)
            source = f"from {profile.macros_from.split('(')[0].strip()}"
            if not cues:
                why = ("the show doesn't use that fixture in this macro" if not src else
                       "none of the channels it uses (wheels, gobos, control...) can be carried across")
        else:
            why = "not set up for this fixture - pick a show fixture to copy its macros from"
        if not cues:
            source = ""
        description = f"{full}: " + (", ".join(c.name for c in cues) if cues else why)
        macro = dmx.Macro(number, name, description, build=lambda _p, cues=cues: list(cues), unavailable=why,
                          on_top=bool(charted))  # a cue started meanwhile must not open the shutter
        out.append((macro, source))
    return out
