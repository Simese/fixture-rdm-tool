#!/usr/bin/env python3
"""
rdm_reset.py - put lighting fixtures back to their ship-default DMX mode
(personality) and DMX start address 1, over RDM through an Art-Net node
such as the Obsidian NETRON EN6 IP.

Commands
  list     show every fixture found, its mode and address, and whether it needs a reset
  learn    add new fixture models: their modes (personalities.csv) and adjustable settings
           (settings.csv). Factory-resets one fixture per new model first, after you confirm,
           so the values recorded are the real factory defaults.
  reset    factory-reset (where supported), then set ship-default mode, address 1 and every
           setting to its standard value from settings.csv
  inspect  show each fixture's adjustable settings and current values (changes nothing)

Standard library only (Python 3.8+). ONYX must be closed: both use UDP port 6454.
Run "rdm_reset.py -h" or "rdm_reset.py reset -h" for options.
"""

from __future__ import annotations

import argparse
import csv
import datetime
import errno
import os
import random
import re
import socket
import struct
import sys
import time
from dataclasses import dataclass, field

VERSION = "2.0"

# --- Art-Net -----------------------------------------------------------------

ARTNET_PORT = 6454
ARTNET_ID = b"Art-Net\x00"
PROT_VER = 14

OP_POLL = 0x2000
OP_POLL_REPLY = 0x2100
OP_TOD_REQUEST = 0x8000
OP_TOD_DATA = 0x8100
OP_TOD_CONTROL = 0x8200
OP_RDM = 0x8300
OP_NAMES = {OP_POLL: "ArtPoll", OP_POLL_REPLY: "ArtPollReply", OP_TOD_REQUEST: "ArtTodRequest",
            OP_TOD_DATA: "ArtTodData", OP_TOD_CONTROL: "ArtTodControl", OP_RDM: "ArtRdm"}

ATC_FLUSH = 0x01
TOD_FULL = 0x00

# --- RDM (ANSI E1.20) --------------------------------------------------------

RDM_START_CODE = 0xCC
RDM_SUB_START_CODE = 0x01

GET_COMMAND = 0x20
SET_COMMAND = 0x30

RESPONSE_ACK = 0x00
RESPONSE_ACK_TIMER = 0x01
RESPONSE_NACK = 0x02
RESPONSE_ACK_OVERFLOW = 0x03

PID_SUPPORTED_PARAMETERS = 0x0050
PID_PARAMETER_DESCRIPTION = 0x0051
PID_DEVICE_INFO = 0x0060
PID_FACTORY_DEFAULTS = 0x0090
PID_DEVICE_MODEL_DESCRIPTION = 0x0080
PID_MANUFACTURER_LABEL = 0x0081
PID_DMX_PERSONALITY = 0x00E0
PID_DMX_PERSONALITY_DESCRIPTION = 0x00E1
PID_DMX_START_ADDRESS = 0x00F0

NACK_REASONS = {
    0x0000: "UNKNOWN_PID", 0x0001: "FORMAT_ERROR", 0x0002: "HARDWARE_FAULT",
    0x0003: "PROXY_REJECT", 0x0004: "WRITE_PROTECT", 0x0005: "UNSUPPORTED_COMMAND_CLASS",
    0x0006: "DATA_OUT_OF_RANGE", 0x0007: "BUFFER_FULL", 0x0008: "PACKET_SIZE_UNSUPPORTED",
    0x0009: "SUB_DEVICE_OUT_OF_RANGE", 0x000A: "PROXY_BUFFER_FULL",
}

# Manufacturer IDs 0x7FF0-0x7FFF are reserved for prototypes/experimental use.
CONTROLLER_ESTA_ID = 0x7FF0

# setting/options are what the fixture reports; label/option_labels are your own names (they win when shown).
SETTINGS_FIELDS = ["manufacturer_id", "model_id", "manufacturer", "model", "pid", "setting", "label", "size",
                   "minimum", "maximum", "options", "option_labels", "factory_value", "standard_value", "apply",
                   "notes"]

CSV_FIELDS = ["manufacturer_id", "model_id", "manufacturer", "model", "personality",
              "footprint", "description", "ship_default", "notes"]


@dataclass
class Timing:
    poll_wait: float = 2.0        # wait for ArtPollReplies
    discovery_wait: float = 6.0   # node runs full RDM discovery after a ToD flush
    tod_timeout: float = 3.0      # wait for ArtTodData
    rdm_timeout: float = 1.0      # per RDM request
    rdm_retries: int = 2
    settle: float = 1.0           # after changing the mode, before touching the address
    verify_timeout: float = 15.0  # fixtures may reboot after a mode change
    factory_timeout: float = 30.0  # fixtures usually reboot after a factory reset
    factory_grace: float = 5.0     # answering this long without setting the factory flag = done, unconfirmed


TEST_TIMING = Timing(poll_wait=0.3, discovery_wait=0.05, tod_timeout=0.5, rdm_timeout=0.3,
                     rdm_retries=2, settle=0.0, verify_timeout=1.0, factory_timeout=1.0,
                     factory_grace=0.2)


class ToolError(Exception):
    """A problem the user has to fix (network, CSV, ...). Stops the run."""


class RdmError(Exception):
    pass


class RdmTimeout(RdmError):
    pass


class RdmNack(RdmError):
    def __init__(self, pid, reason):
        self.reason = reason
        name = NACK_REASONS.get(reason, f"0x{reason:04X}")
        super().__init__(f"fixture refused PID 0x{pid:04X} ({name})")


def format_uid(uid: bytes) -> str:
    return f"{uid[0]:02X}{uid[1]:02X}:{uid[2]:02X}{uid[3]:02X}{uid[4]:02X}{uid[5]:02X}"


def clean_text(raw: bytes) -> str:
    text = raw.split(b"\x00")[0].decode("ascii", "replace").replace("�", "?")
    return "".join(c if c.isprintable() else "?" for c in text).strip()


# --- Packet building / parsing ----------------------------------------------

def _artnet_header(op: int) -> bytes:
    return ARTNET_ID + struct.pack("<H", op) + bytes([0, PROT_VER])


def artnet_opcode(data: bytes):
    if len(data) < 10 or data[:8] != ARTNET_ID:
        return None
    return struct.unpack_from("<H", data, 8)[0]


def build_poll() -> bytes:
    return _artnet_header(OP_POLL) + bytes([0x00, 0x00])


def build_tod_control(net: int, command: int, sub_uni: int) -> bytes:
    return _artnet_header(OP_TOD_CONTROL) + bytes(2) + bytes(7) + bytes([net & 0x7F, command, sub_uni])


def build_tod_request(net: int, sub_unis) -> bytes:
    addrs = bytes(sub_unis)[:32]
    return (_artnet_header(OP_TOD_REQUEST) + bytes(2) + bytes(7)
            + bytes([net & 0x7F, TOD_FULL, len(addrs)]) + addrs.ljust(32, b"\x00"))


def build_artrdm(net: int, sub_uni: int, rdm_without_start_code: bytes) -> bytes:
    return (_artnet_header(OP_RDM) + bytes([0x01, 0x00]) + bytes(7)
            + bytes([net & 0x7F, 0x00, sub_uni]) + rdm_without_start_code)


def build_rdm(dest: bytes, src: bytes, tn: int, cc: int, pid: int, pd: bytes = b"",
              port_id: int = 1, sub_device: int = 0) -> bytes:
    msg = (bytes([RDM_START_CODE, RDM_SUB_START_CODE, 24 + len(pd)]) + dest + src
           + bytes([tn & 0xFF, port_id, 0]) + struct.pack(">HBHB", sub_device, cc, pid, len(pd)) + pd)
    return msg + struct.pack(">H", sum(msg) & 0xFFFF)


@dataclass
class RdmResponse:
    dest: bytes
    src: bytes
    tn: int
    response_type: int
    message_count: int
    sub_device: int
    cc: int
    pid: int
    pd: bytes


