"""Fixture profiles: what each DMX channel of a fixture mode does, and what each value range means.

A profile is one JSON file per model and mode in the profiles/ folder. It is filled from, in order of quality:
  * an Open Fixture Library file (open-fixture-library.org, "Download as OFL JSON"): names, roles and ranges
  * the fixture itself over RDM (SLOT_INFO / SLOT_DESCRIPTION): names and roles, no ranges
  * your own edits in the app
Roles ("dimmer", "pan", "gobo_wheel", ...) are what the test macros use, so one macro works on any fixture.
Range actions ("open", "strobe", "slot", "spin", "lamp_on", "lamp_off", "reset") tell macros which value to use.
"""

from __future__ import annotations

import datetime
import json
import os
import re
from dataclasses import asdict, dataclass, field, fields

# role -> (display name, colour at full, colour at zero) the DMX view's faders are a gradient of the two
ROLES = {
    "dimmer": ("Dimmer", "#ffffff", "#000000"),
    "shutter": ("Shutter / strobe", "#fff2a8", "#202020"),
    "red": ("Red", "#ff2020", "#000000"),
    "green": ("Green", "#20e020", "#000000"),
    "blue": ("Blue", "#3050ff", "#000000"),
    "white": ("White", "#ffffff", "#000000"),
    "warm_white": ("Warm white", "#ffd9a0", "#000000"),
    "cool_white": ("Cool white", "#dcecff", "#000000"),
    "amber": ("Amber", "#ffb000", "#000000"),
    "lime": ("Lime", "#c8ff30", "#000000"),
    "uv": ("UV", "#8a2cff", "#000000"),
    "cyan": ("Cyan", "#1ed3ea", "#000000"),
    "magenta": ("Magenta", "#ee2fb4", "#000000"),
    "yellow": ("Yellow", "#ffe22e", "#000000"),
    "cto": ("Colour temperature", "#ffb46b", "#cfe0ff"),
    "hue": ("Hue", "#ff0000", "#ff0000"),
    "saturation": ("Saturation", "#ff3030", "#ffffff"),
    "color_wheel": ("Colour wheel", None, None),
    "gobo_wheel": ("Gobo wheel", None, None),
    "gobo_wheel2": ("Gobo wheel 2", None, None),
    "gobo_rotate": ("Gobo rotation", None, None),
    "prism": ("Prism", None, None),
    "prism_rotate": ("Prism rotation", None, None),
    "effects_wheel": ("Effects wheel", None, None),
    "frost": ("Frost", "#e8e8e8", "#7a7a7a"),
    "iris": ("Iris", "#7a7a7a", "#e8e8e8"),
    "zoom": ("Zoom", "#bdbdbd", "#5a5a5a"),
    "focus": ("Focus", "#bdbdbd", "#5a5a5a"),
    "pan": ("Pan", "#9fc5ff", "#9fc5ff"),
    "tilt": ("Tilt", "#9fe0c0", "#9fe0c0"),
    "speed": ("Speed", "#d0d0d0", "#606060"),
    "control": ("Control / reset", None, None),
    "fx": ("Effects / macros", None, None),
    "other": ("Other", None, None),
}
ADDITIVE = ["red", "green", "blue", "white", "warm_white", "cool_white", "amber", "lime", "uv"]
SUBTRACTIVE = ["cyan", "magenta", "yellow"]
ACTIONS = ["", "open", "closed", "strobe", "slot", "spin", "lamp_on", "lamp_off", "reset"]
ACTION_NAMES = {"": "-", "open": "shutter open", "closed": "shutter closed", "strobe": "strobe",
                "slot": "wheel slot / position", "spin": "rotation / spin", "lamp_on": "lamp on",
                "lamp_off": "lamp off", "reset": "fixture reset"}


@dataclass
class Range:
    start: int
    end: int
    label: str
    action: str = ""

    @property
    def middle(self):
        return (self.start + self.end) // 2


