"""Tests for DMX output, fixture profiles and the test macros."""

import os
import socket
import struct
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

import dmx_output as dmx  # noqa: E402
import fixture_profiles as fp  # noqa: E402
import onyx_macros as om  # noqa: E402


def moving_head():
    """A small spot: dimmer, shutter, pan/tilt 16-bit, gobo wheel, gobo rotation, control."""
    ch = fp.Channel
    R = fp.Range
    return fp.Profile("Test", "Spot", 0x1234, 0x0001, 1, "Basic", [
        ch(1, "Dimmer", "dimmer"),
        ch(2, "Shutter", "shutter", default=0, ranges=[R(0, 7, "Closed", "closed"), R(8, 15, "Open", "open"),
                                                       R(16, 131, "Strobe slow-fast", "strobe")]),
        ch(3, "Pan", "pan", default=128), ch(4, "Pan fine", "pan", fine_of=3),
        ch(5, "Tilt", "tilt", default=128), ch(6, "Tilt fine", "tilt", fine_of=5),
        ch(7, "Gobo", "gobo_wheel", ranges=[R(0, 9, "Open", "slot"), R(10, 19, "Gobo 1", "slot"),
                                            R(20, 29, "Gobo 2", "slot"), R(30, 255, "Scroll", "spin")]),
        ch(8, "Gobo rot", "gobo_rotate", ranges=[R(0, 127, "Index"), R(128, 255, "Spin", "spin")]),
        ch(9, "Control", "control", ranges=[R(0, 99, "Nothing"), R(134, 134, "Lamp on", "lamp_on"),
                                            R(200, 204, "Reset", "reset")]),
        ch(10, "Red", "red"), ch(11, "Green", "green"), ch(12, "Blue", "blue"),
    ])


def pixel_bar(cells=3):
    chans, n = [], 1
    for c in range(1, cells + 1):
        for role in ("red", "green", "blue"):
            chans.append(fp.Channel(n, f"{role} {c}", role, cell=c))
            n += 1
    return fp.Profile("Test", "Bar", 0x1234, 0x0002, 1, "Pixel", chans)


class FakeClock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


class ArtDmxTests(unittest.TestCase):
    def test_packet_layout(self):
        pkt = dmx.build_artdmx(net=1, sub_uni=0x23, sequence=7, data=bytes([1, 2, 3]))
        self.assertEqual(pkt[:8], b"Art-Net\x00")
        self.assertEqual(struct.unpack("<H", pkt[8:10])[0], 0x5000)
        self.assertEqual((pkt[10], pkt[11], pkt[12], pkt[14], pkt[15]), (0, 14, 7, 0x23, 1))
        self.assertEqual(struct.unpack(">H", pkt[16:18])[0], 4)  # padded to an even length
        self.assertEqual(pkt[18:], bytes([1, 2, 3, 0]))

    def test_universe_text(self):
        self.assertEqual(dmx.parse_universe("0:0:1"), 1)
        self.assertEqual(dmx.parse_universe("1:2:3"), 0x123)
        self.assertEqual(dmx.parse_universe("5"), 5)
        with self.assertRaises(ValueError):
            dmx.parse_universe("0:16:0")

    def test_sender_sends_frames_and_blackout(self):
        rx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        rx.bind(("127.0.0.1", 0))
        rx.settimeout(2)
        frame = bytes([255, 128]) + bytes(510)
        sender = dmx.DmxSender([dmx.Target("127.0.0.1", 0x0102)], lambda: frame, "127.0.0.1",
                               rx.getsockname()[1]).start()
        try:
            pkt, _ = rx.recvfrom(1024)
        finally:
            sender.stop(blackout=True)
        self.assertEqual((pkt[14], pkt[15]), (0x02, 0x01))
        self.assertEqual(pkt[18:20], bytes([255, 128]))
        last = None
        try:
            while True:
                last, _ = rx.recvfrom(1024)
        except socket.timeout:
            pass
        rx.close()
        self.assertEqual(last[18:], bytes(512), "stopping must leave the node at zero")