def parse_rdm(data: bytes):
    """Parse an RDM message that starts with the 0xCC start code."""
    if len(data) < 24 or data[0] != RDM_START_CODE or data[1] != RDM_SUB_START_CODE:
        return None
    length = data[2]
    if length < 24 or len(data) < length:
        return None
    if len(data) >= length + 2:
        checksum = struct.unpack_from(">H", data, length)[0]
        if sum(data[:length]) & 0xFFFF != checksum:
            return None
    pdl = data[23]
    if 24 + pdl > length:
        return None
    sub_device, cc, pid = struct.unpack_from(">HBH", data, 18)
    return RdmResponse(dest=data[3:9], src=data[9:15], tn=data[15], response_type=data[16],
                       message_count=data[17], sub_device=sub_device, cc=cc, pid=pid,
                       pd=data[24:24 + pdl])


def parse_artrdm(data: bytes):
    """Return the RDM message (with start code) carried by an ArtRdm packet."""
    if len(data) < 26:
        return None
    payload = data[24:]
    if payload[0] != RDM_START_CODE:  # spec: start code is left out; some nodes include it
        payload = bytes([RDM_START_CODE]) + payload
    return parse_rdm(payload)


@dataclass
class NodePort:
    number: int
    port_address: int
    rdm_disabled: bool = False

    @property
    def net(self):
        return (self.port_address >> 8) & 0x7F

    @property
    def sub_uni(self):
        return self.port_address & 0xFF

    @property
    def label(self):
        pa = self.port_address
        return f"out {self.number} ({pa >> 8}:{(pa >> 4) & 0xF}:{pa & 0xF})"


@dataclass
class Node:
    addr: tuple
    short_name: str
    long_name: str
    raw_ports: list = field(default_factory=list)  # (bind_index, port_index, port_address, rdm_disabled)
    ports: list = field(default_factory=list)

    @property
    def ip(self):
        return self.addr[0]


def parse_poll_reply(data: bytes):
    if len(data) < 207:
        return None
    net = data[18] & 0x7F
    sub = data[19] & 0x0F
    num_ports = min(data[173], 4)
    port_types = data[174:178]
    sw_out = data[190:194]
    bind_index = data[211] if len(data) > 211 else 0
    good_out_b = data[213:217] if len(data) >= 217 else bytes(4)
    ports = []
    for i in range(num_ports):
        if port_types[i] & 0x80:  # this port can output DMX
            pa = (net << 8) | (sub << 4) | (sw_out[i] & 0x0F)
            ports.append((bind_index, i, pa, bool(good_out_b[i] & 0x80)))
    return clean_text(data[26:44]), clean_text(data[44:108]), ports


@dataclass
class TodData:
    net: int
    sub_uni: int
    ok: bool
    uid_total: int
    uids: list
    block_count: int = 0


def parse_tod_data(data: bytes):
    if len(data) < 28:
        return None
    count = data[27]
    uids = [bytes(data[28 + 6 * i:34 + 6 * i]) for i in range(count) if len(data) >= 34 + 6 * i]
    return TodData(net=data[21] & 0x7F, sub_uni=data[23], ok=data[22] == TOD_FULL,
                   uid_total=struct.unpack_from(">H", data, 24)[0], uids=uids, block_count=data[26])


# --- Network -----------------------------------------------------------------

class ArtNetLink:
    def __init__(self, bind_ip: str = "", listen_port: int = ARTNET_PORT, verbose: bool = False):
        self.verbose = verbose
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        if hasattr(socket, "SIO_UDP_CONNRESET"):
            # Windows otherwise reports ICMP "port unreachable" as an error on the next read.
            try:
                sock.ioctl(socket.SIO_UDP_CONNRESET, False)
            except OSError:
                pass
        try:
            sock.bind((bind_ip, listen_port))
        except OSError as e:
            sock.close()
            code = getattr(e, "winerror", None) or e.errno
            if code in (10048, 10013, errno.EADDRINUSE, errno.EACCES):
                raise ToolError(f"UDP port {listen_port} is already in use. Close ONYX (and any other "
                                f"Art-Net software or visualiser) and try again.") from None
            if code in (10049, errno.EADDRNOTAVAIL):
                raise ToolError(f"{bind_ip} is not an IP address of this computer. Check the --bind "
                                f"setting (ipconfig shows your addresses).") from None
            raise ToolError(f"Could not open UDP port {listen_port}: {e}") from None
        self.sock = sock

    def close(self):
        self.sock.close()

    def _log(self, direction, data, addr):
        if self.verbose:
            op = artnet_opcode(data)
            name = OP_NAMES.get(op, f"op 0x{op:04X}" if op is not None else "non-Art-Net")
            print(f"    [{direction}] {name} {addr[0]}:{addr[1]} {len(data)}B {data[10:40].hex()}")

    def send(self, data: bytes, addr: tuple):
        self._log("TX", data, addr)
        try:
            self.sock.sendto(data, addr)
        except OSError as e:
            if self.verbose:
                print(f"    [TX] failed to {addr}: {e}")

    def receive(self, deadline: float):
        """Yield (data, addr) until the deadline (time.monotonic())."""
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            self.sock.settimeout(remaining)
            try:
                data, addr = self.sock.recvfrom(4096)
            except socket.timeout:
                return
            except ConnectionResetError:
                continue
            except OSError as e:
                if getattr(e, "winerror", None) == 10054:
                    continue
                raise
            self._log("RX", data, addr)
            yield data, addr


def local_ipv4s():
    try:
        infos = socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)
    except OSError:
        return []
    return sorted({i[4][0] for i in infos if not i[4][0].startswith("127.")})


def guess_broadcast(ip: str) -> str:
    a, b, c, _ = ip.split(".")
    if a in ("2", "10"):  # the usual Art-Net 2.x.x.x / 10.x.x.x networks are /8
        return f"{a}.255.255.255"
    if (a, b) == ("169", "254"):  # link-local (no DHCP answer) is /16
        return "169.254.255.255"
    return f"{a}.{b}.{c}.255"


def _on_same_network(node_ip: str, local_ips) -> bool:
    """Rough check (no netmask in the stdlib): same /8 for 2.x/10.x networks, same /24 otherwise."""
    if node_ip.startswith("127."):
        return True
    return any(guess_broadcast(ip) == guess_broadcast(node_ip) for ip in local_ips)


def parse_host_port(text: str):
    host, _, port = text.partition(":")
    return host, int(port) if port else ARTNET_PORT


def poll_targets(nodes_arg, bind_ip):
    if nodes_arg:
        return [parse_host_port(n) for n in nodes_arg]
    targets = {("255.255.255.255", ARTNET_PORT)}
    for ip in ([bind_ip] if bind_ip else local_ipv4s()):
        targets.add((guess_broadcast(ip), ARTNET_PORT))
    return sorted(targets)


KNOWN_NODE_WAIT = 1.3  # Art-Net lets a node wait up to 1 s before it answers a broadcast


def discover_nodes(link: ArtNetLink, targets, wait: float):
    poll = build_poll()
    nodes = {}
    start = time.monotonic()

    def replies():
        for t in targets:  # poll twice: a reply lost once shouldn't hide a node's ports
            link.send(poll, t)
        yield from link.receive(start + wait / 2)
        for t in targets:
            link.send(poll, t)
        yield from link.receive(start + wait)

    for data, addr in replies():
        if artnet_opcode(data) != OP_POLL_REPLY:
            continue
        parsed = parse_poll_reply(data)
        if parsed is None:
            continue
        short, long_name, ports = parsed
        node = nodes.setdefault(addr, Node(addr=addr, short_name=short, long_name=long_name))
        for p in ports:
            if p not in node.raw_ports:
                node.raw_ports.append(p)
    result = []
    for node in nodes.values():
        for n, (_bind, _idx, pa, rdm_off) in enumerate(sorted(node.raw_ports), 1):
            node.ports.append(NodePort(number=n, port_address=pa, rdm_disabled=rdm_off))
        if node.ports:
            result.append(node)
    return sorted(result, key=lambda n: (socket.inet_aton(n.ip), n.addr[1]))


