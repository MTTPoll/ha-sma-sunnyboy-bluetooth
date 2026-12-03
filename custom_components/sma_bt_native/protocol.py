from __future__ import annotations

import logging
import socket
import threading
from dataclasses import dataclass

from .const import (
    SENSOR_AC_POWER,
    SENSOR_ENERGY_TODAY,
    SENSOR_ENERGY_TOTAL,
    SENSOR_TEMPERATURE,
    SENSOR_OPERATION_TIME,
    SENSOR_FEED_IN_TIME,
    SENSOR_BLUETOOTH_SIGNAL,
    SENSOR_MPPT1_POWER,
    SENSOR_MPPT2_POWER,
    SENSOR_DC_TOTAL_POWER,
    SENSOR_GRID_FREQUENCY,
    SENSOR_MPPT1_VOLTAGE,
    SENSOR_MPPT2_VOLTAGE,
    SENSOR_MPPT1_CURRENT,
    SENSOR_MPPT2_CURRENT,
    SENSOR_GRID_VOLTAGE,
    SENSOR_GRID_CURRENT,
    SENSOR_AC_POWER_L1,
    SENSOR_MAX_AC_POWER,
    SENSOR_DEVICE_STATUS,
    SENSOR_GRID_RELAY,
)

_LOGGER = logging.getLogger(__name__)


class SMAError(Exception):
    pass


class SMAResponseError(SMAError):
    """The inverter answered, but with an error code."""

    def __init__(self, code: int):
        super().__init__(f"SMA error 0x{code:x}")
        self.code = code


DEVICE_STATUS_TAGS = {35: "Fault", 303: "Off", 307: "OK", 455: "Warning"}
GRID_RELAY_TAGS = {51: "Closed", 311: "Open"}

# Optional spot values: (command subtype, first LRI, last LRI,
# {(lri, class or None): (sensor, divisor or status tag table)})
EXTENDED_QUERIES = (
    (
        0x5380,
        0x00451F00,
        0x004521FF,
        {
            (0x00451F00, 1): (SENSOR_MPPT1_VOLTAGE, 100),
            (0x00451F00, 2): (SENSOR_MPPT2_VOLTAGE, 100),
            (0x00452100, 1): (SENSOR_MPPT1_CURRENT, 1000),
            (0x00452100, 2): (SENSOR_MPPT2_CURRENT, 1000),
        },
    ),
    (
        0x5100,
        0x00464800,
        0x004655FF,
        {
            (0x00464800, None): (SENSOR_GRID_VOLTAGE, 100),
            # Firmware dependent: current is reported under one of two LRIs.
            (0x00465000, None): (SENSOR_GRID_CURRENT, 1000),
            (0x00465300, None): (SENSOR_GRID_CURRENT, 1000),
        },
    ),
    (0x5100, 0x00464000, 0x004640FF, {(0x00464000, None): (SENSOR_AC_POWER_L1, 1)}),
    (0x5100, 0x00411E00, 0x004120FF, {(0x00411E00, None): (SENSOR_MAX_AC_POWER, 1)}),
    (
        0x5180,
        0x00214800,
        0x002148FF,
        {(0x00214800, None): (SENSOR_DEVICE_STATUS, DEVICE_STATUS_TAGS)},
    ),
    (
        0x5180,
        0x00416400,
        0x004164FF,
        {(0x00416400, None): (SENSOR_GRID_RELAY, GRID_RELAY_TAGS)},
    ),
)

ARCHIVE_DAY = 0x7000
ARCHIVE_MONTH = 0x7020


def split_records(extra: bytes, count: int) -> list[bytes]:
    """Split a response into its records, using the record count of the header."""
    if count <= 0 or len(extra) < count * 12 or len(extra) % count:
        raise SMAError(f"Unexpected record layout: len={len(extra)} count={count}")
    size = len(extra) // count
    return [bytes(extra[i : i + size]) for i in range(0, len(extra), size)]


def selected_status_tag(record: bytes) -> int | None:
    """Return the selected tag of a status record."""
    for off in range(8, len(record) - 3, 4):
        attribute = u32(record[off : off + 4])
        tag = attribute & 0x00FFFFFF
        if tag == 0xFFFFFE:
            break
        if attribute >> 24 == 1:
            return tag
    return None