@dataclass
class Channel:
    offset: int                 # 1-based channel within the mode
    name: str
    role: str = "other"
    cell: int = 0               # 0 = whole fixture, 1.. = pixel / cell number
    default: int = 0            # value it sits at when nothing is happening (e.g. pan/tilt 128)
    fine_of: int = 0            # if this is the fine (LSB) half of a 16-bit pair: the coarse channel's offset
    ranges: list = field(default_factory=list)

    def range_at(self, value):
        for r in self.ranges:
            if r.start <= value <= r.end:
                return r
        return None

    def describe(self, value):
        r = self.range_at(value)
        if r:
            return r.label
        return generic_description(self, value)

    def ranges_with(self, action):
        return [r for r in self.ranges if r.action == action]


@dataclass
class Profile:
    manufacturer: str
    model: str
    manufacturer_id: int
    model_id: int
    personality: int
    mode: str
    channels: list
    source: str = ""
    notes: str = ""
    onyx_model: str = ""        # fixture name in onyx_test_macros.json whose cues this profile replays as they are
    macros_from: str = ""       # ...or whose cues are translated to this fixture by channel function
    match: list = field(default_factory=list)   # words in the RDM manufacturer/model text that identify the fixture
    default_mode: bool = False  # the mode the fixture ships in (library fixtures with several modes)
    builtin: bool = False       # from the read-only library folder (not saved in the file)

    def matches(self, manufacturer: str, model: str, key=None) -> int:
        """How well this profile fits a fixture found by RDM (0 = not at all; longer name match = better)."""
        if key and self.manufacturer_id and (self.manufacturer_id, self.model_id) == key:
            return 1000
        text = _flat(f"{manufacturer} {model}")
        return max((len(_flat(m)) for m in self.match if _flat(m) and _flat(m) in text), default=0)

    @property
    def footprint(self):
        return max((c.offset for c in self.channels), default=0)

    @property
    def key(self):
        return (self.manufacturer_id, self.model_id)

    @property
    def title(self):
        mode = f"mode {self.personality} {self.mode}" if self.personality else self.mode
        return f"{self.manufacturer} {self.model} - {mode}".strip(" -")

    def channel(self, offset):
        return next((c for c in self.channels if c.offset == offset), None)

    def fine_for(self, ch: Channel):
        return next((c for c in self.channels if c.fine_of == ch.offset), None)

    def cells(self):
        return sorted({c.cell for c in self.channels if c.cell})

    def by_role(self, role, include_fine=False):
        return [c for c in self.channels if c.role == role and (include_fine or not c.fine_of)]

    def roles(self):
        return {c.role for c in self.channels if not c.fine_of}


def generic_description(ch: Channel, value):
    pct = round(value * 100 / 255)
    if ch.fine_of:
        return f"fine {value}"
    if ch.role in ("pan", "tilt"):
        return "centre" if 126 <= value <= 129 else f"{pct}% of travel"
    if ch.role in ADDITIVE or ch.role in SUBTRACTIVE or ch.role in ("dimmer", "frost", "saturation"):
        return "off" if value == 0 else ("full" if value == 255 else f"{pct}%")
    if ch.role in ("zoom", "focus", "iris", "speed", "cto"):
        return f"{pct}%"
    return f"{value}"


# --- files ---------------------------------------------------------------------

def _flat(text):
    return re.sub(r"[^a-z0-9]", "", str(text).lower())


def profile_filename(p: Profile):
    name = "_".join(x for x in (_flat(p.manufacturer.split()[0] if p.manufacturer else ""), _flat(p.model),
                                _flat(p.mode)) if x)
    return f"{name or 'fixture'}.json"


def profile_to_dict(p: Profile):
    d = asdict(p)
    d.pop("builtin")
    d["manufacturer_id"] = f"0x{p.manufacturer_id:04X}"
    d["model_id"] = f"0x{p.model_id:04X}"
    for c in d["channels"]:
        c["ranges"] = [[r["start"], r["end"], r["label"], r["action"]] for r in c["ranges"]]
    return d