def read_tods(link: ArtNetLink, nodes, timing: Timing, flush: bool):
    """Return {(node addr, port address): [uid, ...]}."""
    node_addrs = {n.addr for n in nodes}
    node_ips = {n.addr[0]: n.addr for n in nodes}
    pending = {(node.addr, p.port_address): {"total": None, "uids": [], "answered": False}
               for node in nodes for p in node.ports}

    def absorb(data, addr):
        if artnet_opcode(data) != OP_TOD_DATA or addr[0] not in node_ips:
            return
        tod = parse_tod_data(data)
        if tod is None or not tod.ok:
            return
        entry = pending.get((addr if addr in node_addrs else node_ips[addr[0]], (tod.net << 8) | tod.sub_uni))
        if entry is None:
            return
        if tod.block_count == 0:  # first block of a fresh list
            entry["uids"] = []
        entry["total"] = tod.uid_total
        entry["answered"] = True
        for uid in tod.uids:
            if uid not in entry["uids"]:
                entry["uids"].append(uid)

    if flush:
        for node in nodes:
            for port in node.ports:
                link.send(build_tod_control(port.net, ATC_FLUSH, port.sub_uni), node.addr)
        # Nodes send each port's list when discovery finishes; keep those in case a reply below is lost.
        for data, addr in link.receive(time.monotonic() + timing.discovery_wait):
            absorb(data, addr)
    for entry in pending.values():
        entry["answered"] = False
    for node in nodes:
        by_net = {}
        for port in node.ports:
            by_net.setdefault(port.net, set()).add(port.sub_uni)
        for net, subs in by_net.items():
            link.send(build_tod_request(net, sorted(subs)), node.addr)

    def done():
        return all(p["answered"] and len(p["uids"]) >= (p["total"] or 0) for p in pending.values())

    if pending:
        for data, addr in link.receive(time.monotonic() + timing.tod_timeout):
            absorb(data, addr)
            if done():
                break
    return {k: v["uids"] for k, v in pending.items()}


# --- RDM client --------------------------------------------------------------

@dataclass
class DeviceInfo:
    model_id: int
    category: int
    software_version: int
    footprint: int
    personality: int
    personality_count: int
    start_address: int

    @classmethod
    def parse(cls, pd: bytes):
        if len(pd) < 19:
            raise RdmError(f"DEVICE_INFO too short ({len(pd)} bytes)")
        (_proto, model, category, sw, footprint, current, count, address, _subs,
         _sensors) = struct.unpack_from(">HHHIHBBHHB", pd)
        return cls(model, category, sw, footprint, current, count, address)


@dataclass
class Fixture:
    uid: bytes
    node: Node
    port: NodePort
    info: DeviceInfo | None = None
    manufacturer: str = ""
    model: str = ""
    error: str = ""
    descriptions: dict = field(default_factory=dict)
    supported: list | None = None

    @property
    def esta_id(self):
        return struct.unpack(">H", self.uid[:2])[0]

    @property
    def key(self):
        return (self.esta_id, self.info.model_id) if self.info else None

    @property
    def location(self):
        return f"{self.node.ip} {self.port.label}"

    @property
    def name(self):
        return f"{self.manufacturer or f'ESTA 0x{self.esta_id:04X}'} {self.model or '?'}"


class RdmClient:
    def __init__(self, link: ArtNetLink, timing: Timing):
        self.link = link
        self.timing = timing
        self.src = struct.pack(">HI", CONTROLLER_ESTA_ID, random.getrandbits(32))
        self.tn = random.randrange(256)

    def _transact(self, fx: Fixture, cc: int, pid: int, pd: bytes) -> RdmResponse:
        for _attempt in range(self.timing.rdm_retries + 1):
            self.tn = (self.tn + 1) & 0xFF
            tn = self.tn
            rdm = build_rdm(fx.uid, self.src, tn, cc, pid, pd)
            self.link.send(build_artrdm(fx.port.net, fx.port.sub_uni, rdm[1:]), fx.node.addr)
            for data, _addr in self.link.receive(time.monotonic() + self.timing.rdm_timeout):
                if artnet_opcode(data) != OP_RDM:
                    continue
                resp = parse_artrdm(data)
                if (resp is None or resp.src != fx.uid or resp.tn != tn
                        or resp.cc != cc + 1 or resp.pid != pid):
                    continue
                return resp
        raise RdmTimeout(f"no answer to PID 0x{pid:04X}")

    def request(self, fx: Fixture, cc: int, pid: int, pd: bytes = b"") -> RdmResponse:
        """Send a request; returns an ACK or ACK_TIMER response, raises on NACK/timeout."""
        collected = b""
        for _ in range(32):
            resp = self._transact(fx, cc, pid, pd)
            if resp.response_type == RESPONSE_ACK_OVERFLOW:
                collected += resp.pd
                continue
            if resp.response_type == RESPONSE_NACK:
                reason = struct.unpack(">H", resp.pd[:2])[0] if len(resp.pd) >= 2 else 0xFFFF
                raise RdmNack(pid, reason)
            if resp.response_type == RESPONSE_ACK:
                resp.pd = collected + resp.pd
                return resp
            if resp.response_type == RESPONSE_ACK_TIMER:
                return resp
            raise RdmError(f"unknown response type {resp.response_type}")
        raise RdmError("too many ACK_OVERFLOW parts")

    @staticmethod
    def _timer_delay(resp: RdmResponse) -> float:
        tenths = struct.unpack(">H", resp.pd[:2])[0] if len(resp.pd) >= 2 else 10
        return min(tenths / 10.0, 10.0)

    def get(self, fx: Fixture, pid: int, pd: bytes = b"") -> bytes:
        for _ in range(4):
            resp = self.request(fx, GET_COMMAND, pid, pd)
            if resp.response_type == RESPONSE_ACK:
                return resp.pd
            time.sleep(self._timer_delay(resp))  # ACK_TIMER: device busy, ask again later
        raise RdmError(f"fixture stayed busy answering PID 0x{pid:04X}")

    def set(self, fx: Fixture, pid: int, pd: bytes):
        resp = self.request(fx, SET_COMMAND, pid, pd)
        if resp.response_type == RESPONSE_ACK_TIMER:
            time.sleep(self._timer_delay(resp))  # accepted, applied later; we verify afterwards

    def get_device_info(self, fx: Fixture) -> DeviceInfo:
        return DeviceInfo.parse(self.get(fx, PID_DEVICE_INFO))

    def get_text(self, fx: Fixture, pid: int) -> str:
        try:
            return clean_text(self.get(fx, pid))
        except RdmError:
            return ""

    def get_personality_description(self, fx: Fixture, number: int):
        """(footprint, description) or None if the fixture can't say."""
        if number in fx.descriptions:
            return fx.descriptions[number]
        try:
            pd = self.get(fx, PID_DMX_PERSONALITY_DESCRIPTION, bytes([number]))
            result = (struct.unpack_from(">H", pd, 1)[0], clean_text(pd[3:])) if len(pd) >= 3 else None
        except RdmNack:
            result = None
        fx.descriptions[number] = result
        return result

    def set_personality(self, fx: Fixture, number: int):
        self.set(fx, PID_DMX_PERSONALITY, bytes([number]))

    def set_start_address(self, fx: Fixture, address: int):
        self.set(fx, PID_DMX_START_ADDRESS, struct.pack(">H", address))

    def get_supported(self, fx: Fixture) -> list:
        """PIDs from SUPPORTED_PARAMETERS, without duplicates (some fixtures repeat entries)."""
        if fx.supported is None:
            try:
                pd = self.get(fx, PID_SUPPORTED_PARAMETERS)
                pids = [struct.unpack_from(">H", pd, i)[0] for i in range(0, len(pd) - 1, 2)]
            except RdmError:
                pids = []
            fx.supported = list(dict.fromkeys(pids))
        return fx.supported

    def get_parameter_description(self, fx: Fixture, pid: int) -> "ParameterDescription":
        pd = self.get(fx, PID_PARAMETER_DESCRIPTION, struct.pack(">H", pid))
        if len(pd) < 20:
            raise RdmError(f"PARAMETER_DESCRIPTION for 0x{pid:04X} too short")
        (_pid, size, data_type, command_class, _type, _unit, _prefix, minimum, maximum,
         default) = struct.unpack_from(">HBBBBBBIII", pd)
        return ParameterDescription(size, data_type, command_class, minimum, maximum, default,
                                    clean_text(pd[20:]))

    def is_at_factory_defaults(self, fx: Fixture) -> bool:
        pd = self.get(fx, PID_FACTORY_DEFAULTS)
        return bool(pd) and pd[0] != 0

    def factory_reset(self, fx: Fixture):
        """Send FACTORY_DEFAULTS and wait for the fixture to come back.

        Returns "confirmed" (fixture reports it is at factory defaults), "unconfirmed" (it answers again
        but never sets that flag - some firmware, e.g. ACME BLB 10 IP V17, doesn't) or None (no answer).
        """
        self.set(fx, PID_FACTORY_DEFAULTS, b"")
        time.sleep(self.timing.settle)
        fx.descriptions.clear()
        deadline = time.monotonic() + self.timing.factory_timeout
        answering_since = None
        while True:
            try:
                if self.is_at_factory_defaults(fx):
                    return "confirmed"
                answering_since = answering_since or time.monotonic()
            except RdmError:
                answering_since = None  # usually rebooting
            now = time.monotonic()
            if answering_since is not None and now - answering_since >= self.timing.factory_grace:
                return "unconfirmed"
            if now >= deadline:
                return "unconfirmed" if answering_since is not None else None
            time.sleep(0.5)

    def read_setting(self, fx: Fixture, row: "SettingRow") -> int:
        pd = self.get(fx, row.pid)
        if len(pd) < row.size:
            raise RdmError(f"reply for {row.display_name} too short")
        return int.from_bytes(pd[:row.size], "big")  # extra bytes (e.g. option count) ignored

    def write_setting(self, fx: Fixture, row: "SettingRow", value: int):
        if not 0 <= value < 256 ** row.size:
            raise RdmError(f"value {value} doesn't fit in {row.size} byte(s)")
        self.set(fx, row.pid, value.to_bytes(row.size, "big"))