def parse_archive(extra: bytes) -> list[tuple[int, int]]:
    """Parse 12 byte archive records into (timestamp, total Wh)."""
    records = []
    for i in range(0, len(extra) - 11, 12):
        timestamp = u32(extra[i : i + 4])
        total_wh = u64(extra[i + 4 : i + 12])
        if timestamp and total_wh not in (0xFFFFFFFFFFFFFFFF, 0x8000000000000000):
            records.append((timestamp, total_wh))
    return records


def b16(v):
    return bytes([v & 0xFF, (v >> 8) & 0xFF])


def b32(v):
    return bytes([v & 0xFF, (v >> 8) & 0xFF, (v >> 16) & 0xFF, (v >> 24) & 0xFF])


def u16(b):
    return b[0] | (b[1] << 8)


def u32(b):
    return b[0] | (b[1] << 8) | (b[2] << 16) | (b[3] << 24)


def u64(b):
    return u32(b[0:4]) | (u32(b[4:8]) << 32)


def mac_bytes(mac):
    return bytes(int(x, 16) for x in mac.split(":"))[::-1]


def encode_password(password: str) -> bytes:
    """Encode the user password for the SMA login (12 bytes, ASCII)."""
    pw = password.encode("ascii")[:12].ljust(12, b"\x00")
    return bytes((c + 0x88) & 0xFF for c in pw)


def crc16(data):
    crc = 0xFFFF
    for c in data:
        crc ^= c
        for _ in range(8):
            crc = (crc >> 1) ^ 0x8408 if crc & 1 else crc >> 1
    return (~crc) & 0xFFFF


def make_ppp(payload):
    frame = bytearray(b"\xff\x03") + b16(0x6560) + bytearray(payload)
    frame += b16(crc16(frame))

    raw = bytearray([0x7E])
    for x in frame:
        if x in (0x7E, 0x7D, 0x11, 0x13):
            raw += bytes([0x7D, x ^ 0x20])
        else:
            raw.append(x)
    raw.append(0x7E)
    return raw


def unescape_ppp(raw):
    if not raw or raw[0] != 0x7E:
        _LOGGER.debug(
            "PPP invalid frame len=%s data=%s",
            len(raw),
            raw[:64].hex() if raw else "",
        )
        raise SMAError("Invalid PPP frame")

    raw = bytearray(raw[1:-1])
    out = bytearray()
    i = 0

    while i < len(raw):
        if raw[i] == 0x7D:
            out.append(raw[i + 1] ^ 0x20)
            i += 2
        else:
            out.append(raw[i])
            i += 1

    return out


@dataclass
class SMAResponse:
    error: int
    pktcount: int
    tag: int
    typ: int
    response: bool
    subtype: int
    arg1: int
    arg2: int
    extra: bytearray


@dataclass
class SMADeviceInfo:
    model: str | None = None
    model_code: int | None = None
    device_class: str | None = None
    class_code: int | None = None
    sw_version: str | None = None


DEVICE_TYPES = {
    # SMA/SBFspot direct codes.
    9066: "SB 1200",
    9160: "SB 3600TL-20",
    9161: "SB 4000TL-20",
    9162: "SB 5000TL-20",
    9281: "STP 10000TL-20",
    9282: "STP 11000TL-20",
    9283: "STP 12000TL-20",

    # Observed NameplateModel tag values on SB 4000TL-20:
    # raw payload: 66 01 00 01 67 01 00 00 ...
    # little-endian u16 values include 0x0166 and 0x0167.
    358: "SB 4000TL-20",
    359: "SB 4000TL-20",
}

DEVICE_CLASSES = {
    8000: "All Devices",
    8001: "Solar Inverters",
    8002: "Wind Turbine Inverter",
    8007: "Battery Inverters",
    8033: "Consumer",
    8064: "Sensor System",
    8065: "Electricity Meter",
    8128: "Communication Products",
}


def _decode_sw_version(raw: int) -> str | None:
    if raw in (
        0,
        0xFFFFFFFF,
        0xFFFFFFFE,
        0xFFFFFEFE,
        0xFEFFFFFE,
    ):
        return None

    b = raw.to_bytes(4, "big")
    return f"{b[0]:02d}.{b[1]:02d}.{b[2]:02d}.{b[3]:02d}"


def _first_valid_numeric(values: list[int]) -> int | None:
    for value in values:
        if value not in (0, 0xFFFFFFFF, 0xFFFFFEFE, 0xFEFFFFFE):
            return value
    return None


def _u16_values(payload: bytes) -> list[int]:
    return [
        u16(payload[i : i + 2])
        for i in range(0, min(len(payload), 32), 2)
        if len(payload[i : i + 2]) == 2
    ]