def profile_from_dict(d):
    channels = []
    for c in d.get("channels", []):
        ranges = [Range(int(r[0]), int(r[1]), str(r[2]), str(r[3]) if len(r) > 3 else "") for r in c.get("ranges", [])]
        channels.append(Channel(offset=int(c["offset"]), name=c.get("name", f"Ch {c['offset']}"),
                                role=c.get("role", "other"), cell=int(c.get("cell", 0)),
                                default=int(c.get("default", 0)), fine_of=int(c.get("fine_of", 0)),
                                ranges=sorted(ranges, key=lambda r: r.start)))
    return Profile(manufacturer=d.get("manufacturer", ""), model=d.get("model", ""),
                   manufacturer_id=int(str(d.get("manufacturer_id", 0)), 0),
                   model_id=int(str(d.get("model_id", 0)), 0), personality=int(d.get("personality", 1)),
                   mode=d.get("mode", ""), channels=sorted(channels, key=lambda c: c.offset),
                   source=d.get("source", ""), notes=d.get("notes", ""), onyx_model=d.get("onyx_model", ""),
                   macros_from=d.get("macros_from", ""), match=list(d.get("match", [])),
                   default_mode=bool(d.get("default_mode", False)))


def save_profile(folder, p: Profile):
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, profile_filename(p))
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(profile_to_dict(p), f, indent=1)
    os.replace(tmp, path)
    return path


def load_profiles(folder, builtin=False):
    out = []
    if not os.path.isdir(folder):
        return out
    for name in sorted(os.listdir(folder)):
        if name.lower().endswith(".json"):
            try:
                with open(os.path.join(folder, name), encoding="utf-8") as f:
                    p = profile_from_dict(json.load(f))
                    p.builtin = builtin
                    out.append(p)
            except (OSError, ValueError, KeyError, TypeError):
                continue
    return out


def best_match(profiles, manufacturer, model, key=None, personality=None):
    """The profile for a fixture found by RDM; of a fixture's modes, the one it is set to (personality = mode no.)."""
    scored = [(p.matches(manufacturer, model, key), p) for p in profiles]
    # the mode only decides between modes of a fixture that matched: on its own it says nothing
    scored = [(score + (0.5 if personality and p.personality == personality else 0), p) for score, p in scored if score]
    return max(scored, key=lambda x: x[0])[1] if scored else None


def load_profile_file(path):
    """A profile saved by this app, or an Open Fixture Library fixture file. Returns [Profile]."""
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    if isinstance(data, dict) and "channels" in data and "modes" not in data:
        return [profile_from_dict(data)]
    if isinstance(data, dict) and "modes" in data and "availableChannels" in data:
        return profiles_from_ofl(data)
    raise ValueError("not a fixture profile from this app or an Open Fixture Library fixture file")



_CELL_RE = re.compile(r"(?:cell|pixel|seg(?:ment)?|zone|px|led)\s*#?\s*(\d+)", re.I)


def role_from_name(name: str):
    n = name.lower()
    table = [("pan", "pan"), ("tilt", "tilt"), ("dim", "dimmer"), ("intens", "dimmer"), ("master", "dimmer"),
             ("strob", "shutter"), ("shutter", "shutter"), ("red", "red"), ("green", "green"), ("blue", "blue"),
             ("warm", "warm_white"), ("cool", "cool_white"), ("cold", "cool_white"), ("white", "white"),
             ("amber", "amber"), ("lime", "lime"), ("uv", "uv"), ("cyan", "cyan"), ("magenta", "magenta"),
             ("yellow", "yellow"), ("cto", "cto"), ("ctc", "cto"), ("temp", "cto"), ("hue", "hue"),
             ("sat", "saturation"), ("colo", "color_wheel"), ("gobo", "gobo_wheel"), ("prism", "prism"),
             ("frost", "frost"), ("iris", "iris"), ("zoom", "zoom"), ("focus", "focus"), ("speed", "speed"),
             ("control", "control"), ("reset", "control"), ("lamp", "control"), ("macro", "fx"),
             ("effect", "fx"), ("fx", "fx"), ("program", "fx"), (" r", "red"), (" g", "green"), (" b", "blue"),
             (" w", "white")]
    padded = " " + re.sub(r"[^a-z0-9]+", " ", n) + " "
    for word, role in table:
        if word.startswith(" "):
            if f"{word} " in padded:
                return role
        elif word in n:
            return role
    return "other"