class ProfileTests(unittest.TestCase):
    def test_save_load_round_trip(self):
        p = moving_head()
        with tempfile.TemporaryDirectory() as d:
            fp.save_profile(d, p)
            (back,) = fp.load_profiles(d)
        self.assertEqual(fp.profile_to_dict(back), fp.profile_to_dict(p))

    def test_range_text(self):
        ranges = fp.parse_ranges("0-7 Open [open]\n8 - 127 Strobe slow to fast [strobe]\n200 Reset [reset]\n")
        self.assertEqual([(r.start, r.end, r.label, r.action) for r in ranges],
                         [(0, 7, "Open", "open"), (8, 127, "Strobe slow to fast", "strobe"), (200, 200, "Reset",
                                                                                              "reset")])
        self.assertEqual(fp.parse_ranges(fp.format_ranges(ranges)), ranges)
        for bad in ("0-300 x", "5-3 x", "0-9 a\n5-12 b", "0-9 x [explode]", "hello"):
            with self.assertRaises(ValueError, msg=bad):
                fp.parse_ranges(bad)

    def test_known_onyx_control_values(self):
        chans = [fp.Channel(i, f"Ch {i}", "control" if i == 6 else "other") for i in range(1, 9)]
        p = fp.Profile("Robe", "MegaPointe", 1, 2, 1, "Mode 1", chans)
        fp.apply_known_controls(p)
        self.assertEqual({r.action: r.start for r in p.channel(6).ranges},
                         {"lamp_on": 134, "lamp_off": 234, "reset": 204})

    def test_open_fixture_library_import(self):
        data = {
            "name": "Spot 1", "wheels": {"Gobo Wheel": {"slots": [{"type": "Open"},
                                                                  {"type": "Gobo", "name": "Star"}]}},
            "availableChannels": {
                "Dimmer": {"capability": {"type": "Intensity"}},
                "Shutter": {"capabilities": [
                    {"dmxRange": [0, 9], "type": "ShutterStrobe", "shutterEffect": "Closed"},
                    {"dmxRange": [10, 19], "type": "ShutterStrobe", "shutterEffect": "Open"},
                    {"dmxRange": [20, 255], "type": "ShutterStrobe", "shutterEffect": "Strobe",
                     "speedStart": "slow", "speedEnd": "fast"}]},
                "Pan": {"fineChannelAliases": ["Pan fine"], "defaultValue": 32768,
                        "capability": {"type": "Pan", "angleStart": "0deg", "angleEnd": "540deg"}},
                "Gobo Wheel": {"capabilities": [
                    {"dmxRange": [0, 9], "type": "WheelSlot", "slotNumber": 1},
                    {"dmxRange": [10, 19], "type": "WheelSlot", "slotNumber": 2},
                    {"dmxRange": [20, 255], "type": "WheelRotation", "speedStart": "slow CW",
                     "speedEnd": "fast CW"}]},
                "Control": {"capabilities": [
                    {"dmxRange": [0, 199], "type": "NoFunction"},
                    {"dmxRange": [200, 209], "type": "Maintenance", "comment": "Reset"},
                    {"dmxRange": [210, 255], "type": "Maintenance", "comment": "Lamp on"}]},
            },
            "templateChannels": {"Red $pixelKey": {"capability": {"type": "ColorIntensity", "color": "Red"}}},
            "matrix": {"pixelKeys": [[["A", "B"]]]},
            "modes": [
                {"name": "Standard", "channels": ["Dimmer", "Shutter", "Pan", "Pan fine", "Gobo Wheel", "Control",
                                                  {"insert": "matrixChannels", "repeatFor": "eachPixelABC",
                                                   "channelOrder": "perPixel", "templateChannels": ["Red $pixelKey"]}]},
                {"name": "Basic", "channels": ["Dimmer"]},
            ]}
        std, basic = fp.profiles_from_ofl(data, "Maker")
        self.assertEqual((std.mode, std.footprint, basic.footprint), ("Standard", 8, 1))
        roles = [c.role for c in std.channels]
        self.assertEqual(roles, ["dimmer", "shutter", "pan", "pan", "gobo_wheel", "control", "red", "red"])
        self.assertEqual(std.channel(4).fine_of, 3)
        self.assertEqual(std.channel(3).default, 128)
        self.assertEqual([r.action for r in std.channel(2).ranges], ["closed", "open", "strobe"])
        gobo = std.channel(5).ranges
        self.assertEqual([r.label for r in gobo[:2]], ["Open", "Star"])
        self.assertEqual([r.action for r in gobo], ["slot", "slot", "spin"])
        self.assertEqual([r.action for r in std.channel(6).ranges], ["", "reset", "lamp_on"])
        self.assertEqual([(c.name, c.cell) for c in std.channels[6:]], [("Red A", 1), ("Red B", 2)])
        self.assertEqual(std.channel(2).describe(15), "Open")