def _first_valid_u16(values: list[int]) -> int | None:
    for value in values:
        if value not in (0, 0xFFFF, 0xFFFE, 0x00FF):
            return value
    return None


def is_valid_sma_value(value: int | None) -> bool:
    """Return False for SMA invalid/not-available marker values.

    Some SMA Bluetooth inverters still answer while going to sleep, but return
    marker values such as 0x80000000 instead of real measurements. These must
    not be published as Home Assistant sensor values.
    """
    return value not in (
        None,
        0x80000000,
        0xFFFFFFFF,
        0xFFFFFEFE,
        0xFEFFFFFE,
    )


class SMABluetoothClient:
    def __init__(self, bt_address, password, timeout=8):
        self.bt_address = bt_address
        self.password = password
        self.timeout = timeout
        self.sock = None
        self.tag = 0
        self._logged_in = False
        # Polling and archive reads share one RFCOMM session.
        self._lock = threading.RLock()

    def _next_tag(self):
        self.tag += 1
        return self.tag

    def _connect(self):
        if self.sock:
            return

        self.sock = socket.socket(
            socket.AF_BLUETOOTH,
            socket.SOCK_STREAM,
            socket.BTPROTO_RFCOMM,
        )
        self.sock.settimeout(self.timeout)
        self.sock.connect((self.bt_address, 1))

    def _close(self):
        if self.sock:
            try:
                self.sock.close()
            finally:
                self.sock = None
                self._logged_in = False

    def close(self):
        self._close()

    def _ensure_session(self):
        if self.sock and self._logged_in:
            return

        self._close()
        self._connect()
        self._hello()
        self._login()
        self._logged_in = True

    def _recv_exact(self, size: int) -> bytearray:
        """Read exactly size bytes from the RFCOMM stream.

        RFCOMM is a stream socket. A single sock.recv(size) may return fewer
        bytes than requested even though the rest of the SMA frame follows
        immediately afterwards. Reading the exact SMA outer-frame length avoids
        leaving trailing bytes in the socket after larger or unusual responses
        such as MPPT/DC power.
        """
        if not self.sock:
            raise SMAError("Socket not connected")

        data = bytearray()

        while len(data) < size:
            chunk = self.sock.recv(size - len(data))

            if not chunk:
                raise SMAError(
                    f"Socket closed while reading RFCOMM data "
                    f"({len(data)}/{size} bytes received)"
                )

            data.extend(chunk)

        return data

    def _recv(self, size=4096):
        """Read one complete SMA outer frame from the RFCOMM stream.

        The size argument is kept for compatibility with the older call sites,
        but the actual read length is taken from the SMA outer-frame header.
        """
        if not self.sock:
            raise SMAError("Socket not connected")

        header = self._recv_exact(4)

        if header[0] != 0x7E:
            _LOGGER.debug(
                "Invalid SMA outer frame header len=%s data=%s",
                len(header),
                header.hex(),
            )
            raise SMAError("Invalid SMA outer frame header")

        pktlen = header[1] | (header[2] << 8)

        if pktlen < 18:
            _LOGGER.debug(
                "Invalid SMA outer frame length=%s header=%s",
                pktlen,
                header.hex(),
            )
            raise SMAError(f"Invalid SMA outer frame length: {pktlen}")

        if pktlen > size:
            _LOGGER.debug(
                "SMA outer frame length=%s exceeds legacy recv size=%s",
                pktlen,
                size,
            )

        body = self._recv_exact(pktlen - 4)
        data = header + body

        _LOGGER.debug(
            "RFCOMM frame recv len=%s expected=%s first=%s",
            len(data),
            pktlen,
            data[:32].hex(),
        )

        return data

    def _send_outer(self, src, dst, typ, payload):
        if not self.sock:
            raise SMAError("Socket not connected")

        pktlen = len(payload) + 18
        pkt = bytearray([0x7E, pktlen, 0x00, pktlen ^ 0x7E])
        pkt += mac_bytes(src) + mac_bytes(dst) + b16(typ) + bytearray(payload)
        self.sock.send(bytes(pkt))

    def _decode_6560(self, pkt):
        ppp_raw = bytearray(pkt[18:])

        _LOGGER.debug(
            "PPP candidate len=%s data=%s",
            len(ppp_raw),
            ppp_raw.hex(),
        )

        ppp = unescape_ppp(ppp_raw)
        data = ppp[4:-2]

        tag_raw = u16(data[22:24])
        typ_raw = u16(data[24:26])

        return SMAResponse(
            u16(data[18:20]),
            u16(data[20:22]),
            tag_raw & 0x7FFF,
            typ_raw & ~1,
            bool(typ_raw & 1),
            u16(data[26:28]),
            u32(data[28:32]),
            u32(data[32:36]),
            data[36:],
        )

    def _send_6560(
        self,
        tag,
        typ,
        subtype,
        arg1,
        arg2,
        extra=b"",
        b1=0,
        b2=0,
        c1=0,
        c2=0,
    ):
        inner = bytearray()
        inner.append((len(extra) + 36) // 4)
        inner.append(0xA0)

        inner += (
            b"\xff\xff\xff\xff\xff\xff"
            + bytes([b1, b2])
            + b"\x00\x00\x00\x00\x00\x00"
            + bytes([c1, c2])
            + b"\x00\x00\x00\x00"
        )
        inner += (
            b16(tag | 0x8000)
            + b16(typ)
            + b16(subtype)
            + b32(arg1)
            + b32(arg2)
            + bytearray(extra)
        )

        self._send_outer(
            "00:00:00:00:00:00",
            "ff:ff:ff:ff:ff:ff",
            0x01,
            make_ppp(inner),
        )

    def _hello(self):
        hello = self._recv(512)
        self._send_outer("00:00:00:00:00:00", self.bt_address, 0x02, hello[18:])

        for _ in range(3):
            self._recv(1024)

    def _login(self):
        pw = encode_password(self.password)

        extra = b"\xaa\xaa\xbb\xbb" + b"\x00\x00\x00\x00" + pw
        tag = self._next_tag()

        self._send_6560(
            tag,
            0x040C,
            0xFFFD,
            7,
            900,
            extra,
            b1=0,
            b2=1,
            c1=0,
            c2=1,
        )

        resp = self._decode_6560(self._recv(2048))
        if resp.error:
            raise SMAError(f"Login failed with SMA error 0x{resp.error:x}")

    def _request_raw_extra(self, subtype, first, last):
        tag = self._next_tag()
        self._send_6560(tag, 0x0200, subtype, first, last)

        is_mppt_dc_power = (
            subtype == 0x5380
            and first == 0x00251E00
            and last == 0x00251EFF
        )

        pkt = self._recv(4096)

        if is_mppt_dc_power:
            pkt = self._complete_mppt_ppp_packet(pkt)

        resp = self._decode_6560(pkt)
        if resp.error:
            raise SMAError(
                f"Request {first:08x}-{last:08x} failed with SMA error 0x{resp.error:x}"
            )

        if is_mppt_dc_power:
            _LOGGER.debug(
                "MPPT combined response tag=%s pktcount=%s subtype=%04x "
                "arg1=%08x arg2=%08x extra_len=%s extra=%s",
                resp.tag,
                resp.pktcount,
                resp.subtype,
                resp.arg1,
                resp.arg2,
                len(resp.extra),
                resp.extra.hex(),
            )

        return resp.extra

    def _complete_mppt_ppp_packet(self, pkt: bytearray) -> bytearray:
        """Read and append the SB4000TL-20 MPPT PPP continuation fragment.

        The SB4000TL-20 can split the SpotDCPower/MPPT PPP frame over two
        SMA outer RFCOMM frames. The first outer frame contains the beginning
        of the PPP frame, but the PPP payload does not end with 0x7E. The
        following short outer frame contains the remaining PPP bytes and the
        final 0x7E. Decode must therefore happen after both RFCOMM frames have
        been joined at the PPP-payload level.
        """
        if len(pkt) <= 18:
            return pkt

        ppp_raw = bytearray(pkt[18:])

        if not ppp_raw:
            return pkt

        if ppp_raw[-1] == 0x7E:
            _LOGGER.debug(
                "MPPT PPP frame complete in first RFCOMM frame: ppp_len=%s",
                len(ppp_raw),
            )
            return pkt

        if not self.sock:
            return pkt

        old_timeout = self.sock.gettimeout()

        try:
            self.sock.settimeout(0.12)
            followup = self._recv(512)
        except socket.timeout:
            _LOGGER.debug(
                "MPPT PPP continuation missing: primary_ppp_len=%s primary_ppp=%s",
                len(ppp_raw),
                ppp_raw.hex(),
            )
            return pkt
        except Exception as err:
            _LOGGER.debug("MPPT PPP continuation read failed: %s", err)
            return pkt
        finally:
            try:
                self.sock.settimeout(old_timeout)
            except Exception:
                pass

        followup_ppp = bytearray(followup[18:]) if len(followup) > 18 else bytearray()

        _LOGGER.debug(
            "MPPT PPP continuation frame len=%s ppp_len=%s data=%s",
            len(followup),
            len(followup_ppp),
            followup.hex(),
        )

        combined_ppp = ppp_raw + followup_ppp

        _LOGGER.debug(
            "MPPT PPP combined len=%s primary_len=%s continuation_len=%s endswith_7e=%s",
            len(combined_ppp),
            len(ppp_raw),
            len(followup_ppp),
            combined_ppp[-1] == 0x7E if combined_ppp else False,
        )

        # _decode_6560 only uses pkt[18:], so the original outer-frame header
        # can be kept while replacing the payload with the combined PPP bytes.
        return bytearray(pkt[:18]) + combined_ppp

    def _recv_ppp_frame(self) -> bytearray:
        """Read one PPP frame, which may span several RFCOMM frames."""
        buffer = None

        for _ in range(32):
            frame = self._recv(4096)

            if buffer is None:
                # Skip frames that do not start an SMA data packet.
                if bytes(frame[18:23]) != b"\x7e\xff\x03\x60\x65":
                    continue
                buffer = bytearray(frame)
            else:
                buffer += frame[18:]

            if len(buffer) > 23 and buffer[-1] == 0x7E:
                return buffer

        raise SMAError("Incomplete PPP frame")

    def _query(self, subtype, first, last) -> list[SMAResponse]:
        """Send a request and collect all packets of the response."""
        tag = self._next_tag() & 0x7FFF
        self._send_6560(tag, 0x0200, subtype, first, last)

        packets: list[SMAResponse] = []
        stale = 0

        while True:
            pkt = self._recv_ppp_frame()
            ppp = unescape_ppp(pkt[18:])

            if crc16(ppp[:-2]) != u16(ppp[-2:]):
                raise SMAError("PPP checksum mismatch")

            resp = self._decode_6560(pkt)

            if not packets and resp.tag != tag:
                stale += 1
                if stale > 10:
                    raise SMAError("No response with matching packet id")
                continue

            if resp.error:
                raise SMAResponseError(resp.error)

            packets.append(resp)

            if resp.pktcount == 0:
                return packets

    def _read_extended_values(self, wanted: set, values: dict) -> None:
        """Read optional values; a failing group does not affect the others."""
        for subtype, first, last, mapping in EXTENDED_QUERIES:
            if not any(sensor in wanted for sensor, _ in mapping.values()):
                continue

            try:
                self._ensure_session()
                self._drain_stale_rfcomm()

                for resp in self._query(subtype, first, last):
                    count = resp.arg2 - resp.arg1 + 1

                    for record in split_records(resp.extra, count):
                        code = u32(record[0:4])
                        lri = code & 0x00FFFF00
                        target = mapping.get((lri, code & 0xFF)) or mapping.get(
                            (lri, None)
                        )

                        if not target or target[0] not in wanted:
                            continue

                        sensor, scale = target

                        if isinstance(scale, dict):
                            value = scale.get(selected_status_tag(record))
                        else:
                            off = 16 if len(record) >= 20 else 8
                            raw = u32(record[off : off + 4])
                            if not is_valid_sma_value(raw):
                                continue
                            value = raw if scale == 1 else round(raw / scale, 3)

                        if value is not None:
                            values[sensor] = value

            except SMAResponseError as err:
                _LOGGER.debug("SMA value %08x not available: %s", first, err)
            except Exception as err:
                _LOGGER.debug("SMA optional read %08x failed: %s", first, err)
                self._close()

    def read_archive(self, command: int, start: int, end: int) -> list[tuple[int, int]]:
        """Read stored total yield values between two unix timestamps."""
        with self._lock:
            try:
                self._ensure_session()
                self._drain_stale_rfcomm()
                records = []
                for resp in self._query(command, start, end):
                    records.extend(parse_archive(resp.extra))
                # Keep the session open: an immediate reconnect fails with
                # "Resource busy".
                return sorted(records)
            except SMAResponseError:
                raise
            except Exception:
                self._close()
                raise

    def _request(self, subtype, first, last):
        extra = self._request_raw_extra(subtype, first, last)
        return parse_records(extra)

    def _request_nameplate_record(self, lri: int) -> tuple[int, int, list[int], list[int], bytes] | None:
        """Read one SMA nameplate LRI as a single 40-byte record.

        SBFspot reads NameplateLocation, NameplateMainModel and NameplateModel
        as individual 40-byte records. Requesting the full 0x00821E00-0x008220FF
        range can return variable/truncated records on some Bluetooth inverters.
        """

        extra = self._request_raw_extra(0x5800, lri, lri | 0xFF)
        _LOGGER.debug("SMA nameplate LRI %08x raw extra: %s", lri, extra.hex())

        if len(extra) < 8:
            return None

        rec_lri = u32(extra[0:4])
        timestamp = u32(extra[4:8])
        payload = bytes(extra[8:])

        values32 = [
            u32(payload[i : i + 4])
            for i in range(0, min(len(payload), 32), 4)
            if len(payload[i : i + 4]) == 4
        ]
        values16 = _u16_values(payload)

        _LOGGER.debug(
            "SMA nameplate LRI %08x decoded rec_lri=%08x ts=%s u32=%s u16=%s ascii=%r",
            lri,
            rec_lri,
            timestamp,
            values32,
            values16,
            payload.rstrip(b"\x00"),
        )

        return rec_lri, timestamp, values32, values16, payload

    def read_device_info(self) -> SMADeviceInfo:
        """Read inverter type label and software version via SMA protocol."""

        self._ensure_session()
        info = SMADeviceInfo()

        try:
            # 0x00821E00: NameplateLocation / device name.
            self._ensure_session()
            self._request_nameplate_record(0x00821E00)
        except Exception as err:
            _LOGGER.debug("Could not read SMA NameplateLocation: %s", err)
            self._close()

        try:
            # 0x00821F00: NameplateMainModel / device class.
            self._ensure_session()
            record = self._request_nameplate_record(0x00821F00)
            if record:
                _rec_lri, _ts, values32, values16, _payload = record
                value = _first_valid_u16(values16) or _first_valid_numeric(values32)
                if value is not None:
                    info.class_code = value
                    info.device_class = DEVICE_CLASSES.get(value)
                    _LOGGER.debug(
                        "SMA device class code=%s label=%s",
                        value,
                        info.device_class,
                    )
        except Exception as err:
            _LOGGER.debug("Could not read SMA NameplateMainModel: %s", err)
            self._close()

        try:
            # 0x00822000: NameplateModel / device type.
            self._ensure_session()
            record = self._request_nameplate_record(0x00822000)
            if record:
                _rec_lri, _ts, values32, values16, _payload = record

                # NameplateModel on this Bluetooth generation is encoded as
                # 16-bit tag values, not as the first 32-bit integer.
                candidate_values = values16 + values32
                for value in candidate_values:
                    if value in DEVICE_TYPES:
                        info.model_code = value
                        info.model = DEVICE_TYPES[value]
                        break

                if info.model is None:
                    value = _first_valid_u16(values16) or _first_valid_numeric(values32)
                    if value is not None:
                        info.model_code = value

                _LOGGER.debug(
                    "SMA device type code=%s label=%s candidates_u16=%s candidates_u32=%s",
                    info.model_code,
                    info.model,
                    values16,
                    values32,
                )
        except Exception as err:
            _LOGGER.debug("Could not read SMA NameplateModel: %s", err)
            self._close()

        try:
            self._ensure_session()
            records = self._request(0x5800, 0x00823400, 0x008234FF)
            _LOGGER.debug("SMA Software raw records: %s", records)

            for _code, _lri, _cls, _ts, vals in records:
                for value in vals:
                    version = _decode_sw_version(value)
                    if version:
                        info.sw_version = version
                        break

                if info.sw_version:
                    break

        except Exception as err:
            _LOGGER.debug("Could not read SMA software version: %s", err)
            self._close()

        return info

    def read_bt_signal(self):
        """Read SMA Bluetooth signal strength in percent.

        SBFspot requests this with a Bluetooth management frame:
        type 0x03, payload 0x05 0x00.
        The response signal byte is at packet offset 22 and is scaled to percent.
        """

        self._ensure_session()

        self._send_outer(
            "00:00:00:00:00:00",
            self.bt_address,
            0x03,
            bytes([0x05, 0x00]),
        )

        pkt = self._recv(512)

        if len(pkt) < 23:
            raise SMAError("Bluetooth signal response too short")

        return round(pkt[22] * 100.0 / 255.0, 1)

    def _drain_stale_rfcomm(self) -> None:
        """Discard stale RFCOMM bytes left in the socket from a previous poll."""
        if not self.sock:
            return

        old_timeout = self.sock.gettimeout()

        try:
            self.sock.settimeout(0.02)

            while True:
                data = self.sock.recv(4096)

                if not data:
                    break

                _LOGGER.debug(
                    "Drained stale RFCOMM bytes before request: len=%s data=%s",
                    len(data),
                    data.hex(),
                )

        except socket.timeout:
            pass

        except Exception as err:
            _LOGGER.debug("Could not drain stale RFCOMM bytes: %s", err)

        finally:
            try:
                self.sock.settimeout(old_timeout)
            except Exception:
                pass

    def read_values(self, sensors=None):
        with self._lock:
            return self._read_values(sensors)

    def _read_values(self, sensors=None):
        wanted = set(
            sensors
            or (
                SENSOR_AC_POWER,
                SENSOR_ENERGY_TODAY,
                SENSOR_ENERGY_TOTAL,
                SENSOR_TEMPERATURE,
                SENSOR_OPERATION_TIME,
                SENSOR_FEED_IN_TIME,
                SENSOR_BLUETOOTH_SIGNAL,
                SENSOR_MPPT1_POWER,
                SENSOR_MPPT2_POWER,
                SENSOR_DC_TOTAL_POWER,
                SENSOR_GRID_FREQUENCY,
                SENSOR_MPPT1_VOLTAGE,
                SENSOR_MPPT2_VOLTAGE,
                SENSOR_MPPT1_CURRENT,
                SENSOR_MPPT2_CURRENT,
                SENSOR_GRID_VOLTAGE,
                SENSOR_GRID_CURRENT,
                SENSOR_AC_POWER_L1,
                SENSOR_MAX_AC_POWER,
                SENSOR_DEVICE_STATUS,
                SENSOR_GRID_RELAY,
            )
        )

        try:
            had_session = self.sock is not None and self._logged_in

            self._ensure_session()

            if had_session:
                self._drain_stale_rfcomm()

            values = {sensor: None for sensor in wanted}

            if SENSOR_BLUETOOTH_SIGNAL in wanted:
                values[SENSOR_BLUETOOTH_SIGNAL] = self.read_bt_signal()

            if SENSOR_ENERGY_TOTAL in wanted:
                for code, lri, cls, ts, vals in self._request(
                    0x5400,
                    0x00260100,
                    0x002601FF,
                ):
                    if lri == 0x00260100 and vals:
                        raw = vals[0]
                        if is_valid_sma_value(raw):
                            values[SENSOR_ENERGY_TOTAL] = round(raw / 1000, 3)

            if SENSOR_ENERGY_TODAY in wanted:
                for code, lri, cls, ts, vals in self._request(
                    0x5400,
                    0x00262200,
                    0x002622FF,
                ):
                    if lri == 0x00262200 and vals:
                        raw = vals[0]
                        if is_valid_sma_value(raw):
                            values[SENSOR_ENERGY_TODAY] = round(raw / 1000, 3)

            if (
                SENSOR_OPERATION_TIME in wanted
                or SENSOR_FEED_IN_TIME in wanted
            ):
                for code, lri, cls, ts, vals in self._request(
                    0x5400,
                    0x00462E00,
                    0x00462FFF,
                ):
                    if not vals:
                        continue

                    raw = vals[0]

                    if not is_valid_sma_value(raw):
                        continue

                    if lri == 0x00462E00 and SENSOR_OPERATION_TIME in wanted:
                        values[SENSOR_OPERATION_TIME] = round(raw / 3600, 2)

                    elif lri == 0x00462F00 and SENSOR_FEED_IN_TIME in wanted:
                        values[SENSOR_FEED_IN_TIME] = round(raw / 3600, 2)


            if SENSOR_GRID_FREQUENCY in wanted:
                for code, lri, cls, ts, vals in self._request(
                    0x5100,
                    0x00465700,
                    0x004657FF,
                ):
                    if lri == 0x00465700 and vals:
                        raw = vals[0]
                        if is_valid_sma_value(raw):
                            values[SENSOR_GRID_FREQUENCY] = round(raw / 100, 2)

            if SENSOR_AC_POWER in wanted:
                for code, lri, cls, ts, vals in self._request(
                    0x5100,
                    0x00263F00,
                    0x00263FFF,
                ):
                    if lri == 0x00263F00 and vals:
                        raw = vals[2] if len(vals) >= 3 else vals[0]
                        if is_valid_sma_value(raw):
                            values[SENSOR_AC_POWER] = int(raw)

            if SENSOR_TEMPERATURE in wanted:
                try:
                    for code, lri, cls, ts, vals in self._request(
                        0x5200,
                        0x00237700,
                        0x002377FF,
                    ):
                        if lri == 0x00237700 and vals:
                            raw = vals[2] if len(vals) >= 3 else vals[0]
                            if is_valid_sma_value(raw):
                                values[SENSOR_TEMPERATURE] = round(raw / 100, 2)
                except SMAError:
                    pass


            if (
                SENSOR_MPPT1_POWER in wanted
                or SENSOR_MPPT2_POWER in wanted
                or SENSOR_DC_TOTAL_POWER in wanted
            ):
                # SBFspot uses command 0x53800200 for SpotDCPower. The helper
                # _request() receives only the subtype part, so this is 0x5380.
                # On older SMA Bluetooth inverters, both MPPT values can be
                # returned in one non-standard 45-byte payload. parse_records()
                # handles that special format below.
                try:
                    dc_total = 0
                    have_dc_value = False

                    for code, lri, cls, ts, vals in self._request(
                        0x5380,
                        0x00251E00,
                        0x00251EFF,
                    ):
                        if lri != 0x00251E00 or not vals:
                            continue

                        raw = vals[2] if len(vals) >= 3 else vals[0]

                        _LOGGER.debug(
                            "SMA MPPT DC power record code=%08x lri=%08x cls=%s vals=%s raw=%s",
                            code,
                            lri,
                            cls,
                            vals,
                            raw,
                        )

                        if not is_valid_sma_value(raw):
                            continue

                        raw = int(raw)

                        if cls == 1:
                            if SENSOR_MPPT1_POWER in wanted:
                                values[SENSOR_MPPT1_POWER] = raw
                            dc_total += raw
                            have_dc_value = True

                        elif cls == 2:
                            if SENSOR_MPPT2_POWER in wanted:
                                values[SENSOR_MPPT2_POWER] = raw
                            dc_total += raw
                            have_dc_value = True

                    if have_dc_value and SENSOR_DC_TOTAL_POWER in wanted:
                        values[SENSOR_DC_TOTAL_POWER] = dc_total

                except Exception as err:
                    _LOGGER.info(
                        "SMA optional MPPT DC power read failed; keeping existing values unavailable: %s",
                        err,
                    )
                    self._close()

            self._read_extended_values(wanted, values)

            # Keep the RFCOMM/PPP session open for testing.
            # Stale bytes are drained at the beginning of the next poll.
            return values

        except Exception:
            self._close()
            raise

    def read_minimal_values(self):
        return self.read_values()


def parse_records(extra):
    extra = bytearray(extra)
    if not extra:
        return []


    if b"\x01\x1e\x25\x40" in extra or b"\x02\x1e\x25\x40" in extra:
        records = []
        pos = 0

        while pos + 12 <= len(extra):
            code = u32(extra[pos : pos + 4])

            if (code & 0x00FFFF00) != 0x00251E00:
                pos += 1
                continue

            cls = code & 0xFF
            if cls not in (1, 2, 3, 4):
                pos += 1
                continue

            ts = u32(extra[pos + 4 : pos + 8])
            value = u32(extra[pos + 8 : pos + 12])

            records.append((code, 0x00251E00, cls, ts, [value]))

            # In the observed SB4000TL-20 payload, each MPPT block starts 28
            # bytes after the previous block. If the next block is shorter,
            # the loop still reads its first value safely.
            pos += 28

        if records:
            _LOGGER.debug("MPPT SPECIAL PARSER records=%s", records)
            return records

    for size in (16, 28, 40):
        if len(extra) >= size and len(extra) % size == 0:
            records = []

            for i in range(0, len(extra), size):
                rec = extra[i : i + size]
                code = u32(rec[0:4])
                lri = code & 0x00FFFF00
                cls = code & 0xFF
                ts = u32(rec[4:8])

                vals = (
                    [u64(rec[8:16])]
                    if size == 16
                    else [u32(rec[off : off + 4]) for off in range(8, size, 4)]
                )

                records.append((code, lri, cls, ts, vals))

            return records

    records = []
    for i in range(0, len(extra) - 11, 12):
        code = u32(extra[i : i + 4])
        records.append(
            (
                code,
                code & 0x00FFFF00,
                code & 0xFF,
                u32(extra[i + 4 : i + 8]),
                [u32(extra[i + 8 : i + 12])],
            )
        )

    return records