@dataclass
class ParameterDescription:
    size: int
    data_type: int
    command_class: int
    minimum: int
    maximum: int
    default: int
    description: str


# --- personalities.csv -------------------------------------------------------

@dataclass
class ModeRow:
    manufacturer_id: int
    model_id: int
    manufacturer: str
    model: str
    personality: int
    footprint: int | None
    description: str
    ship_default: bool
    notes: str = ""

    @property
    def key(self):
        return (self.manufacturer_id, self.model_id)


def _parse_hex(text: str) -> int:
    t = text.strip().lower()
    if t.startswith("0x"):
        t = t[2:]
    return int(t, 16)


def load_table(path: str):
    if not os.path.exists(path):
        return []
    rows = []
    try:
        with open(path, newline="", encoding="utf-8-sig") as f:
            reader = csv.DictReader(f)
            missing = [c for c in ("manufacturer_id", "model_id", "personality", "ship_default")
                       if c not in (reader.fieldnames or [])]
            if missing:
                raise ToolError(f"{path}: missing column(s) {', '.join(missing)}")
            for line, rec in enumerate(reader, 2):
                rec = {k: (v or "").strip() for k, v in rec.items() if k}
                if not rec.get("manufacturer_id") or rec["manufacturer_id"].startswith("#"):
                    continue
                try:
                    rows.append(ModeRow(
                        manufacturer_id=_parse_hex(rec["manufacturer_id"]),
                        model_id=_parse_hex(rec["model_id"]),
                        manufacturer=rec.get("manufacturer", ""),
                        model=rec.get("model", ""),
                        personality=int(rec["personality"]),
                        footprint=int(rec["footprint"]) if rec.get("footprint") else None,
                        description=rec.get("description", ""),
                        ship_default=rec.get("ship_default", "").lower() in ("y", "yes", "x", "1", "true"),
                        notes=rec.get("notes", "")))
                except ValueError as e:
                    raise ToolError(f"{path} line {line}: {e}") from None
    except OSError as e:
        raise ToolError(f"Can't read {path}: {e}") from None
    return rows