# --- from Open Fixture Library JSON ---------------------------------------------

_OFL_COLORS = {"red": "red", "green": "green", "blue": "blue", "cyan": "cyan", "magenta": "magenta",
               "yellow": "yellow", "amber": "amber", "white": "white", "warm white": "warm_white",
               "cold white": "cool_white", "uv": "uv", "lime": "lime"}


def _ofl_wheel_role(name: str, wheel_names):
    n = name.lower()
    if "gobo" in n:
        gobo_wheels = [w for w in wheel_names if "gobo" in w.lower()]
        return "gobo_wheel2" if len(gobo_wheels) > 1 and gobo_wheels.index(name) > 0 else "gobo_wheel"
    if "colo" in n:
        return "color_wheel"
    if "prism" in n:
        return "prism"
    return "effects_wheel"


def _ofl_role(channel_name, caps, wheel_names):
    types = [c.get("type") for c in caps if c.get("type") != "NoFunction"]
    if not types:
        return role_from_name(channel_name)
    cap = next(c for c in caps if c.get("type") != "NoFunction")
    t = cap["type"]
    if t == "Intensity":
        return "dimmer"
    if t == "ColorIntensity":
        return _OFL_COLORS.get(str(cap.get("color", "")).lower(), "other")
    if t in ("ShutterStrobe", "StrobeSpeed", "StrobeDuration"):
        return "shutter"
    if t in ("Pan", "PanContinuous"):
        return "pan"
    if t in ("Tilt", "TiltContinuous"):
        return "tilt"
    if t in ("WheelSlot", "WheelShake", "WheelSlotRotation", "WheelRotation"):
        wheel = cap.get("wheel") or channel_name
        if isinstance(wheel, list):
            wheel = wheel[0]
        role = _ofl_wheel_role(wheel, wheel_names)
        if all(x in ("WheelRotation", "WheelSlotRotation") for x in types):
            return {"gobo_wheel": "gobo_rotate", "gobo_wheel2": "gobo_rotate", "prism": "prism_rotate"}.get(
                role, role)
        return role
    simple = {"Prism": "prism", "PrismRotation": "prism_rotate", "Frost": "frost", "Iris": "iris",
              "Zoom": "zoom", "Focus": "focus", "ColorTemperature": "cto", "ColorPreset": "color_wheel",
              "Maintenance": "control", "PanTiltSpeed": "speed", "Speed": "speed", "Effect": "fx",
              "EffectSpeed": "fx", "EffectDuration": "fx", "EffectParameter": "fx", "SoundSensitivity": "fx",
              "BeamAngle": "zoom", "BladeInsertion": "other", "Rotation": "other", "Fog": "other"}
    return simple.get(t, role_from_name(channel_name))


def _span(cap, key, unit=""):
    if key in cap:
        return f"{cap[key]}{unit}"
    a, b = cap.get(key + "Start"), cap.get(key + "End")
    if a is None:
        return ""
    return f"{a}{unit}" if a == b else f"{a}{unit} to {b}{unit}"


