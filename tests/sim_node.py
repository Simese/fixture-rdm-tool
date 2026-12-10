"""Simulated Art-Net node with RDM fixtures, for testing rdm_reset.py without hardware.

Binds to 127.0.0.1 on a random port and answers ArtPoll, ArtTodControl,
ArtTodRequest and ArtRdm the way a multi-port node (like the EN6 IP) does:
one ArtPollReply per output port, each with its own BindIndex.
"""

import socket
import struct
import threading
from dataclasses import dataclass, field

ARTNET_ID = b"Art-Net\x00"
OP_POLL = 0x2000
OP_POLL_REPLY = 0x2100
OP_TOD_REQUEST = 0x8000
OP_TOD_DATA = 0x8100
OP_TOD_CONTROL = 0x8200
OP_RDM = 0x8300

GET, GET_RESP, SET, SET_RESP = 0x20, 0x21, 0x30, 0x31
ACK, ACK_TIMER, NACK = 0x00, 0x01, 0x02
NR_UNKNOWN_PID, NR_DATA_OUT_OF_RANGE, NR_WRITE_PROTECT = 0x0000, 0x0006, 0x0004


@dataclass
class SimFixture:
    uid: bytes
    model_id: int
    manufacturer: str
    model: str
    personalities: list  # [(footprint, description), ...], personality 1 first
    current: int = 1
    address: int = 1
    ack_timer_on_set: bool = False
    address_resets_on_personality: bool = False
    supports_descriptions: bool = True
    reject_sets: bool = False
    drop_requests: int = 0  # ignore this many requests first (tests retries)
    sets_received: list = field(default_factory=list)
    # Settings: pid -> current value. Manufacturer PIDs (>= 0x8000) need an entry in mfr_params.
    settings: dict = field(default_factory=dict)
    mfr_params: dict = field(default_factory=dict)  # pid -> (description, size, command_class)
    curves: list = field(default_factory=list)      # names for standard CURVE (0x0343)
    extra_get_bytes: bytes = b""                    # some fixtures append junk to GET replies
    factory: dict | None = None                     # {"current", "address", "settings"}; None = no FACTORY_DEFAULTS
    reject_setting_pids: set = field(default_factory=set)
    factory_flag_broken: bool = False               # GET FACTORY_DEFAULTS always 0 (ACME V17 does this)

    @property
    def esta(self):
        return struct.unpack(">H", self.uid[:2])[0]

    def at_factory(self):
        f = self.factory
        return bool(f) and (self.current, self.address, self.settings) == (f["current"], f["address"], f["settings"])

    def supported(self):
        pids = [0x0080, 0x0081, 0x00E0, 0x00E1, 0x00F0, 0x00E0]  # duplicate on purpose: real fixtures do it
        if self.factory is not None:
            pids.append(0x0090)
        pids += list(self.settings)
        if 0x0343 in self.settings:
            pids.append(0x0344)
        return pids

    def size(self, pid):
        return self.mfr_params[pid][1] if pid in self.mfr_params else 1

    def device_info(self):
        footprint = self.personalities[self.current - 1][0]
        return struct.pack(">HHHIHBBHHB", 0x0100, self.model_id, 0x0101, 0x01020304,
                           footprint, self.current, len(self.personalities),
                           self.address, 0, 0)


def make_uid(esta, device):
    return struct.pack(">HI", esta, device)


def rdm_checksum(data):
    return struct.pack(">H", sum(data) & 0xFFFF)