def save_table(path: str, rows):
    rows = sorted(rows, key=lambda r: (r.manufacturer.lower(), r.model.lower(), r.key, r.personality))
    tmp = path + ".tmp"
    try:
        with open(tmp, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            w.writerow(CSV_FIELDS)
            for r in rows:
                w.writerow([f"0x{r.manufacturer_id:04X}", f"0x{r.model_id:04X}", r.manufacturer, r.model,
                            r.personality, "" if r.footprint is None else r.footprint, r.description,
                            "Y" if r.ship_default else "", r.notes])
        os.replace(tmp, path)
    except PermissionError:
        raise ToolError(f"Can't write {path} - is it open in Excel? Close it and run again.") from None


def model_defaults(rows):
    """{key: ModeRow} for models with exactly one default; {key: None} if none; 'multiple' if >1."""
    result = {}
    for r in rows:
        result.setdefault(r.key, None)
        if r.ship_default:
            result[r.key] = r if result[r.key] is None else "multiple"
    return result


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().lower()


def resolve_personality(client: RdmClient, fx: Fixture, row: ModeRow):
    """Find the fixture's personality number for the CSV default row. Returns (number, warning)."""
    count = fx.info.personality_count
    want = _norm(row.description)
    if 1 <= row.personality <= count:
        d = client.get_personality_description(fx, row.personality)
        if d is None:
            return row.personality, "fixture can't report mode names; going by mode number only"
        if _norm(d[1]) == want if want else row.footprint in (None, d[0]):
            return row.personality, None
    if want:
        for n in range(1, count + 1):
            d = client.get_personality_description(fx, n)
            if d and _norm(d[1]) == want:
                return n, (f"mode '{row.description}' is #{n} on this fixture "
                           f"(CSV says #{row.personality}, different firmware?) - using #{n}")
    elif row.footprint is not None:  # no name to go by: only accept a mode of the right size
        same = [n for n in range(1, count + 1)
                if (client.get_personality_description(fx, n) or (None,))[0] == row.footprint]
        if len(same) == 1:
            return same[0], (f"the {row.footprint} ch mode is #{same[0]} on this fixture "
                             f"(CSV says #{row.personality}, different firmware?) - using #{same[0]}")
    mode = f"'{row.description}'" if want else f"({row.footprint} ch)"
    raise RdmError(f"default mode #{row.personality} {mode} not found on this fixture "
                   f"(it has {count} modes) - run learn on a fixture with this firmware")


# --- settings.csv ------------------------------------------------------------

@dataclass
class StdSetting:
    name: str
    labels: dict | None = None
    desc_pid: int | None = None  # PID that names each option (GET with the option number)
    desc_text_offset: int = 1    # where the name starts in that PID's reply
    counted: bool = False        # GET returns [current, number of options]
    minimum: int = 0
    maximum: int = 255


_OFF_ON = {0: "Off", 1: "On"}
# Standard (E1.20 / E1.37-1) settings worth keeping at a standard. Mode and address are handled
# separately; labels, clocks, PINs, presets and actions (identify, reset, self-test) are never touched.
STANDARD_SETTINGS = {
    0x0343: StdSetting("Dimmer curve (standard RDM)", desc_pid=0x0344, counted=True, minimum=1),
    0x0345: StdSetting("Output response time", desc_pid=0x0346, counted=True, minimum=1),
    0x0347: StdSetting("Modulation frequency", desc_pid=0x0348, desc_text_offset=5, counted=True, minimum=1),
    0x0404: StdSetting("Lamp on mode", {0: "Off", 1: "DMX", 2: "On", 3: "After calibration"}, maximum=3),
    0x0500: StdSetting("Display invert", {0: "Off", 1: "On", 2: "Auto"}, maximum=2),
    0x0501: StdSetting("Display level"),
    0x0600: StdSetting("Pan invert", _OFF_ON, maximum=1),
    0x0601: StdSetting("Tilt invert", _OFF_ON, maximum=1),
    0x0602: StdSetting("Pan/tilt swap", _OFF_ON, maximum=1),
    0x0690: StdSetting("Identify mode", {0: "Quiet", 0xFF: "Loud"}),
}
CC_GET_SET = 0x03
DS_ASCII = 0x02
FACTORY_ROW_NAME = "Factory reset before applying settings"


@dataclass
class SettingRow:
    manufacturer_id: int
    model_id: int
    manufacturer: str
    model: str
    pid: int
    setting: str
    size: int = 1
    minimum: int = 0
    maximum: int = 255
    options: str = ""
    factory_value: int | None = None
    standard_value: int | None = None
    apply: bool = True
    notes: str = ""
    label_text: str = ""       # your name for the setting ("label" column)
    option_labels: str = ""    # your names for values, "0=Auto; 1=Silent"

    @property
    def key(self):
        return (self.manufacturer_id, self.model_id)

    @property
    def is_factory_reset(self):
        return self.pid == PID_FACTORY_DEFAULTS

    @property
    def display_name(self):
        return self.label_text or self.setting

    @property
    def fixture_option_map(self):
        return parse_options(self.options)

    @property
    def option_map(self):
        """Fixture's option names, with yours replacing them value by value."""
        return {**parse_options(self.options), **parse_options(self.option_labels)}

    def label(self, value):
        if value is None:
            return "-"
        name = self.option_map.get(value)
        return f"{value} ({name})" if name else str(value)


def format_options(options: dict) -> str:
    return "; ".join(f"{k}={v}" for k, v in sorted(options.items()))


def parse_options(text: str) -> dict:
    result = {}
    for part in text.split(";"):
        k, sep, v = part.partition("=")
        if sep and k.strip().isdigit():
            result[int(k)] = v.strip()
    return result


_OPTION_RE = re.compile(r"(\d+)\s*:\s*(.*?)(?=\s+\d+\s*:|$)")


def split_mfr_description(text: str):
    """'CURVE 1:Lin 2:Sq' -> ('CURVE', {1: 'Lin', 2: 'Sq'}). Several makers list options this way."""
    m = _OPTION_RE.search(text)
    if not m:
        return text.strip(), {}
    name = text[:m.start()].strip() or text.strip()
    return name, {int(k): v.strip() for k, v in _OPTION_RE.findall(text[m.start():])}


def _opt_int(text: str):
    return int(text) if text.strip() else None


def load_settings(path: str):
    if not os.path.exists(path):
        return []
    rows = []
    try:
        with open(path, newline="", encoding="utf-8-sig") as f:
            reader = csv.DictReader(f)
            missing = [c for c in ("manufacturer_id", "model_id", "pid", "standard_value", "apply")
                       if c not in (reader.fieldnames or [])]
            if missing:
                raise ToolError(f"{path}: missing column(s) {', '.join(missing)}")
            for line, rec in enumerate(reader, 2):
                rec = {k: (v or "").strip() for k, v in rec.items() if k}
                if not rec.get("manufacturer_id") or rec["manufacturer_id"].startswith("#"):
                    continue
                try:
                    rows.append(SettingRow(
                        manufacturer_id=_parse_hex(rec["manufacturer_id"]),
                        model_id=_parse_hex(rec["model_id"]),
                        manufacturer=rec.get("manufacturer", ""), model=rec.get("model", ""),
                        pid=_parse_hex(rec["pid"]), setting=rec.get("setting", ""),
                        size=int(rec.get("size") or 1),
                        minimum=int(rec.get("minimum") or 0), maximum=int(rec.get("maximum") or 255),
                        options=rec.get("options", ""),
                        label_text=rec.get("label", ""), option_labels=rec.get("option_labels", ""),
                        factory_value=_opt_int(rec.get("factory_value", "")),
                        standard_value=_opt_int(rec.get("standard_value", "")),
                        apply=rec.get("apply", "").lower() in ("y", "yes", "x", "1", "true"),
                        notes=rec.get("notes", "")))
                except ValueError as e:
                    raise ToolError(f"{path} line {line}: {e}") from None
    except OSError as e:
        raise ToolError(f"Can't read {path}: {e}") from None
    return rows


def save_settings(path: str, rows):
    def order(r):
        return (r.manufacturer.lower(), r.model.lower(), r.key, not r.is_factory_reset, r.pid)
    tmp = path + ".tmp"
    try:
        with open(tmp, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            w.writerow(SETTINGS_FIELDS)
            for r in sorted(rows, key=order):
                w.writerow([f"0x{r.manufacturer_id:04X}", f"0x{r.model_id:04X}", r.manufacturer, r.model,
                            f"0x{r.pid:04X}", r.setting, r.label_text, r.size, r.minimum, r.maximum, r.options,
                            r.option_labels,
                            "" if r.factory_value is None else r.factory_value,
                            "" if r.standard_value is None else r.standard_value,
                            "Y" if r.apply else "", r.notes])
        os.replace(tmp, path)
    except PermissionError:
        raise ToolError(f"Can't write {path} - is it open in Excel? Close it and run again.") from None


def settings_by_model(rows):
    result = {}
    for r in rows:
        result.setdefault(r.key, []).append(r)
    return result


def read_model_settings(client: RdmClient, fx: Fixture, note: str):
    """Read every adjustable setting the fixture offers. Values become factory and standard values."""
    base = dict(manufacturer_id=fx.esta_id, model_id=fx.info.model_id, manufacturer=fx.manufacturer,
                model=fx.model, notes=note)
    supported = client.get_supported(fx)
    rows = []
    if PID_FACTORY_DEFAULTS in supported:
        rows.append(SettingRow(pid=PID_FACTORY_DEFAULTS, setting=FACTORY_ROW_NAME, size=0, minimum=0,
                               maximum=0, apply=True, **base))
    for pid in supported:
        try:
            if pid in STANDARD_SETTINGS:
                std = STANDARD_SETTINGS[pid]
                pd = client.get(fx, pid)
                if not pd:
                    continue
                options, maximum = dict(std.labels or {}), std.maximum
                if std.counted and len(pd) >= 2:
                    maximum = pd[1]
                    if std.desc_pid:
                        for n in range(1, pd[1] + 1):
                            try:
                                d = client.get(fx, std.desc_pid, bytes([n]))
                                options[n] = clean_text(d[std.desc_text_offset:])
                            except RdmError:
                                pass
                rows.append(SettingRow(pid=pid, setting=std.name, size=1, minimum=std.minimum, maximum=maximum,
                                       options=format_options(options), factory_value=pd[0],
                                       standard_value=pd[0], **base))
            elif 0x8000 <= pid <= 0xFFDF:  # manufacturer-specific
                desc = client.get_parameter_description(fx, pid)
                if (desc.command_class != CC_GET_SET or desc.size not in (1, 2, 4)
                        or desc.data_type == DS_ASCII):
                    continue  # read-only, an action, or text: not a setting
                pd = client.get(fx, pid)
                if len(pd) < desc.size:
                    continue
                value = int.from_bytes(pd[:desc.size], "big")
                name, options = split_mfr_description(desc.description)
                cap = 256 ** desc.size - 1
                rows.append(SettingRow(pid=pid, setting=name or f"PID 0x{pid:04X}", size=desc.size,
                                       minimum=min(desc.minimum, cap), maximum=min(desc.maximum or cap, cap),
                                       options=format_options(options), factory_value=value,
                                       standard_value=value, **base))
        except RdmError:
            continue
    return rows


# --- Console (the GUI swaps this for its own) --------------------------------

class Console:
    def say(self, text: str = ""):
        print(text, flush=True)

    def confirm(self, question: str) -> bool:
        print(f"\n{question}\nType YES to continue: ", end="", flush=True)
        return sys.stdin.readline().strip().upper() == "YES"

    def show_fixtures(self, assessments):
        """Hook for the GUI: called with the per-fixture assessments after list/reset."""

    def found_fixtures(self, fixtures):
        """Hook for the GUI: every fixture a scan found (where it is, which model, its address)."""

    def found_nodes(self, addrs):
        """Hook for the GUI: the nodes this scan used, so the next scan can go straight to them."""


# --- Scan --------------------------------------------------------------------

def scan(args, timing: Timing, ui: Console):
    link = ArtNetLink(args.bind or "", args.listen_port, args.verbose)
    client = RdmClient(link, timing)
    nodes = []
    known = [] if args.node else list(getattr(args, "known_nodes", None) or [])
    if known:  # ask the nodes of the last scan directly, and listen for new ones in the same, shorter, wait
        targets = known + [t for t in poll_targets(args.node, args.bind) if t not in known]
        nodes = discover_nodes(link, targets, min(timing.poll_wait, KNOWN_NODE_WAIT))
        if not {tuple(k) for k in known} <= {n.addr for n in nodes}:
            ui.say("A node from the last scan didn't answer.")
            nodes = []  # search again, for longer
    if not nodes:
        ui.say("Looking for Art-Net nodes...")
        nodes = discover_nodes(link, poll_targets(args.node, args.bind), timing.poll_wait)
    if not nodes:
        link.close()
        raise ToolError("No Art-Net node answered. Check that the EN6 IP is powered and cabled, that this "
                        "computer's network card is on the same network (e.g. 2.x.x.x), and try "
                        "--bind <this PC's IP> or --node <node IP>.")
    ui.found_nodes([n.addr for n in nodes])
    for node in nodes:
        ui.say(f"  {node.ip}  {node.long_name or node.short_name}  ({len(node.ports)} output port(s))")
        if not args.bind and not _on_same_network(node.ip, local_ipv4s()):
            ui.say(f"    warning: this PC has no IP address on {node.ip}'s network, so RDM will probably "
                   f"fail. Turn on the node's DHCP server (PC adapter on 'obtain automatically') or give "
                   f"the adapter a fixed IP like 2.0.0.10 / 255.0.0.0.")
        for port in node.ports:
            if port.rdm_disabled:
                ui.say(f"    warning: RDM is switched off on {port.label} - enable it in the node's settings")
    ui.say("Running RDM discovery (a few seconds)...")
    tods = read_tods(link, nodes, timing, flush=not args.no_flush)
    fixtures, seen = [], set()
    for node in nodes:
        for port in node.ports:
            for uid in tods.get((node.addr, port.port_address), []):
                if uid not in seen:
                    seen.add(uid)
                    fixtures.append(Fixture(uid=uid, node=node, port=port))
    ui.say(f"Found {len(fixtures)} fixture(s).")
    for fx in fixtures:
        try:
            fx.info = client.get_device_info(fx)
            fx.manufacturer = client.get_text(fx, PID_MANUFACTURER_LABEL)
            fx.model = client.get_text(fx, PID_DEVICE_MODEL_DESCRIPTION) or f"model 0x{fx.info.model_id:04X}"
        except RdmError as e:
            fx.error = str(e)
    ui.found_fixtures(fixtures)
    return link, client, fixtures


def _row(cols, widths):
    return "  ".join(str(c).ljust(w) for c, w in zip(cols, widths)).rstrip()


def print_table(ui, headers, rows):
    widths = [max(len(str(x)) for x in col) for col in zip(headers, *rows)] if rows else [len(h) for h in headers]
    ui.say(_row(headers, widths))
    ui.say(_row(["-" * w for w in widths], widths))
    for r in rows:
        ui.say(_row(r, widths))


# --- Per-fixture check (shared by list, reset and the GUI) -------------------

@dataclass
class Assessment:
    fx: Fixture
    kind: str = "ok"  # ok | change | skip | failed
    message: str = ""
    target_mode: int | None = None
    factory_reset: bool = False
    settings: list = field(default_factory=list)          # SettingRows to enforce
    setting_changes: list = field(default_factory=list)   # (SettingRow, current value)
    notes: list = field(default_factory=list)
    mode_text: str = ""

    @property
    def status(self):
        if self.kind == "ok":
            return "OK - reset done" if self.message == "reset done" else "OK (at standard)"
        if self.kind == "change":
            return f"needs reset: {self.message}"
        return self.message


def assess(client: RdmClient, fx: Fixture, mode_defaults, model_settings, csv_name="personalities.csv"):
    a = Assessment(fx)
    if fx.error:
        a.kind, a.message = "skip", f"no response ({fx.error})"
        return a
    info = fx.info
    d = client.get_personality_description(fx, info.personality)
    a.mode_text = f"{info.personality}/{info.personality_count} {d[1] if d else ''}".strip()
    row = mode_defaults.get(fx.key, "missing")
    if row == "missing":
        a.kind, a.message = "skip", f"model not in {csv_name} (run learn)"
        return a
    if row is None:
        a.kind, a.message = "skip", "no ship_default=Y for this model in the CSV"
        return a
    if row == "multiple":
        a.kind, a.message = "skip", "more than one ship_default=Y for this model in the CSV"
        return a
    try:
        a.target_mode, warning = resolve_personality(client, fx, row)
    except RdmError as e:
        a.kind, a.message = "failed", str(e)
        return a
    if warning:
        a.notes.append(warning)
    changes, unread = [], []
    factory_reset_enabled = False
    for s in model_settings.get(fx.key, []):
        if not s.apply:
            continue
        if s.is_factory_reset:
            factory_reset_enabled = True
            continue
        if s.standard_value is None:
            continue
        a.settings.append(s)
        try:
            current = client.read_setting(fx, s)
        except RdmError as e:
            a.notes.append(f"{s.display_name}: can't read ({e})")
            unread.append(s.display_name)
            continue
        if current != s.standard_value:
            a.setting_changes.append((s, current))
    if info.personality != a.target_mode:
        changes.append(f"mode {info.personality} -> {a.target_mode}")
    if info.start_address != 1:
        changes.append(f"addr {info.start_address} -> 1")
    changes += [f"{s.display_name} {s.label(cur)} -> {s.label(s.standard_value)}" for s, cur in a.setting_changes]
    # Factory reset only when something is off-standard: once the standard differs from factory, the
    # fixture never reports "at factory defaults" again, and we don't want a reboot on every run.
    if changes and factory_reset_enabled:
        try:
            a.factory_reset = not client.is_at_factory_defaults(fx)
        except RdmError as e:
            a.notes.append(f"can't read factory-default state ({e})")
        if a.factory_reset:
            changes.insert(0, "factory reset")
    if changes:
        a.kind, a.message = "change", ", ".join(changes)
    elif unread:  # nothing known to be wrong, but not known to be right either
        a.kind, a.message = "skip", f"couldn't read {', '.join(unread)}"
    else:
        a.message = f"already at default (mode {a.target_mode}, addr 1)"
    return a


def apply_assessment(client: RdmClient, a: Assessment, timing: Timing, ui: Console):
    """Bring one fixture to its standard. Returns a list of problems (empty = success)."""
    fx, target = a.fx, a.target_mode
    if a.factory_reset:
        ui.say(f"        factory reset (the fixture may reboot)...")
        if not client.factory_reset(fx):
            return ["fixture didn't answer after the factory reset"]
        info = _wait_for_info(client, fx, timing, lambda i: True)
    else:
        info = fx.info
    if info.personality != target:
        client.set_personality(fx, target)
        time.sleep(timing.settle)
        info = _wait_for_info(client, fx, timing, lambda i: i.personality == target)
    if info.start_address != 1:
        client.set_start_address(fx, 1)
    info = _wait_for_info(client, fx, timing, lambda i: i.personality == target and i.start_address == 1)
    problems = []
    if info.personality != target or info.start_address != 1:
        problems.append(f"fixture now reports mode {info.personality}, addr {info.start_address}")
    for s in a.settings:
        try:
            if client.read_setting(fx, s) != s.standard_value:
                client.write_setting(fx, s, s.standard_value)
                now = client.read_setting(fx, s)
                if now != s.standard_value:
                    problems.append(f"{s.display_name} is {s.label(now)}, wanted {s.label(s.standard_value)}")
        except RdmError as e:
            problems.append(f"{s.display_name}: {e}")
    return problems


def refresh_assessment(client: RdmClient, a: Assessment):
    """After a change: the mode and address as the fixture reports them now."""
    try:
        a.fx.info = info = client.get_device_info(a.fx)
        d = client.get_personality_description(a.fx, info.personality)
    except RdmError:
        return  # keep the last known values; the problem itself is reported by the reset
    a.mode_text = f"{info.personality}/{info.personality_count} {d[1] if d else ''}".strip()


# --- Commands ----------------------------------------------------------------

def _load_all(args):
    return model_defaults(load_table(args.csv)), settings_by_model(load_settings(args.settings))


def cmd_list(args, timing, ui):
    mode_defaults, model_settings = _load_all(args)
    link, client, fixtures = scan(args, timing, ui)
    try:
        assessments = [assess(client, fx, mode_defaults, model_settings, os.path.basename(args.csv))
                       for fx in fixtures]
    finally:
        link.close()
    rows = [[a.fx.location, format_uid(a.fx.uid), a.fx.name if a.fx.info else "?", a.mode_text,
             a.fx.info.start_address if a.fx.info else "", a.status] for a in assessments]
    ui.say()
    print_table(ui, ["Where", "UID", "Fixture", "Mode", "Addr", "Status"], rows)
    for a in assessments:
        for note in a.notes:
            ui.say(f"  note {format_uid(a.fx.uid)}: {note}")
    ui.show_fixtures(assessments)
    return 0


def cmd_inspect(args, timing, ui):
    link, client, fixtures = scan(args, timing, ui)
    try:
        for fx in fixtures:
            ui.say()
            if fx.error:
                ui.say(f"{format_uid(fx.uid)} at {fx.location}: no response ({fx.error})")
                continue
            ui.say(f"{fx.name}  {format_uid(fx.uid)}  at {fx.location}  "
                   f"(model 0x{fx.esta_id:04X}/0x{fx.info.model_id:04X}, fw 0x{fx.info.software_version:08X})")
            rows = read_model_settings(client, fx, "")
            if not rows:
                ui.say("  no adjustable settings over RDM")
                continue
            table = []
            for r in rows:
                if r.is_factory_reset:
                    try:
                        state = "yes" if client.is_at_factory_defaults(fx) else "no"
                    except RdmError:
                        state = "?"
                    table.append([f"0x{r.pid:04X}", "Factory reset available", f"at factory defaults: {state}", ""])
                else:
                    table.append([f"0x{r.pid:04X}", r.display_name, r.label(r.factory_value),
                                  r.options or f"{r.minimum}-{r.maximum}"])
            print_table(ui, ["PID", "Setting", "Current", "Options"], table)
    finally:
        link.close()
    return 0


def parse_model_keys(values):
    """--relearn values: 'all' or 'MMMM:DDDD' (manufacturer:model, hex). Returns a set of keys or 'all'."""
    keys = set()
    for v in values or []:
        if v.strip().lower() == "all":
            return "all"
        try:
            esta, model = v.split(":")
            keys.add((_parse_hex(esta), _parse_hex(model)))
        except ValueError:
            raise ToolError(f"--relearn {v}: use 'all' or manufacturer:model in hex, e.g. 3806:07E6") from None
    return keys


def merge_modes(old_rows, new_rows):
    """Replace the modes of re-learned models, keeping your ship-default choice (matched by mode name)."""
    new_keys = {n.key for n in new_rows}
    for key in new_keys:
        old_default = next((r for r in old_rows if r.key == key and r.ship_default), None)
        if old_default is None:
            continue
        fresh = [n for n in new_rows if n.key == key]
        match = (next((n for n in fresh if old_default.description
                       and _norm(n.description) == _norm(old_default.description)), None)
                 or next((n for n in fresh if n.personality == old_default.personality), None))
        if match:
            for n in fresh:
                n.ship_default = n is match
    return [r for r in old_rows if r.key not in new_keys] + list(new_rows)


def merge_settings(old_rows, new_rows):
    """Replace the settings of re-learned models, keeping your names, Apply choices and any standard value
    you changed from factory. Returns (rows, settings the firmware no longer offers)."""
    new_keys = {n.key for n in new_rows}
    old_by_pid = {(r.key, r.pid): r for r in old_rows}
    for n in new_rows:
        o = old_by_pid.get((n.key, n.pid))
        if o:
            n.label_text, n.option_labels, n.apply = o.label_text, o.option_labels, o.apply
            if o.standard_value != o.factory_value:
                n.standard_value = o.standard_value
    fresh_pids = {(n.key, n.pid) for n in new_rows}
    dropped = [o for o in old_rows if o.key in new_keys and (o.key, o.pid) not in fresh_pids]
    return [r for r in old_rows if r.key not in new_keys] + list(new_rows), dropped


def cmd_learn(args, timing, ui):
    for path in (args.csv, args.settings):  # check before any fixture is factory-reset
        if os.path.exists(path) and not os.access(path, os.W_OK):
            raise ToolError(f"{os.path.basename(path)} is read-only, so nothing can be learned. "
                            f"Untick Read-only in the file's Properties.")
    table = load_table(args.csv)
    settings = load_settings(args.settings)
    known_modes, known_settings = {r.key for r in table}, {r.key for r in settings}
    relearn = parse_model_keys(getattr(args, "relearn", None))

    def relearning(key):
        return relearn == "all" or key in relearn
    link, client, fixtures = scan(args, timing, ui)
    added_modes, added_settings = [], []
    try:
        models = {}
        for fx in fixtures:
            if fx.error:
                ui.say(f"  skipped {format_uid(fx.uid)} at {fx.location}: {fx.error}")
                continue
            models.setdefault(fx.key, []).append(fx)
        todo = []
        for key, fxs in models.items():
            fx = fxs[0]
            need_modes = key not in known_modes or relearning(key)
            need_settings = key not in known_settings or relearning(key)
            if relearning(key) and (key in known_modes or key in known_settings):
                ui.say(f"  {fx.name}: re-learning (your names, standard values and Apply choices are kept)")
            if need_modes and fx.info.personality_count == 0:
                ui.say(f"  {fx.name}: reports no DMX modes")
                need_modes = False
            if not need_modes and not need_settings:
                ui.say(f"  {fx.name}: already in {os.path.basename(args.csv)} and "
                       f"{os.path.basename(args.settings)} - not changed")
                continue
            todo.append((fx, fxs, need_modes, need_settings))
        resettable = [] if args.no_factory_reset else [
            t[0] for t in todo if PID_FACTORY_DEFAULTS in client.get_supported(t[0])]
        do_reset = False
        if resettable:
            lines = "\n".join(f"  - {fx.name}  {format_uid(fx.uid)}  at {fx.location}" for fx in resettable)
            if args.dry_run:
                ui.say(f"Dry run: learn would factory reset:\n{lines}")
            else:
                do_reset = args.yes or ui.confirm(
                    f"To record the real factory settings, learn will FACTORY RESET one fixture of each new "
                    f"model:\n{lines}")
                if not do_reset:
                    ui.say("No factory reset: values will be recorded as the fixtures are now (NOT confirmed "
                           "factory defaults).")
        today = datetime.date.today().isoformat()
        for fx, fxs, need_modes, need_settings in todo:
            from_factory = False
            if do_reset and fx in resettable:
                ui.say(f"  {fx.name} {format_uid(fx.uid)}: factory reset...")
                result = client.factory_reset(fx)
                if result:
                    from_factory = True
                    fx.info = _wait_for_info(client, fx, timing, lambda i: True)
                    if result == "unconfirmed":
                        ui.say("    note: the fixture accepted the reset but doesn't report its factory state")
                else:
                    ui.say("    warning: fixture didn't answer after the factory reset; recording values as found")
            source = "after factory reset" if from_factory else "as found, not confirmed factory"
            note = f"learned {today} {source} from {format_uid(fx.uid)} fw 0x{fx.info.software_version:08X}"
            info = fx.info
            if need_modes:
                currents = sorted({f.info.personality for f in fxs})
                if len(currents) > 1 and not from_factory:
                    ui.say(f"    warning: {len(fxs)} x {fx.name} are in different modes {currents}")
                ui.say(f"  {fx.name}: adding {info.personality_count} modes, default = mode {info.personality}"
                       f" ({source})")
                for n in range(1, info.personality_count + 1):
                    d = client.get_personality_description(fx, n)
                    added_modes.append(ModeRow(
                        manufacturer_id=fx.key[0], model_id=fx.key[1], manufacturer=fx.manufacturer,
                        model=fx.model, personality=n, footprint=d[0] if d else None,
                        description=d[1] if d else "", ship_default=(n == info.personality), notes=note))
            elif from_factory:
                default = model_defaults(table).get(fx.key)
                if isinstance(default, ModeRow) and default.personality != info.personality:
                    ui.say(f"    note: factory mode is {info.personality}, but {os.path.basename(args.csv)} "
                           f"has mode {default.personality} as default - left as is")
            if need_settings:
                rows = read_model_settings(client, fx, note)
                added_settings += rows
                count = sum(not r.is_factory_reset for r in rows)
                if not rows and not need_modes:
                    ui.say(f"  {fx.name}: already in {os.path.basename(args.csv)}; no adjustable settings "
                           f"over RDM")
                else:
                    ui.say(f"  {fx.name}: {count} adjustable setting(s)"
                           + (", factory reset supported" if any(r.is_factory_reset for r in rows) else ""))
    finally:
        link.close()
    if not added_modes and not added_settings:
        ui.say("Nothing new to add.")
        return 0
    if args.dry_run:
        ui.say("Dry run - no file changed.")
        return 0
    if added_modes:
        save_table(args.csv, merge_modes(table, added_modes))
        ui.say(f"Wrote {len(added_modes)} mode row(s) to {args.csv}.")
    if added_settings:
        merged, dropped = merge_settings(settings, added_settings)
        for d in dropped:
            ui.say(f"  note: {d.manufacturer} {d.model} no longer offers '{d.display_name}' - removed")
        save_settings(args.settings, merged)
        ui.say(f"Wrote {len(added_settings)} setting row(s) to {args.settings}.")
    ui.say("Check the new models in Settings > Standards (or the CSV files): the default mode and each "
           "setting's standard value.")
    return 0


def _wait_for_info(client, fx, timing, want):
    """Re-read DEVICE_INFO until want(info) or timeout; fixtures may reboot after a change."""
    deadline = time.monotonic() + max(timing.verify_timeout, 0.1)
    last_error = None
    while True:
        try:
            info = client.get_device_info(fx)
            if want(info):
                return info
            last_error = None
        except RdmError as e:
            info, last_error = None, e
        if time.monotonic() >= deadline:
            if info is None:
                raise last_error
            return info
        time.sleep(0.5)


def cmd_reset(args, timing, ui):
    mode_defaults, model_settings = _load_all(args)
    link, client, fixtures = scan(args, timing, ui)
    failures, changed, skipped = [], 0, 0
    try:
        assessments = []
        ui.say()
        for fx in fixtures:
            a = assess(client, fx, mode_defaults, model_settings, os.path.basename(args.csv))
            assessments.append(a)
            where = f"{fx.location}  {format_uid(fx.uid)} {fx.name if fx.info else ''}".rstrip()
            for note in a.notes:
                ui.say(f"  note  {where}: {note}")
            if a.kind == "skip":
                ui.say(f"  SKIP  {where}: {a.message}")
                skipped += 1
            elif a.kind == "failed":
                ui.say(f"  FAILED {where}: {a.message}")
                failures.append(fx)
            elif a.kind == "ok":
                ui.say(f"  ok    {where}: {a.message}")
            else:
                ui.say(f"  plan  {where}: {a.message}")
        plan = [a for a in assessments if a.kind == "change"]
        ui.show_fixtures(assessments)
        if not plan:
            ui.say("\nNothing to change.")
        elif args.dry_run:
            ui.say(f"\nDry run - {len(plan)} fixture(s) would be changed, nothing was sent.")
        elif args.yes or ui.confirm(f"Change {len(plan)} fixture(s) as planned above?"):
            ui.say()
            for a in plan:
                where = f"{a.fx.location}  {format_uid(a.fx.uid)} {a.fx.name}"
                ui.say(f"  {where}")
                try:
                    problems = apply_assessment(client, a, timing, ui)
                except RdmError as e:
                    problems = [str(e)]
                refresh_assessment(client, a)
                if problems:
                    ui.say(f"  FAILED {where}: {'; '.join(problems)}")
                    failures.append(a.fx)
                    a.kind, a.message = "failed", "; ".join(problems)
                else:
                    ui.say(f"  done  {where}: at standard")
                    a.kind, a.message = "ok", "reset done"
                    changed += 1
        else:
            ui.say("Cancelled - nothing was changed.")
            ui.show_fixtures(assessments)
            return 0
    finally:
        link.close()
    ui.show_fixtures(assessments)
    ui.say(f"\nSummary: {changed} changed, {len(failures)} failed, {skipped} skipped, {len(fixtures)} found.")
    return 1 if failures else 0


# --- Main --------------------------------------------------------------------

def default_path(name):
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), name)