def _ofl_label(cap, wheels, channel_name=""):
    t = cap.get("type", "")
    comment = cap.get("comment", "")
    if t == "NoFunction":
        return comment or "no function"
    if t == "WheelSlot" or t == "WheelShake":
        wheel = cap.get("wheel") or channel_name
        names = []
        for n in (cap.get("slotNumber"), cap.get("slotNumberStart"), cap.get("slotNumberEnd")):
            if n is None:
                continue
            w = wheels.get(wheel if isinstance(wheel, str) else "", {})
            slots = w.get("slots", [])
            idx = int(float(n)) - 1
            if 0 <= idx < len(slots) and float(n).is_integer():
                s = slots[idx]
                names.append(s.get("name") or s.get("type", ""))
        base = comment or " / ".join(dict.fromkeys(n for n in names if n)) or f"slot {_span(cap, 'slotNumber')}"
        if t == "WheelShake":
            base += " shake"
        return base
    if t == "ShutterStrobe":
        effect = cap.get("shutterEffect", "")
        speed = _span(cap, "speed")
        text = {"Open": "Open", "Closed": "Closed"}.get(effect, f"{effect} {speed}".strip())
        if cap.get("randomTiming"):
            text += " random"
        return f"{text} {comment}".strip()
    if t == "ColorIntensity":
        return f"{cap.get('color', '')} {_span(cap, 'brightness')}".strip()
    if t == "Intensity":
        return f"Dimmer {_span(cap, 'brightness')}".strip()
    if comment:
        return comment
    bits = [t]
    for key in ("angle", "speed", "brightness", "distance", "colorTemperature", "parameter", "time",
                "insertion", "frostIntensity", "openPercent", "duration", "effectName", "fogOutput"):
        s = _span(cap, key)
        if s:
            bits.append(s)
    if cap.get("hold"):
        bits.append(f"hold {cap['hold']}")
    return " ".join(str(b) for b in bits)


def _ofl_action(cap, label):
    t = cap.get("type", "")
    text = (label + " " + str(cap.get("comment", ""))).lower()
    if t == "ShutterStrobe":
        effect = cap.get("shutterEffect", "")
        return {"Open": "open", "Closed": "closed"}.get(effect, "strobe")
    if t == "Maintenance" or "reset" in text or "lamp" in text:
        if "lamp" in text and "off" in text:
            return "lamp_off"
        if "lamp" in text and ("on" in text or "strike" in text):
            return "lamp_on"
        if "reset" in text:
            return "reset"
        return ""
    if t in ("WheelSlot", "WheelShake") or (t == "Prism" and "fx" not in text):
        return "slot"
    if t in ("WheelRotation", "WheelSlotRotation", "PrismRotation", "Rotation") and \
            ("speed" in cap or "speedStart" in cap):
        return "spin"
    return ""


def _expand_mode_channels(fixture, mode):
    """Yield (channel key, cell number) for a mode, expanding OFL matrix inserts."""
    matrix = fixture.get("matrix", {})
    keys = []
    if "pixelKeys" in matrix:
        for layer in matrix["pixelKeys"]:
            for row in layer:
                keys += [k for k in row if k]
    elif "pixelCount" in matrix:
        x, y, z = (list(matrix["pixelCount"]) + [1, 1, 1])[:3]
        keys = [f"({i}, {j}, {k})" for k in range(1, z + 1) for j in range(1, y + 1) for i in range(1, x + 1)]
    groups = {g: v for g, v in (matrix.get("pixelGroups") or {}).items()}
    for entry in mode.get("channels", []):
        if entry is None:
            yield None, 0
        elif isinstance(entry, str):
            yield entry, 0
        elif isinstance(entry, dict) and entry.get("insert") == "matrixChannels":
            repeat = entry.get("repeatFor")
            if isinstance(repeat, list):
                pixels = repeat
            elif repeat == "eachPixelGroup":
                pixels = list(groups)
            elif repeat in ("eachPixelABC",):
                pixels = sorted(keys)
            else:
                pixels = list(keys)
            templates = entry.get("templateChannels", [])
            order = entry.get("channelOrder", "perPixel")
            pairs = ([(p, t) for p in pixels for t in templates] if order == "perPixel"
                     else [(p, t) for t in templates for p in pixels])
            for pixel, tmpl in pairs:
                cell = pixels.index(pixel) + 1
                yield (None if tmpl is None else tmpl.replace("$pixelKey", str(pixel))), cell