class SimNode:
    def __init__(self, ports, short_name="SIM EN6", include_start_code=False):
        """ports: list of (port_address, [SimFixture, ...])."""
        self.ports = ports
        self.short_name = short_name
        self.include_start_code = include_start_code
        self.flushes = 0
        self.ignore_tod_requests = False  # simulate lost ArtTodData replies
        self.send_tod_on_flush = False    # send each port's list when "discovery" finishes, like the EN6
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.settimeout(0.05)
        self.addr = self.sock.getsockname()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *exc):
        self._stop.set()
        self._thread.join(2)
        self.sock.close()

    @property
    def target(self):
        return f"{self.addr[0]}:{self.addr[1]}"

    def _run(self):
        while not self._stop.is_set():
            try:
                data, addr = self.sock.recvfrom(2048)
            except (socket.timeout, ConnectionResetError):
                continue
            except OSError:
                return
            if len(data) < 12 or data[:8] != ARTNET_ID:
                continue
            op = struct.unpack_from("<H", data, 8)[0]
            if op == OP_POLL:
                self._poll_reply(addr)
            elif op == OP_TOD_CONTROL:
                self.flushes += 1
                if self.send_tod_on_flush:
                    self._send_tod(data[21], data[23], addr)
            elif op == OP_TOD_REQUEST and not self.ignore_tod_requests:
                self._tod_request(data, addr)
            elif op == OP_RDM:
                self._rdm(data, addr)

    def _header(self, op):
        return ARTNET_ID + struct.pack("<H", op)

    def _poll_reply(self, addr):
        for i, (pa, _fixtures) in enumerate(self.ports):
            pkt = bytearray(239)
            pkt[0:10] = self._header(OP_POLL_REPLY)
            pkt[10:14] = socket.inet_aton(self.addr[0])
            pkt[14:16] = struct.pack("<H", 6454)
            pkt[18] = (pa >> 8) & 0x7F
            pkt[19] = (pa >> 4) & 0x0F
            pkt[24:26] = struct.pack("<H", 0x454C)
            name = self.short_name.encode()
            pkt[26:26 + len(name)] = name
            pkt[44:44 + len(name)] = name
            pkt[173] = 1          # NumPortsLo
            pkt[174] = 0x80       # port 0 outputs DMX
            pkt[190] = pa & 0x0F  # SwOut[0]
            pkt[211] = i + 1      # BindIndex
            self.sock.sendto(bytes(pkt), addr)

    def _tod_request(self, data, addr):
        net = data[21]
        count = data[23]
        for sub_uni in data[24:24 + count]:
            self._send_tod(net, sub_uni, addr)

    def _send_tod(self, net, sub_uni, addr):
        pa = (net << 8) | sub_uni
        for port_pa, fixtures in self.ports:
            if port_pa != pa:
                continue
            uids = b"".join(f.uid for f in fixtures)
            pkt = (self._header(OP_TOD_DATA) + bytes([0, 14, 1, 1]) + bytes(6)
                   + bytes([1, net, 0x00, sub_uni])
                   + struct.pack(">H", len(fixtures)) + bytes([0, len(fixtures)]) + uids)
            self.sock.sendto(pkt, addr)

    def _find(self, pa, uid):
        for port_pa, fixtures in self.ports:
            if port_pa == pa:
                for f in fixtures:
                    if f.uid == uid:
                        return f
        return None

    def _rdm(self, data, addr):
        pa = (data[21] << 8) | data[23]
        msg = bytes([0xCC]) + data[24:]
        length = msg[2]
        if msg[length:length + 2] != rdm_checksum(msg[:length]):
            return
        dest, src, tn = msg[3:9], msg[9:15], msg[15]
        cc = msg[20]
        pid = struct.unpack(">H", msg[21:23])[0]
        pd = msg[24:24 + msg[23]]
        fx = self._find(pa, dest)
        if fx is None:
            return
        if fx.drop_requests > 0:
            fx.drop_requests -= 1
            return
        rtype, rpd = self._handle(fx, cc, pid, pd)
        body = (bytes([0xCC, 0x01, 24 + len(rpd)]) + src + dest
                + bytes([tn, rtype, 0]) + struct.pack(">HBHB", 0, cc + 1, pid, len(rpd)) + rpd)
        body += rdm_checksum(body)
        if not self.include_start_code:
            body = body[1:]
        pkt = (self._header(OP_RDM) + bytes([0, 14, 1, 0]) + bytes(7)
               + bytes([pa >> 8, 0, pa & 0xFF]) + body)
        self.sock.sendto(pkt, addr)

    def _handle(self, fx, cc, pid, pd):
        nack = lambda reason: (NACK, struct.pack(">H", reason))  # noqa: E731
        if cc == GET:
            if pid == 0x0060:
                return ACK, fx.device_info()
            if pid == 0x0080:
                return ACK, fx.model.encode()
            if pid == 0x0081:
                return ACK, fx.manufacturer.encode()
            if pid == 0x00E0:
                return ACK, bytes([fx.current, len(fx.personalities)])
            if pid == 0x00E1:
                if not fx.supports_descriptions:
                    return nack(NR_UNKNOWN_PID)
                n = pd[0] if pd else 0
                if not 1 <= n <= len(fx.personalities):
                    return nack(NR_DATA_OUT_OF_RANGE)
                footprint, desc = fx.personalities[n - 1]
                return ACK, struct.pack(">BH", n, footprint) + desc.encode()
            if pid == 0x00F0:
                return ACK, struct.pack(">H", fx.address)
            if pid == 0x0050:
                return ACK, b"".join(struct.pack(">H", p) for p in fx.supported())
            if pid == 0x0051:
                target = struct.unpack(">H", pd[:2])[0] if len(pd) == 2 else -1
                if target not in fx.mfr_params:
                    return nack(NR_DATA_OUT_OF_RANGE)
                text, size, pcc = fx.mfr_params[target]
                return ACK, (struct.pack(">HBBBBBBIII", target, size, 3, pcc, 0, 0, 0, 0, 1, 0)
                             + text.encode())
            if pid == 0x0090 and fx.factory is not None:
                return ACK, bytes([1 if fx.at_factory() and not fx.factory_flag_broken else 0])
            if pid == 0x0343 and pid in fx.settings:
                return ACK, bytes([fx.settings[pid], len(fx.curves)])
            if pid == 0x0344 and 0x0343 in fx.settings:
                n = pd[0] if pd else 0
                if not 1 <= n <= len(fx.curves):
                    return nack(NR_DATA_OUT_OF_RANGE)
                return ACK, bytes([n]) + fx.curves[n - 1].encode()
            if pid in fx.settings:
                return ACK, fx.settings[pid].to_bytes(fx.size(pid), "big") + fx.extra_get_bytes
            return nack(NR_UNKNOWN_PID)
        if cc == SET:
            fx.sets_received.append((pid, bytes(pd)))
            if fx.reject_sets or pid in fx.reject_setting_pids:
                return nack(NR_WRITE_PROTECT)
            if pid == 0x0090 and fx.factory is not None:
                fx.current = fx.factory["current"]
                fx.address = fx.factory["address"]
                fx.settings = dict(fx.factory["settings"])
                return ACK, b""
            if pid in fx.settings:
                if len(pd) != fx.size(pid):
                    return nack(0x0001)  # FORMAT_ERROR
                fx.settings[pid] = int.from_bytes(pd, "big")
                return ACK, b""
            if pid == 0x00E0:
                if len(pd) != 1 or not 1 <= pd[0] <= len(fx.personalities):
                    return nack(NR_DATA_OUT_OF_RANGE)
                fx.current = pd[0]
                if fx.address_resets_on_personality:
                    fx.address = 101
            elif pid == 0x00F0:
                value = struct.unpack(">H", pd)[0]
                if not 1 <= value <= 512:
                    return nack(NR_DATA_OUT_OF_RANGE)
                fx.address = value
            else:
                return nack(NR_UNKNOWN_PID)
            if fx.ack_timer_on_set:
                return ACK_TIMER, struct.pack(">H", 1)
            return ACK, b""
        return nack(NR_UNKNOWN_PID)