class OnyxReplayTests(unittest.TestCase):
    SHOW = {"cuelists": [
        {"number": 1, "name": "LAMP ON", "full_name": "LAMP ON (10 Seconds/Toggle)", "cues": [
            {"row": 1, "name": "Lamp On", "trigger": "manual go", "onyx_command": None, "fixtures": [
                {"fixture_no": 1, "model": "x", "onyx_name": "Maker Spot 7 (1/Mode1)",
                 "channels": {"Control": {"offset": 9, "bits": 8, "dmx": 134}}}]},
            {"row": 2, "name": "Off Cue", "trigger": "follow after 10.00s", "onyx_command": "RELEASE IntList 22",
             "fixtures": []}]},
        {"number": 5, "name": "DIMMER TEST", "full_name": "DIMMER TEST (TOGGLE)", "cues": [
            {"row": 1, "name": "Dimmer Test", "trigger": "manual go", "onyx_command": None, "fixtures": [
                {"fixture_no": 1, "model": "x", "onyx_name": "Maker Spot 7 (1/Mode1)", "channels": {
                    "Intensity": {"offset": 3, "bits": 16, "dmx": 0,
                                  "fx": {"size": 128, "speed": 200, "form": 9, "delay": 0}},
                    "Shutter": {"offset": 2, "bits": 8, "dmx": 11},
                    "Red": {"offset": 5, "bits": 8, "dmx": 200},
                    "Gobo 1": {"offset": 6, "bits": 8, "dmx": 40}}}]},
            {"row": 2, "name": "Static", "trigger": "manual go", "onyx_command": None, "fixtures": [
                {"fixture_no": 1, "model": "x", "onyx_name": "Maker Spot 7 (1/Mode1)", "channels": {
                    "Intensity": {"offset": 3, "bits": 16, "dmx": 65535, "fx": {"size": 0, "speed": 0}}}}]},
            {"row": 4, "name": "OFF Cue", "trigger": "manual go", "onyx_command": "RELEASE IntList 27",
             "fixtures": []}]},
    ]}

    def setUp(self):
        self.show = om.OnyxShow(self.SHOW)
        self.profile = moving_head()
        self.profile.onyx_model = "Maker Spot 7 (1/Mode1)"
        self.engine = dmx.Engine()
        self.clock = FakeClock()
        self.engine.clock = self.clock
        self.engine.set_profile(self.profile)

    def macros(self, profile=None):
        return {m.number: (m, src) for m, src in om.macros_for(profile or self.profile, self.show)}

    def test_only_show_macros_exist(self):
        macros = self.macros()
        self.assertEqual(macros[5][1], "ONYX show")
        self.assertEqual(len(macros), 17, "names for all 17 test macros")
        self.assertFalse(macros[4][0].available(self.profile)[0], "the show has no pan/tilt cues: greyed out")
        self.assertEqual(macros[4][1], "")
        other = moving_head()
        self.assertEqual({m.number for m, src in om.macros_for(other, self.show) if src}, {1},
                         "not set up: only what its own chart gives")

    def test_band_layout_gives_short_ranges_room(self):
        import dmx_tab
        ranges = [fp.Range(0, 0, "a"), fp.Range(1, 1, "b"), fp.Range(2, 200, "c"), fp.Range(250, 255, "d")]
        bands = dmx_tab.band_layout(ranges, 0, 300, 15)
        self.assertEqual([(b[0], b[1]) for b in bands], [(0, 0), (1, 1), (2, 200), (201, 249), (250, 255)])
        heights = [b[3] - b[2] for b in bands]
        self.assertAlmostEqual(sum(heights), 300)
        self.assertGreaterEqual(min(heights), 15 - 1e-9)
        self.assertEqual(bands[0][3], 300, "value 0 at the bottom")

    def test_fx_wave_tracking_and_release(self):
        self.engine.start_macro(self.macros()[5][0])
        self.clock.t += 0.75  # quarter of the 3 s cycle: wave at its top
        f = self.engine.frame()
        self.assertEqual((f[1], f[2], f[3]), (11, 255, 255))
        self.engine.go()
        f = self.engine.frame()
        self.assertEqual((f[1], f[2], f[3]), (11, 255, 255), "shutter tracks from cue 1, FX stopped at full")
        self.engine.go()
        self.engine.frame()
        self.assertEqual(self.engine.runs, [], "RELEASE cue ends the macro")

    def test_follow_time_belongs_to_the_next_cue(self):
        self.engine.start_macro(self.macros()[1][0])
        self.assertEqual(self.engine.frame()[8], 134)
        self.clock.t += 10.1
        self.engine.frame()
        self.assertEqual(self.engine.runs, [])

    def test_carried_across_by_function(self):
        bar = pixel_bar(2)
        bar.channels = [fp.Channel(1, "Dimmer", "dimmer"),
                        fp.Channel(2, "Strobe", "shutter", ranges=[fp.Range(0, 9, "Closed", "closed"),
                                                                    fp.Range(10, 20, "Open", "open")])] + \
            [fp.Channel(c.offset + 2, c.name, c.role, cell=c.cell) for c in pixel_bar(2).channels]
        bar.macros_from = "Maker Spot 7 (1/Mode1)"
        macros = self.macros(bar)
        self.assertTrue(macros[5][1].startswith("from Maker Spot 7"))
        self.assertFalse(macros[1][0].available(bar)[0], "control values are never carried across")
        engine = dmx.Engine()
        engine.clock = FakeClock()
        engine.set_profile(bar)
        engine.start_macro(macros[5][0])
        engine.clock.t += 0.75
        f = engine.frame()
        self.assertEqual(f[0], 255, "16-bit intensity FX lands on the 8-bit dimmer")
        self.assertEqual(f[1], 15, "shutter mapped to the middle of this fixture's Open range")
        self.assertEqual((f[2], f[5]), (200, 200), "whole-fixture red drives every cell's red")