def profiles_from_ofl(data: dict, manufacturer_name="", mfr_id=0, model_id=0):
    """Returns [Profile] - one per mode in the OFL file (personality = mode index + 1)."""
    available = dict(data.get("availableChannels", {}))
    for tmpl_name, tmpl in (data.get("templateChannels") or {}).items():
        available.setdefault(tmpl_name, tmpl)
    wheels = data.get("wheels", {})
    wheel_names = list(wheels)
    fine_alias = {}
    for key, ch in list(available.items()):
        for i, alias in enumerate(ch.get("fineChannelAliases", []), 1):
            fine_alias[alias] = (key, i)

    def resolve(name):
        if name in available:
            return available[name], name
        if "$pixelKey" not in name:
            for tmpl_name, tmpl in (data.get("templateChannels") or {}).items():
                pattern = "^" + re.escape(tmpl_name).replace(re.escape("$pixelKey"), "(.+)") + "$"
                if re.match(pattern, name):
                    return tmpl, tmpl_name
        return None, name

    model_name = data.get("name", "")
    out = []
    for index, mode in enumerate(data.get("modes", []), 1):
        channels, offset_of = [], {}
        for offset, (key, cell) in enumerate(_expand_mode_channels(data, mode), 1):
            if key is None:
                channels.append(Channel(offset=offset, name="(unused)", cell=cell))
                continue
            if key in fine_alias:
                coarse_key, _byte = fine_alias[key]
                coarse = offset_of.get(coarse_key)
                ch_def = available.get(coarse_key, {})
                caps = ch_def.get("capabilities") or [ch_def.get("capability", {})]
                channels.append(Channel(offset=offset, name=key, role=_ofl_role(coarse_key, caps, wheel_names),
                                        cell=cell, fine_of=coarse or 0))
                continue
            ch_def, base = resolve(key)
            if ch_def is None:
                # a template fine alias such as "Red fine 3"
                channels.append(Channel(offset=offset, name=key, role=role_from_name(key), cell=cell))
                continue
            caps = ch_def.get("capabilities") or ([ch_def["capability"]] if "capability" in ch_def else [])
            fine = bool(ch_def.get("fineChannelAliases"))
            ranges = []
            for cap in caps:
                lo, hi = cap.get("dmxRange", [0, 255])
                if fine and hi > 255:
                    lo, hi = lo // 256, hi // 256
                label = _ofl_label(cap, wheels, base)
                ranges.append(Range(int(lo), int(hi), label, _ofl_action(cap, label)))
            role = _ofl_role(key, caps, wheel_names)
            default = ch_def.get("defaultValue", 128 if role in ("pan", "tilt") else 0)
            if isinstance(default, str):
                default = int(float(default.rstrip("%")) * 2.55) if default.endswith("%") else 0
            if fine and default > 255:
                default //= 256
            offset_of[key] = offset
            channels.append(Channel(offset=offset, name=key, role=role, cell=cell, default=int(default),
                                    ranges=ranges))
        # fine aliases listed before their coarse channel
        for c in channels:
            if c.fine_of == 0 and c.name in fine_alias:
                c.fine_of = offset_of.get(fine_alias[c.name][0], 0)
        p = Profile(manufacturer_name or data.get("manufacturerKey", ""), model_name, mfr_id, model_id, index,
                    mode.get("name", f"Mode {index}"), channels,
                    source=f"Open Fixture Library {datetime.date.today().isoformat()}")
        apply_known_controls(p)
        out.append(p)
    return out


def load_ofl_file(path):
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    if "modes" not in data or "availableChannels" not in data:
        raise ValueError("not an Open Fixture Library fixture file (no 'modes' / 'availableChannels')")
    return data


def show_role(name: str):
    """Role and cell for a channel name used in the ONYX show, e.g. 'Red (cell 3)', 'Gobo 1 Ind', 'Green Fine'."""
    m = re.match(r"^(.*?)\s*\(cell (\d+)\)$", name)
    base, cell = (m.group(1), int(m.group(2))) if m else (name, 0)
    low = base.lower()
    if low.endswith(" fine"):
        return role_from_name(base[:-5]), cell, True
    if " ind" in low or "rot" in low:
        if "gobo" in low:
            return "gobo_rotate", cell, False
        if "prism" in low:
            return "prism_rotate", cell, False
    if low.startswith("intensity") or low == "int macro":
        return ("dimmer" if low.startswith("intensity") else "fx"), cell, False
    if low.startswith("strobe dur") or low.startswith("strobe spd"):
        return "speed", cell, False
    if low in ("color", "color 1", "color 2"):
        return "color_wheel", cell, False
    if low.startswith("gobo 2"):
        return "gobo_wheel2", cell, False
    if low.startswith("tilt"):
        return "tilt", cell, False
    return role_from_name(base), cell, False