def build_parser():
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--bind", metavar="IP", help="this PC's IP on the lighting network (e.g. 2.0.0.10)")
    common.add_argument("--node", metavar="IP", action="append",
                        help="talk to this node only instead of broadcasting (repeatable)")
    common.add_argument("--csv", default=default_path("personalities.csv"),
                        help="mode table (default: personalities.csv next to this script)")
    common.add_argument("--settings", default=default_path("settings.csv"),
                        help="settings table (default: settings.csv next to this script)")
    common.add_argument("--dry-run", action="store_true", help="show what would change, change nothing")
    common.add_argument("-y", "--yes", action="store_true", help="don't ask for confirmation")
    common.add_argument("--no-flush", action="store_true",
                        help="use the node's existing fixture list instead of running a fresh RDM discovery")
    common.add_argument("--discovery-wait", type=float, metavar="SEC",
                        help="seconds to let the node run RDM discovery (default 6)")
    common.add_argument("-v", "--verbose", action="store_true", help="print every Art-Net packet")
    common.add_argument("--listen-port", type=int, default=ARTNET_PORT, help=argparse.SUPPRESS)
    common.add_argument("--test-timing", action="store_true", help=argparse.SUPPRESS)

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--version", action="version", version=f"%(prog)s {VERSION}")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list", parents=[common], help="show fixtures, modes, addresses and what needs a reset")
    p = sub.add_parser("learn", parents=[common], help="add new fixture models (modes and settings)")
    p.add_argument("--no-factory-reset", action="store_true",
                   help="record settings as found instead of factory-resetting a fixture first")
    p.add_argument("--relearn", metavar="MODEL", action="append",
                   help="learn a known model again (e.g. after a firmware update): manufacturer:model in hex "
                        "such as 3806:07E6, or 'all'. Keeps your names, standard values and Apply choices")
    sub.add_parser("reset", parents=[common], help="bring fixtures to the standard (factory reset, mode, "
                                                   "address 1, settings)")
    sub.add_parser("inspect", parents=[common], help="show each fixture's adjustable settings")
    return parser


COMMANDS = {"list": cmd_list, "learn": cmd_learn, "reset": cmd_reset, "inspect": cmd_inspect}


def timing_for(args) -> Timing:
    timing = Timing(**vars(TEST_TIMING)) if args.test_timing else Timing()
    if args.discovery_wait is not None:
        timing.discovery_wait = args.discovery_wait
    return timing


def run_command(args, ui: Console) -> int:
    try:
        return COMMANDS[args.command](args, timing_for(args), ui)
    except ToolError as e:
        ui.say(f"\nERROR: {e}")
        return 2


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass
    args = build_parser().parse_args(argv)
    if args.command == "learn":
        import standards
        folder = os.path.dirname(os.path.abspath(args.csv))
        if os.path.normcase(folder) == os.path.normcase(standards.HERE):  # not for tables kept somewhere else
            standards.prepare()
    try:
        return run_command(args, Console())
    except KeyboardInterrupt:
        print("\nStopped.")
        return 130


if __name__ == "__main__":
    sys.exit(main())
