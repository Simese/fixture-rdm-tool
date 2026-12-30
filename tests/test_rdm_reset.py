"""Tests for rdm_reset.py against the simulated node. Run: python -m unittest discover tests"""

import contextlib
import csv
import io
import os
import socket
import sys
import tempfile
import types
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

import rdm_reset  # noqa: E402
from sim_node import SimFixture, SimNode, make_uid  # noqa: E402

ROBE = 0x5253
ELATION = 0x454C


def robe_fixture(device=1, current=2, address=37, **kw):
    return SimFixture(
        uid=make_uid(ROBE, device), model_id=0x00A1, manufacturer="Robe",
        model="iFORTE", current=current, address=address,
        personalities=[(46, "Mode 1"), (40, "Mode 2"), (33, "Mode 3")], **kw)


def elation_fixture(device=1, current=1, address=200, **kw):
    return SimFixture(
        uid=make_uid(ELATION, device), model_id=0x0B10, manufacturer="Elation",
        model="Rayzor Blade L", current=current, address=address,
        personalities=[(10, "Basic"), (77, "Extended"), (120, "Pixel")], **kw)


def run(argv):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = rdm_reset.main(argv)
    return code, buf.getvalue()


class ToolTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.csv_path = os.path.join(self.tmp.name, "personalities.csv")
        self.settings_path = os.path.join(self.tmp.name, "settings.csv")

    def tearDown(self):
        self.tmp.cleanup()

    def args(self, node, *cmd):
        return [*cmd, "--node", node.target, "--bind", "127.0.0.1", "--listen-port", "0",
                "--csv", self.csv_path, "--settings", self.settings_path, "--test-timing"]

    def read_settings(self):
        with open(self.settings_path, newline="", encoding="utf-8-sig") as f:
            return {r["pid"]: r for r in csv.DictReader(f)}

    def write_csv(self, rows):
        with open(self.csv_path, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            w.writerow(rdm_reset.CSV_FIELDS)
            for r in rows:
                w.writerow(r)

    def read_csv(self):
        with open(self.csv_path, newline="", encoding="utf-8-sig") as f:
            return list(csv.DictReader(f))

    def robe_rows(self, default=1):
        return [["0x5253", "0x00A1", "Robe", "iFORTE", n, fp, d, "Y" if n == default else "", ""]
                for n, (fp, d) in enumerate([(46, "Mode 1"), (40, "Mode 2"), (33, "Mode 3")], 1)]


class RdmPacketTests(unittest.TestCase):
    def test_build_and_parse_roundtrip(self):
        dest, src = make_uid(ROBE, 7), make_uid(0x7FF0, 1)
        pkt = rdm_reset.build_rdm(dest, src, 5, rdm_reset.SET_COMMAND,
                                  rdm_reset.PID_DMX_START_ADDRESS, b"\x00\x01")
        self.assertEqual(pkt[0], 0xCC)
        self.assertEqual(pkt[2], 26)
        self.assertEqual(len(pkt), 28)
        resp = rdm_reset.parse_rdm(pkt)
        self.assertEqual(resp.dest, dest)
        self.assertEqual(resp.src, src)
        self.assertEqual(resp.tn, 5)
        self.assertEqual(resp.pid, rdm_reset.PID_DMX_START_ADDRESS)
        self.assertEqual(resp.pd, b"\x00\x01")

    def test_bad_checksum_rejected(self):
        pkt = bytearray(rdm_reset.build_rdm(make_uid(1, 1), make_uid(2, 2), 0,
                                            rdm_reset.GET_COMMAND, 0x0060))
        pkt[-1] ^= 0xFF
        self.assertIsNone(rdm_reset.parse_rdm(bytes(pkt)))

    def test_format_uid(self):
        self.assertEqual(rdm_reset.format_uid(make_uid(0x5253, 0x1234ABCD)), "5253:1234ABCD")


class ListTests(ToolTestCase):
    def test_lists_fixtures_on_all_ports(self):
        node = SimNode([(0, [robe_fixture(1), robe_fixture(2)]), (1, [elation_fixture(1)])])
        self.write_csv(self.robe_rows(default=1))
        with node:
            code, out = run(self.args(node, "list"))
        self.assertEqual(code, 0, out)
        self.assertIn("3 fixture(s)", out)
        self.assertIn("5253:00000001", out)
        self.assertIn("454C:00000001", out)
        self.assertIn("Rayzor Blade L", out)
        self.assertIn("Mode 2", out)
        self.assertIn("needs reset", out)
        self.assertIn("not in personalities.csv", out)
        self.assertEqual(node.flushes, 2)

    def test_start_code_included_by_node_is_tolerated(self):
        node = SimNode([(0, [robe_fixture(1)])], include_start_code=True)
        with node:
            code, out = run(self.args(node, "list"))
        self.assertEqual(code, 0, out)
        self.assertIn("iFORTE", out)

    def test_retries_lost_requests(self):
        node = SimNode([(0, [robe_fixture(1, drop_requests=1)])])
        with node:
            code, out = run(self.args(node, "list"))
        self.assertEqual(code, 0, out)
        self.assertIn("iFORTE", out)
        self.assertNotIn("no response", out)

    def test_scan_goes_straight_to_the_node_it_used_last(self):
        class Ui(rdm_reset.Console):
            def __init__(self):
                self.lines, self.nodes = [], None

            def say(self, text=""):
                self.lines.append(text)

            def found_nodes(self, addrs):
                self.nodes = addrs

        with SimNode([(0, [acme_fixture()])]) as node:
            first = Ui()
            argv = self.args(node, "list")
            self.assertEqual(rdm_reset.run_command(rdm_reset.build_parser().parse_args(argv), first), 0)
            self.assertTrue(first.nodes)
            # next time: no --node, but the node the last scan used is kept
            argv = [a for a in argv if a != node.target and a != "--node"]
            args = rdm_reset.build_parser().parse_args(argv)
            args.known_nodes = first.nodes
            again = Ui()
            self.assertEqual(rdm_reset.run_command(args, again), 0)
            self.assertNotIn("Looking for Art-Net nodes...", again.lines, "no new search")
            self.assertTrue(any("Found 1 fixture" in line for line in again.lines))

    def test_a_node_added_after_the_last_scan_is_found(self):
        class Ui(rdm_reset.Console):
            nodes = ()

            def say(self, text=""):
                pass

            def found_nodes(self, addrs):
                self.nodes = addrs

        with SimNode([(0, [acme_fixture(1)])]) as old, SimNode([(5, [acme_fixture(2)])]) as new:
            argv = [a for a in self.args(old, "list") if a not in (old.target, "--node")]
            args = rdm_reset.build_parser().parse_args(argv)
            args.known_nodes = [old.addr]
            ui = Ui()
            with mock.patch.object(rdm_reset, "poll_targets", lambda *a: [old.addr, new.addr]):
                self.assertEqual(rdm_reset.run_command(args, ui), 0)
        self.assertEqual(set(ui.nodes), {old.addr, new.addr})

    def test_no_node_found(self):
        node = SimNode([])
        dead = node.target
        node.sock.close()
        code, out = run(["list", "--node", dead, "--bind", "127.0.0.1", "--listen-port", "0",
                         "--csv", self.csv_path, "--test-timing"])
        self.assertEqual(code, 2)
        self.assertIn("No Art-Net node answered", out)


class LearnTests(ToolTestCase):
    def test_learn_adds_all_modes_and_marks_current(self):
        node = SimNode([(0, [elation_fixture(1, current=2)])])
        with node:
            code, out = run(self.args(node, "learn"))
        self.assertEqual(code, 0, out)
        rows = self.read_csv()
        self.assertEqual([r["description"] for r in rows], ["Basic", "Extended", "Pixel"])
        self.assertEqual([r["ship_default"] for r in rows], ["", "Y", ""])
        self.assertEqual(rows[0]["manufacturer_id"], "0x454C")
        self.assertEqual(rows[0]["model_id"], "0x0B10")
        self.assertEqual(rows[1]["footprint"], "77")

    def test_learn_keeps_existing_models(self):
        self.write_csv(self.robe_rows(default=3))
        node = SimNode([(0, [robe_fixture(1, current=1)]), (1, [elation_fixture(1)])])
        with node:
            code, out = run(self.args(node, "learn"))
        self.assertEqual(code, 0, out)
        rows = self.read_csv()
        robe = [r for r in rows if r["model"] == "iFORTE"]
        self.assertEqual([r["ship_default"] for r in robe], ["", "", "Y"])
        self.assertEqual(len(rows), 6)
        self.assertIn("already in", out)

    def test_learn_dry_run_writes_nothing(self):
        node = SimNode([(0, [elation_fixture(1)])])
        with node:
            code, out = run(self.args(node, "learn", "--dry-run"))
        self.assertEqual(code, 0, out)
        self.assertFalse(os.path.exists(self.csv_path))


class ResetTests(ToolTestCase):
    def test_reset_sets_mode_and_address(self):
        a, b = robe_fixture(1, current=2, address=37), robe_fixture(2, current=1, address=1)
        self.write_csv(self.robe_rows(default=1))
        node = SimNode([(0, [a, b])])
        with node:
            code, out = run(self.args(node, "reset", "--yes"))
        self.assertEqual(code, 0, out)
        self.assertEqual((a.current, a.address), (1, 1))
        self.assertEqual(b.sets_received, [], "already-correct fixture must not be touched")
        self.assertIn("already at default", out)
        self.assertIn("1 changed", out)

    def test_address_set_after_personality_change_resets_it(self):
        fx = robe_fixture(1, current=3, address=1, address_resets_on_personality=True)
        self.write_csv(self.robe_rows(default=1))
        node = SimNode([(0, [fx])])
        with node:
            code, out = run(self.args(node, "reset", "--yes"))
        self.assertEqual(code, 0, out)
        self.assertEqual((fx.current, fx.address), (1, 1))

    def test_ack_timer_handled(self):
        fx = robe_fixture(1, current=2, address=5, ack_timer_on_set=True)
        self.write_csv(self.robe_rows(default=3))
        node = SimNode([(0, [fx])])
        with node:
            code, out = run(self.args(node, "reset", "--yes"))
        self.assertEqual(code, 0, out)
        self.assertEqual((fx.current, fx.address), (3, 1))

    def test_dry_run_changes_nothing(self):
        fx = robe_fixture(1, current=2, address=37)
        self.write_csv(self.robe_rows(default=1))
        node = SimNode([(0, [fx])])
        with node:
            code, out = run(self.args(node, "reset", "--dry-run"))
        self.assertEqual(code, 0, out)
        self.assertEqual(fx.sets_received, [])
        self.assertIn("mode 2 -> 1", out)
        self.assertIn("Dry run", out)

    def test_mode_matched_by_name_when_number_differs(self):
        fx = SimFixture(uid=make_uid(ROBE, 9), model_id=0x00A1, manufacturer="Robe",
                        model="iFORTE", current=1, address=1,
                        personalities=[(10, "Mode 0"), (46, "Mode 1"), (40, "Mode 2"), (33, "Mode 3")])
        self.write_csv(self.robe_rows(default=3))  # CSV: #3 = "Mode 3"; fixture has it as #4
        node = SimNode([(0, [fx])])
        with node:
            code, out = run(self.args(node, "reset", "--yes"))
        self.assertEqual(code, 0, out)
        self.assertEqual(fx.current, 4)
        self.assertIn("#4 on this fixture", out)

    def test_unknown_model_and_missing_default_are_skipped(self):
        rows = self.robe_rows(default=0)  # no Y
        self.write_csv(rows)
        r, e = robe_fixture(1), elation_fixture(1)
        node = SimNode([(0, [r, e])])
        with node:
            code, out = run(self.args(node, "reset", "--yes"))
        self.assertEqual(code, 0, out)
        self.assertEqual(r.sets_received + e.sets_received, [])
        self.assertIn("no ship_default", out)
        self.assertIn("not in", out)

    def test_two_defaults_for_one_model_is_an_error(self):
        rows = self.robe_rows(default=1)
        rows[2][7] = "Y"
        self.write_csv(rows)
        fx = robe_fixture(1)
        node = SimNode([(0, [fx])])
        with node:
            code, out = run(self.args(node, "reset", "--yes"))
        self.assertEqual(fx.sets_received, [])
        self.assertIn("more than one ship_default", out)

    def test_rejected_set_reports_failure(self):
        fx = robe_fixture(1, current=2, reject_sets=True)
        self.write_csv(self.robe_rows(default=1))
        node = SimNode([(0, [fx])])
        with node:
            code, out = run(self.args(node, "reset", "--yes"))
        self.assertEqual(code, 1, out)
        self.assertIn("FAILED", out)
        self.assertIn("WRITE_PROTECT", out)

    def test_works_without_mode_names(self):
        fx = robe_fixture(1, current=2, supports_descriptions=False)
        self.write_csv(self.robe_rows(default=1))
        node = SimNode([(0, [fx])])
        with node:
            code, out = run(self.args(node, "reset", "--yes"))
        self.assertEqual(code, 0, out)
        self.assertEqual(fx.current, 1)

    def test_confirmation_declined(self):
        fx = robe_fixture(1, current=2)
        self.write_csv(self.robe_rows(default=1))
        node = SimNode([(0, [fx])])
        old_stdin = sys.stdin
        sys.stdin = io.StringIO("no\n")
        try:
            with node:
                code, out = run(self.args(node, "reset"))
        finally:
            sys.stdin = old_stdin
        self.assertEqual(fx.sets_received, [])
        self.assertIn("Cancelled", out)


class CsvTests(ToolTestCase):
    def test_bad_number_reports_line(self):
        self.write_csv([["0x5253", "0x00A1", "Robe", "iFORTE", "two", "", "", "Y", ""]])
        with self.assertRaises(rdm_reset.ToolError) as ctx:
            rdm_reset.load_table(self.csv_path)
        self.assertIn("line 2", str(ctx.exception))

    def test_ids_without_0x_are_hex(self):
        self.write_csv([["5253", "A1", "Robe", "iFORTE", "1", "", "", "y", ""]])
        rows = rdm_reset.load_table(self.csv_path)
        self.assertEqual((rows[0].manufacturer_id, rows[0].model_id), (0x5253, 0xA1))
        self.assertTrue(rows[0].ship_default)


ACME = 0x3806


def acme_fixture(device=1, **kw):
    """Like the real BLB 10 IP: manufacturer PIDs with options in the description, standard CURVE,
    FACTORY_DEFAULTS, and an extra junk byte on GET replies. Starts away from factory settings."""
    fx = SimFixture(
        uid=make_uid(ACME, device), model_id=0x07E6, manufacturer="ACME EFFECTS LTD.", model="BLB 10 IP",
        personalities=[(55, "55CH"), (14, "14CH")], current=2, address=40,
        settings={0xA007: 1, 0xA025: 3, 0x0343: 4, 0xA018: 0},
        mfr_params={0xA007: ("INVERT_PIXEL_ORDER 0:No 1:Yes", 1, 3),
                    0xA025: ("CURVE 1:Lin 2:Sq 3:Inv Sq 4:S", 1, 3),
                    0xA018: ("ERROR_LOG", 1, 1)},
        curves=["Linear", "Square", "Inverse square", "S-curve"],
        factory={"current": 1, "address": 1, "settings": {0xA007: 0, 0xA025: 1, 0x0343: 2, 0xA018: 0}},
        extra_get_bytes=b"\x02")
    for k, v in kw.items():
        setattr(fx, k, v)
    return fx


def with_stdin(text, fn):
    old = sys.stdin
    sys.stdin = io.StringIO(text)
    try:
        return fn()
    finally:
        sys.stdin = old


class ModeWithoutNameTests(unittest.TestCase):
    """A CSV row with no mode name goes by number, but only if the mode has the right size."""

    def resolve(self, sizes, footprint, number=1):
        client = types.SimpleNamespace(get_personality_description=lambda fx, n: sizes[n - 1] and (sizes[n - 1], "X"))
        fx = types.SimpleNamespace(info=types.SimpleNamespace(personality_count=len(sizes)))
        row = rdm_reset.ModeRow(1, 2, "M", "L", number, footprint, "", True, "")
        return rdm_reset.resolve_personality(client, fx, row)

    def test_number_with_the_right_size(self):
        self.assertEqual(self.resolve([28, 76], 28), (1, None))
        self.assertEqual(self.resolve([28, 76], None), (1, None))

    def test_moved_mode_is_found_by_size(self):
        number, warning = self.resolve([76, 28], 28)
        self.assertEqual(number, 2)
        self.assertIn("28 ch", warning)

    def test_wrong_or_ambiguous_size_is_left_alone(self):
        for sizes in ([76, 140], [76, 28, 28]):
            with self.assertRaises(rdm_reset.RdmError):
                self.resolve(sizes, 28)

    def test_fixture_that_cant_describe_modes(self):
        self.assertEqual(self.resolve([None, None], 28)[0], 1)


class DescriptionParsingTests(unittest.TestCase):
    def test_options_in_description(self):
        self.assertEqual(rdm_reset.split_mfr_description("CURVE 1:Lin 2:Sq 3:Inv Sq 4:S"),
                         ("CURVE", {1: "Lin", 2: "Sq", 3: "Inv Sq", 4: "S"}))
        self.assertEqual(rdm_reset.split_mfr_description("FREQUENCY(1-15) 4:1200HZ"),
                         ("FREQUENCY(1-15)", {4: "1200HZ"}))
        self.assertEqual(rdm_reset.split_mfr_description("OFFSET"), ("OFFSET", {}))


class LearnSettingsTests(ToolTestCase):
    def test_factory_resets_then_records_modes_and_settings(self):
        fx = acme_fixture()
        with SimNode([(0, [fx])]) as node:
            code, out = run(self.args(node, "learn", "--yes"))
        self.assertEqual(code, 0, out)
        self.assertTrue(fx.at_factory(), "learn should have factory reset the fixture")
        self.assertEqual([r["ship_default"] for r in self.read_csv()], ["Y", ""])
        s = self.read_settings()
        self.assertEqual(set(s), {"0x0090", "0xA007", "0xA025", "0x0343"}, "GET-only ERROR_LOG must be left out")
        inv = s["0xA007"]
        self.assertEqual(inv["setting"], "INVERT_PIXEL_ORDER")
        self.assertEqual(inv["options"], "0=No; 1=Yes")
        self.assertEqual((inv["factory_value"], inv["standard_value"], inv["apply"]), ("0", "0", "Y"))
        self.assertIn("after factory reset", inv["notes"])
        self.assertEqual(s["0x0343"]["factory_value"], "2")
        self.assertIn("2=Square", s["0x0343"]["options"])
        self.assertEqual(s["0x0090"]["apply"], "Y")

    def test_factory_reset_without_confirmation_flag(self):
        fx = acme_fixture(factory_flag_broken=True)
        with SimNode([(0, [fx])]) as node:
            code, out = run(self.args(node, "learn", "--yes"))
        self.assertEqual(code, 0, out)
        self.assertTrue(fx.at_factory())
        self.assertIn("doesn't report its factory state", out)
        self.assertIn("after factory reset", self.read_settings()["0xA007"]["notes"])

    def test_declined_factory_reset_records_values_as_found(self):
        fx = acme_fixture()
        with SimNode([(0, [fx])]) as node:
            code, out = with_stdin("no\n", lambda: run(self.args(node, "learn")))
        self.assertEqual(code, 0, out)
        self.assertNotIn((0x0090, b""), fx.sets_received)
        s = self.read_settings()
        self.assertEqual(s["0xA007"]["factory_value"], "1")
        self.assertIn("as found", s["0xA007"]["notes"])

    def test_without_factory_defaults_support(self):
        fx = acme_fixture(factory=None)
        with SimNode([(0, [fx])]) as node:
            code, out = run(self.args(node, "learn"))  # no prompt expected
        self.assertEqual(code, 0, out)
        self.assertNotIn("0x0090", self.read_settings())

    def test_dry_run_changes_nothing(self):
        fx = acme_fixture()
        with SimNode([(0, [fx])]) as node:
            code, out = run(self.args(node, "learn", "--dry-run"))
        self.assertEqual(code, 0, out)
        self.assertEqual(fx.sets_received, [])
        self.assertFalse(os.path.exists(self.settings_path))

    def test_known_model_is_not_reset_again(self):
        fx = acme_fixture()
        with SimNode([(0, [fx])]) as node:
            run(self.args(node, "learn", "--yes"))
            fx.sets_received.clear()
            code, out = run(self.args(node, "learn", "--yes"))
        self.assertEqual(fx.sets_received, [])
        self.assertIn("already in", out)


class TodTests(ToolTestCase):
    def test_lists_sent_during_discovery_are_kept(self):
        """The EN6 only answers ArtTodRequest for ports with fixtures; a lost reply must not hide them."""
        fx = robe_fixture(1)
        node = SimNode([(0, [fx]), (1, [])])
        node.ignore_tod_requests = True
        node.send_tod_on_flush = True
        with node:
            code, out = run(self.args(node, "list"))
        self.assertEqual(code, 0, out)
        self.assertIn("5253:00000001", out)


class ResetSettingsTests(ToolTestCase):
    def learn(self, node):
        code, out = run(self.args(node, "learn", "--yes"))
        self.assertEqual(code, 0, out)

    def set_standard(self, pid, value):
        rows = rdm_reset.load_settings(self.settings_path)
        for r in rows:
            if r.pid == pid:
                r.standard_value = value
        rdm_reset.save_settings(self.settings_path, rows)

    def test_nothing_sent_when_everything_is_at_standard(self):
        fx = acme_fixture()
        with SimNode([(0, [fx])]) as node:
            self.learn(node)
            fx.sets_received.clear()
            code, out = run(self.args(node, "reset", "--yes"))
        self.assertEqual(code, 0, out)
        self.assertEqual(fx.sets_received, [])
        self.assertIn("already at default", out)

    def test_factory_reset_then_mode_address_and_custom_standard(self):
        fx = acme_fixture()
        with SimNode([(0, [fx])]) as node:
            self.learn(node)
            self.set_standard(0xA007, 1)
            fx.current, fx.address, fx.settings[0xA025] = 2, 9, 4
            code, out = run(self.args(node, "reset", "--yes"))
            self.assertEqual(code, 0, out)
            self.assertIn("factory reset", out)
            self.assertEqual((fx.current, fx.address), (1, 1))
            self.assertEqual(fx.settings, {0xA007: 1, 0xA025: 1, 0x0343: 2, 0xA018: 0})
            # Custom standard != factory, so the fixture never reports "at factory" again; a
            # second run must still end in the same state.
            code, out = run(self.args(node, "reset", "--yes"))
        self.assertEqual(code, 0, out)
        self.assertEqual(fx.settings[0xA007], 1)

    def test_settings_applied_without_factory_reset_support(self):
        fx = acme_fixture(factory=None)
        with SimNode([(0, [fx])]) as node:
            self.learn(node)
            self.set_standard(0xA007, 0)
            code, out = run(self.args(node, "reset", "--dry-run"))
            self.assertIn("INVERT_PIXEL_ORDER 1 (Yes) -> 0 (No)", out)
            code, out = run(self.args(node, "reset", "--yes"))
        self.assertEqual(code, 0, out)
        self.assertEqual(fx.settings[0xA007], 0)

    def test_apply_n_rows_are_left_alone(self):
        fx = acme_fixture(factory=None)
        with SimNode([(0, [fx])]) as node:
            self.learn(node)
            rows = rdm_reset.load_settings(self.settings_path)
            for r in rows:
                r.standard_value, r.apply = 0, r.pid != 0xA007
            rdm_reset.save_settings(self.settings_path, rows)
            code, out = run(self.args(node, "reset", "--yes"))
        self.assertEqual(fx.settings[0xA007], 1)

    def test_a_setting_that_cant_be_read_is_not_at_standard(self):
        fx = acme_fixture()
        with SimNode([(0, [fx])]) as node:
            self.learn(node)
            del fx.settings[0xA007]
            code, out = run(self.args(node, "list"))
        self.assertEqual(code, 0, out)
        self.assertNotIn("at standard", out)
        self.assertIn("couldn't read INVERT_PIXEL_ORDER", out)

    def test_rejected_setting_is_a_failure(self):
        fx = acme_fixture(factory=None)
        with SimNode([(0, [fx])]) as node:
            self.learn(node)
            self.set_standard(0xA007, 0)
            fx.reject_setting_pids = {0xA007}
            code, out = run(self.args(node, "reset", "--yes"))
        self.assertEqual(code, 1, out)
        self.assertIn("FAILED", out)
        self.assertIn("INVERT_PIXEL_ORDER", out)


class NamesAndRelearnTests(ToolTestCase):
    def learn(self, node, *extra):
        code, out = run(self.args(node, "learn", "--yes", *extra))
        self.assertEqual(code, 0, out)
        return out

    def edit(self, fn):
        rows = rdm_reset.load_settings(self.settings_path)
        for r in rows:
            fn(r)
        rdm_reset.save_settings(self.settings_path, rows)

    def test_your_names_are_saved_and_shown(self):
        fx = acme_fixture(factory=None)
        with SimNode([(0, [fx])]) as node:
            self.learn(node)

            def rename(r):
                if r.pid == 0xA007:
                    r.label_text, r.option_labels, r.standard_value = "Invert Pixel", "1=Reversed", 0
            self.edit(rename)
            row = {r.pid: r for r in rdm_reset.load_settings(self.settings_path)}[0xA007]
            self.assertEqual(row.setting, "INVERT_PIXEL_ORDER", "fixture's own name must be kept")
            self.assertEqual(row.option_map, {0: "No", 1: "Reversed"})
            code, out = run(self.args(node, "reset", "--dry-run"))
        self.assertIn("Invert Pixel 1 (Reversed) -> 0 (No)", out)

    def test_relearn_keeps_names_standards_apply_and_default_mode(self):
        fx = acme_fixture()
        with SimNode([(0, [fx])]) as node:
            self.learn(node)

            def customise(r):
                if r.pid == 0xA007:
                    r.label_text, r.option_labels, r.standard_value = "Invert Pixel", "1=Reversed", 1
                if r.pid == 0xA025:
                    r.apply = False
            self.edit(customise)
            modes = rdm_reset.load_table(self.csv_path)
            for m in modes:
                m.ship_default = m.personality == 2
            rdm_reset.save_table(self.csv_path, modes)

            fx.mfr_params[0xA030] = ("NEW_FEATURE 0:Off 1:On", 1, 3)  # firmware update adds a setting...
            fx.settings[0xA030] = 0
            fx.factory["settings"][0xA030] = 0
            fx.settings.pop(0x0343)                                  # ...and drops one
            fx.factory["settings"].pop(0x0343)
            fx.sets_received.clear()
            out = self.learn(node, "--relearn", "3806:07E6")
        self.assertIn((0x0090, b""), fx.sets_received, "re-learn factory-resets to read fresh values")
        rows = {r.pid: r for r in rdm_reset.load_settings(self.settings_path)}
        self.assertEqual((rows[0xA007].label_text, rows[0xA007].option_labels, rows[0xA007].standard_value),
                         ("Invert Pixel", "1=Reversed", 1))
        self.assertFalse(rows[0xA025].apply)
        self.assertIn(0xA030, rows)
        self.assertNotIn(0x0343, rows)
        self.assertIn("no longer offers", out)
        self.assertEqual([m.ship_default for m in rdm_reset.load_table(self.csv_path)], [False, True])

    def test_bad_relearn_value(self):
        with self.assertRaises(rdm_reset.ToolError):
            rdm_reset.parse_model_keys(["BLB10"])
        self.assertEqual(rdm_reset.parse_model_keys(["3806:07E6"]), {(0x3806, 0x07E6)})
        self.assertEqual(rdm_reset.parse_model_keys(["all"]), "all")


class PortInUseTests(unittest.TestCase):
    def test_port_in_use_message(self):
        blocker = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        blocker.bind(("127.0.0.1", 0))
        port = blocker.getsockname()[1]
        try:
            with self.assertRaises(rdm_reset.ToolError) as ctx:
                rdm_reset.ArtNetLink("127.0.0.1", port)
            self.assertIn("ONYX", str(ctx.exception))
        finally:
            blocker.close()


if __name__ == "__main__":
    unittest.main()