class LibraryTests(unittest.TestCase):
    LIB = os.path.join(os.path.dirname(HERE), "library")
    SHOW = os.path.join(os.path.dirname(HERE), "onyx_test_macros.json")

    def test_library_has_the_truss_fixtures(self):
        lib = fp.load_profiles(self.LIB, builtin=True)
        self.assertTrue(all(p.builtin for p in lib))
        show_modes = {p.model: p.footprint for p in lib if p.onyx_model}  # the mode the ONYX show patches
        for name, footprint in {"Blinder Line 10 IP": 55, "MAC Axiom Hybrid": 23, "ZW19": 14, "JDC1": 23,
                                "Cuepix Blinder WW4": 9, "Rayzor Blade L": 28, "MagicPanel FX": 22, "iForte": 54,
                                "MegaPointe": 39, "MAC Quantum Wash": 17}.items():
            self.assertEqual(show_modes.get(name), footprint, name)
        modes = {}
        for p in lib:
            modes[p.model] = modes.get(p.model, 0) + 1
        self.assertEqual({m: modes.get(m) for m in ("iForte", "iForte LTX", "MegaPointe", "Rayzor Blade L", "MagicPanel FX",
                                                    "Cuepix Blinder WW4", "Pixel Line IP")},
                         {"iForte": 2, "iForte LTX": 1, "MegaPointe": 2, "Rayzor Blade L": 4, "MagicPanel FX": 3,
                          "Cuepix Blinder WW4": 6, "Pixel Line IP": 15}, "every mode in the manuals")

    def test_rdm_fixture_finds_its_profile(self):
        lib = fp.load_profiles(self.LIB, builtin=True)
        blinder = fp.best_match(lib, "ACME EFFECTS LTD.", "BLB 10 IP", (0x3806, 0x07E6))
        self.assertEqual(blinder.model, "Blinder Line 10 IP")
        self.assertEqual(fp.best_match(lib, "Robe", "iForte LTX").model, "iForte LTX", "longest match wins")
        self.assertEqual(fp.best_match(lib, "Robe lighting", "iFORTE").model, "iForte")
        self.assertIsNone(fp.best_match(lib, "Someone", "Unknown 3000"))
        pixel = fp.best_match(lib, "ACME EFFECTS LTD.", "PIXEL LINE IP", (0x3806, 0x0999), personality=8)
        self.assertEqual((pixel.model, pixel.mode, pixel.footprint), ("Pixel Line IP", "65CH", 65),
                         "the mode the fixture is set to")

    def test_a_fixture_outside_the_library_matches_nothing(self):
        library = fp.load_profiles(self.LIB, builtin=True)
        for mode in (None, 1, 2, 9):
            self.assertIsNone(fp.best_match(library, "Unknown Co", "Mystery Spot", (0x1234, 0x99), mode))

    def test_reset_all_holds_the_reset_value(self):
        library = fp.load_profiles(self.LIB, builtin=True)
        show = om.load_show(self.SHOW)
        tried = 0
        for profile in library:
            macro = next(m for m, _src in om.macros_for(profile, show, library) if m.number == 3)
            if not macro.available(profile)[0]:
                continue
            tried += 1
            engine, clock = dmx.Engine(), FakeClock()
            engine.clock = clock
            engine.set_profile(profile)
            before = engine.frame()
            engine.start_macro(macro)
            for _ in range(2):
                self.assertNotEqual(engine.frame(), before, f"{profile.title}: the reset value is sent")
                clock.t += 9
            self.assertEqual(engine.frame(), before, f"{profile.title}: and let go after 10 s")
            self.assertEqual(engine.runs, [])
        self.assertGreater(tried, 5)

    def test_megapointe_modes_from_the_chart(self):
        lib = fp.load_profiles(self.LIB, builtin=True)
        one, two = (fp.best_match(lib, "Robe lighting", "Robin MegaPointe", personality=n) for n in (1, 2))
        self.assertEqual((one.footprint, two.footprint), (39, 34))
        self.assertEqual([p.default_mode for p in (one, two)], [True, False])
        # the values the ONYX show sends mean what the chart says
        for offset, value, action in ((6, 134, "lamp_on"), (6, 234, "lamp_off"), (6, 204, "reset"), (37, 47, "open"),
                                      (37, 64, "strobe")):
            self.assertEqual(one.channel(offset).range_at(value).action, action, (offset, value))
        self.assertEqual([one.channel(19).describe(v) for v in (6, 60, 66)], ["Gobo 1", "Gobo 10", "Beam reducer 1"])
        ones = {c.name: c for c in one.channels}
        for c in two.channels:  # mode 2 only leaves out five fine channels
            self.assertEqual((c.role, c.default, c.ranges), (ones[c.name].role, ones[c.name].default, ones[c.name].ranges))
        self.assertEqual({n for n in ones if n not in {c.name for c in two.channels}},
                         {"Colour wheel fine", "Rot. gobo indexing/rotation fine", "Zoom fine", "Focus fine",
                          "Dimmer intensity fine"})

    def test_lamp_cues_follow_the_chart_with_the_shutter_closed(self):
        lib = fp.load_profiles(self.LIB, builtin=True)
        tried = set()
        for show in (om.load_show(self.SHOW), None):  # the chart is enough: no show file needed
            for p in lib:
                if p.model not in ("MegaPointe", "MAC Axiom Hybrid"):
                    self.assertIsNone(om.lamp_cues(p, "lamp_on"), f"{p.title} has no lamp to strike")
                    continue
                tried.add((p.model, p.personality))
                macros = {m.number: m for m, _src in om.macros_for(p, show, lib)}
                shutter = p.by_role("shutter")[0]
                control = p.by_role("control")[0] if p.model == "MAC Axiom Hybrid" else p.channel(6)
                for number, action in ((1, "lamp_on"), (2, "lamp_off")):
                    self.assertTrue(macros[number].available(p)[0], (p.title, action))
                    engine, clock = dmx.Engine(), FakeClock()
                    engine.clock = clock
                    engine.set_profile(p)
                    engine.set_level(shutter.offset, next(r for r in shutter.ranges if r.action == "open").middle)
                    before = engine.frame()
                    engine.start_macro(macros[number])
                    for t in (0, 4.9, 4.9):  # well over the 3 seconds the MegaPointe asks for
                        clock.t += t
                        frame = engine.frame()
                        self.assertEqual(control.range_at(frame[control.offset - 1]).action, action, p.title)
                        self.assertEqual(shutter.range_at(frame[shutter.offset - 1]).action, "closed", p.title)
                        changed = {i + 1 for i in range(512) if frame[i] != before[i]}
                        self.assertEqual(changed, {control.offset, shutter.offset}, "nothing else moves")
                    clock.t += 1
                    self.assertEqual(engine.frame(), before, "then the faders are back")
        self.assertEqual(len(tried), 3, "the Axiom and both MegaPointe modes")

    def test_megapointe_reset_closes_the_shutter(self):
        lib = fp.load_profiles(self.LIB, builtin=True)
        for show in (om.load_show(self.SHOW), None):
            for p in (p for p in lib if p.model == "MegaPointe"):
                macros = {m.number: m for m, _src in om.macros_for(p, show, lib)}
                self.assertTrue(macros[3].available(p)[0], p.title)
                shutter = p.by_role("shutter")[0]
                engine, clock = dmx.Engine(), FakeClock()
                engine.clock = clock
                engine.set_profile(p)
                engine.set_level(shutter.offset, 40)
                engine.set_level(1, 200)
                before = engine.frame()
                engine.start_macro(macros[3])
                strobe = dmx.Macro(10, "STROBE", "", build=lambda _p: [dmx.Cue("on", raw={shutter.offset: (40, None, 8)})])
                engine.start_macro(strobe)  # pressed meanwhile
                for t in (0, 4.9, 4.9):  # well over the 3 seconds the chart asks for
                    clock.t += t
                    frame = engine.frame()
                    self.assertEqual(p.channel(6).describe(frame[5]), "Total reset (hold 3 sec.)", p.title)
                    self.assertEqual(shutter.range_at(frame[shutter.offset - 1]).action, "closed", p.title)
                    self.assertEqual(frame[0], p.channel(1).default, "everything else goes home, as in the show")
                engine.release(10)
                clock.t += 1
                self.assertEqual(engine.frame(), before, "then the faders are back")
        show = om.load_show(self.SHOW)
        for p in (p for p in lib if p.model != "MegaPointe" and p.onyx_model):
            macro = next(m for m, _src in om.macros_for(p, show, lib) if m.number == 3)
            self.assertEqual([c.raw for c in macro.build(p)], [c.raw for c in show.cues_for(show.cuelist(3), p.onyx_model)],
                             f"{p.title}: as recorded")

    def test_pixel_line_modes_from_the_manual(self):
        lib = [p for p in fp.load_profiles(self.LIB, builtin=True) if p.model == "Pixel Line IP"]
        expected = {1: 7, 2: 15, 3: 21, 4: 39, 5: 112, 6: 17, 7: 33, 8: 65, 9: 68, 10: 117, 11: 70, 12: 70,
                    13: 119, 14: 125, 15: 69}
        self.assertEqual({p.personality: p.footprint for p in lib}, expected)
        m119 = next(p for p in lib if p.personality == 13)
        self.assertEqual(m119.channel(8).name, "Red 1")
        self.assertEqual(m119.channel(104).name, "White 1")
        self.assertEqual(len(m119.cells()), 32)
        self.assertEqual(m119.channel(7).describe(235), "Invert pixel order: on (hold 3 s)")

    def test_library_macros_come_from_the_show(self):
        if not os.path.exists(self.SHOW):
            self.skipTest("onyx_test_macros.json not in the project")
        show = om.load_show(self.SHOW)
        lib = fp.load_profiles(self.LIB, builtin=True)
        for p in lib:
            self.assertIn(p.onyx_model or p.macros_from, show.models, p.model)
            if p.onyx_model:  # replayed as recorded: every channel the show uses must be in the profile
                for offset in show.channel_names[p.onyx_model]:
                    self.assertIsNotNone(p.channel(offset), (p.model, offset))
        pixel = next(p for p in lib if p.model == "Pixel Line IP" and p.personality == 13)
        carried = {m.number for m, src in om.macros_for(pixel, show, lib) if src}
        self.assertTrue({5, 9, 16} <= carried, carried)
        blinder = next(p for p in lib if p.model == "Blinder Line 10 IP")
        sources = {m.number for m, src in om.macros_for(blinder, show, lib) if src}
        self.assertEqual(sources, {5, 6, 7, 8, 9, 10, 11, 16})

    def test_profile_file_or_ofl_file(self):
        with tempfile.TemporaryDirectory() as d:
            path = fp.save_profile(d, moving_head())
            (p,) = fp.load_profile_file(path)
            self.assertEqual(p.footprint, 12)
            other = os.path.join(d, "x.json")
            with open(other, "w") as f:
                f.write('{"hello": 1}')
            with self.assertRaises(ValueError):
                fp.load_profile_file(other)

    def test_ofl_page_address(self):
        import dmx_tab
        self.assertEqual(dmx_tab.fixture_key("https://open-fixture-library.org/robe/robin-t1-profile"),
                         "robe/robin-t1-profile")
        self.assertEqual(dmx_tab.fixture_key(" glp/jdc1 "), "glp/jdc1")
        self.assertEqual(dmx_tab.fixture_key("nonsense"), "")