def adopt_profile(template: Profile, key, personality, manufacturer, model, mode):
    """Give an imported profile the RDM identity of the fixture on the truss."""
    template.manufacturer_id, template.model_id = key
    template.personality = personality
    template.manufacturer = manufacturer or template.manufacturer
    template.model = model or template.model
    if mode:
        template.notes = (template.notes + f" imported mode '{template.mode}'").strip()
        template.mode = mode
    return template


# --- control channel values from the ONYX test show (ONYX_MACROS_FOR_CLAUDE.md) ----------------

KNOWN_CONTROLS = [
    # (model name contains, control channel, lamp on, lamp off, reset)
    ("megapointe", 6, 134, 234, 204),
    ("iforte", 6, None, None, 204),
    ("spikie", 8, None, None, 204),
    ("axiom", 23, 42, 48, 12),
    ("quantum wash", 17, None, None, 12),
    ("aura", 8, None, None, 12),
    ("zw19", 14, None, None, 204),
    ("rayzor blade", 10, None, None, 82),
    ("magicpanel", 22, None, None, 82),
    ("jdc1", 7, None, None, 255),
]


def apply_known_controls(p: Profile):
    """If this is a fixture from the ONYX test show and its control channel has no lamp/reset values yet, add them.
    The channel numbers are for the modes patched in that show, so only use them if that channel is a control
    channel in this profile too."""
    name = f"{p.manufacturer} {p.model}".lower()
    for pattern, offset, on, off, reset in KNOWN_CONTROLS:
        if pattern not in name:
            continue
        ch = p.channel(offset)
        if ch is None or ch.role not in ("control", "other") or any(r.action for r in ch.ranges):
            return
        ch.role = "control"
        for value, action, label in ((on, "lamp_on", "Lamp on"), (off, "lamp_off", "Lamp off"),
                                     (reset, "reset", "Reset all")):
            if value is not None and not ch.range_at(value):
                ch.ranges.append(Range(value, value, f"{label} (hold)", action))
        ch.ranges.sort(key=lambda r: r.start)
        return


# --- editing helpers --------------------------------------------------------------

def format_ranges(ranges):
    """One range per line: '0-7 Open [open]'."""
    lines = []
    for r in ranges:
        span = f"{r.start}" if r.start == r.end else f"{r.start}-{r.end}"
        lines.append(f"{span} {r.label}" + (f" [{r.action}]" if r.action else ""))
    return "\n".join(lines)


_RANGE_LINE = re.compile(r"^\s*(\d{1,3})\s*(?:[-–]\s*(\d{1,3}))?\s*[:=]?\s*(.*?)\s*(?:\[(\w*)\])?\s*$")


def parse_ranges(text):
    """Inverse of format_ranges. Raises ValueError naming the bad line."""
    out = []
    for n, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        m = _RANGE_LINE.match(line)
        if not m:
            raise ValueError(f"line {n}: start with a value or range, like '0-7 Open'")
        a = int(m.group(1))
        b = int(m.group(2)) if m.group(2) else a
        action = (m.group(4) or "").lower()
        if not (0 <= a <= 255 and 0 <= b <= 255) or b < a:
            raise ValueError(f"line {n}: values must be 0-255, low to high")
        if action not in ACTIONS:
            raise ValueError(f"line {n}: unknown action [{action}] - use one of: {', '.join(a for a in ACTIONS if a)}")
        out.append(Range(a, b, m.group(3) or f"{a}-{b}", action))
    out.sort(key=lambda r: r.start)
    for prev, cur in zip(out, out[1:]):
        if cur.start <= prev.end:
            raise ValueError(f"ranges {prev.start}-{prev.end} and {cur.start}-{cur.end} overlap")
    return out
