#!/usr/bin/env python3
"""Offline PCAP -> IPv4/UDP -> ZEP v2 -> legacy 802.15.4 -> Zigbee NWK.

No radio/network access, decryption, or credential operations. Unsupported frames
are reported rather than interpreted at guessed offsets. Protected payloads retain
their authentication tag: its length is not inferred from a zero security level.

Format references (independent implementation): Wireshark epan/dissectors/
packet-zep.c, packet-ieee802154.h, packet-zbee-nwk.h, packet-zbee-security.h.
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import struct
import sys


class ParseError(ValueError):
    pass


class Cursor:
    def __init__(self, data):
        self.data = data
        self.pos = 0

    def take(self, size):
        if size < 0 or self.pos + size > len(self.data):
            raise ParseError(f"truncated field at offset {self.pos}, need {size} bytes")
        value = self.data[self.pos:self.pos + size]
        self.pos += size
        return value

    def number(self, size=1, endian="little"):
        return int.from_bytes(self.take(size), endian)

    def address(self, size):
        return f"0x{self.number(size):0{size * 2}x}"


def pcap_records(data):
    formats = {
        b"\xd4\xc3\xb2\xa1": ("<", 1000), b"\xa1\xb2\xc3\xd4": (">", 1000),
        b"\x4d\x3c\xb2\xa1": ("<", 1), b"\xa1\xb2\x3c\x4d": (">", 1),
    }
    c = Cursor(data)
    magic = c.take(4)
    if magic not in formats:
        raise ParseError("expected classic PCAP (PCAPNG is not supported)")
    endian, scale = formats[magic]
    major, minor, _, _, snaplen, network = struct.unpack(endian + "HHIIII", c.take(20))
    if (major, minor) != (2, 4):
        raise ParseError(f"unsupported PCAP version {major}.{minor}")
    linktype = network & 0xffff
    if linktype not in (1, 101, 113, 276):
        raise ParseError(f"unsupported capture linktype {linktype}")
    index = 0
    while c.pos < len(data):
        seconds, fraction, included, original = struct.unpack(endian + "IIII", c.take(16))
        if included > original or included > snaplen or fraction * scale >= 1_000_000_000:
            raise ParseError(f"invalid PCAP record header at record {index + 1}")
        index += 1
        yield index, seconds * 1_000_000_000 + fraction * scale, linktype, c.take(included), original


def udp_payload(packet, linktype, row):
    c = Cursor(packet)
    if linktype == 276:  # Linux cooked capture v2
        header = c.take(20)
        protocol = int.from_bytes(header[:2], "big")
        row["capture_interface"] = int.from_bytes(header[4:8], "big")
        row["capture_packet_type"] = header[10]
    elif linktype == 113:
        protocol = int.from_bytes(c.take(16)[14:16], "big")
    elif linktype == 1:
        protocol = int.from_bytes(c.take(14)[12:14], "big")
        while protocol in (0x8100, 0x88a8):
            protocol = int.from_bytes(c.take(4)[2:4], "big")
    else:
        protocol = 0x0800
    if protocol != 0x0800:
        row["status"] = "non_ipv4"
        return None
    ip = Cursor(c.take(len(packet) - c.pos))
    base = ip.take(20)
    ihl = (base[0] & 15) * 4
    total = int.from_bytes(base[2:4], "big")
    if base[0] >> 4 != 4 or ihl < 20 or total < ihl or total > len(ip.data):
        raise ParseError("invalid or truncated IPv4 packet")
    if int.from_bytes(base[6:8], "big") & 0x3fff:
        raise ParseError("fragmented IPv4 is unsupported; reassembly required")
    if base[9] != 17:
        row["status"] = "non_udp"
        return None
    ip.take(ihl - 20)
    src, dst, size, _ = struct.unpack("!HHHH", ip.take(8))
    if size < 8 or ihl + size > total:
        raise ParseError("invalid UDP length")
    if 17754 not in (src, dst):
        row["status"] = "other_udp_port"
        return None
    row.update(udp_src_port=src, udp_dst_port=dst)
    return ip.take(size - 8)


def parse_zep(payload, row):
    c = Cursor(payload)
    if c.take(3) != b"EX\x02":
        raise ParseError("expected ZEP v2 EX header")
    kind = c.number()
    row["zep_type"] = kind
    if kind == 2:
        row.update(zep_sequence=c.number(4, "big"), status="zep_ack")
        return
    if kind != 1:
        raise ParseError(f"unsupported ZEP type {kind}")
    row.update(channel=c.number(), zep_device=c.number(2, "big"))
    mode = c.number()
    row.update(zep_crc_mode=mode, zep_lqi=c.number(), zep_ntp_timestamp_hex=c.take(8).hex(),
               zep_sequence=c.number(4, "big"))
    c.take(10)
    size = c.number() & 0x7f
    raw = c.take(size)
    if c.pos != len(payload) or mode not in (0, 1):
        raise ParseError("unexpected ZEP length or CRC/LQI mode")
    row.update(raw_frame_length=size, raw_frame_hex=raw.hex())
    if len(raw) < 5:
        raise ParseError("MAC frame is too short")
    # ZEP mode 0 substitutes two CC24xx metadata bytes for the two-byte FCS.
    row["mac_trailer_hex"] = raw[-2:].hex()
    if mode == 0:
        row["radio_crc_valid"] = bool(raw[-1] & 0x80)
        if not row["radio_crc_valid"]:
            row["status"] = "radio_crc_failed"
            return
    else:
        row["radio_crc_valid"] = None  # FCS retained but not verified here.
    parse_mac(raw[:-2], row)


def parse_mac(data, row):
    c = Cursor(data)
    fc = c.number(2)
    version = (fc >> 12) & 3
    kind = fc & 7
    row.update(mac_frame_control=f"0x{fc:04x}", mac_frame_type=kind, mac_version=version)
    if version > 1 or fc & 0x0300:
        raise ParseError("unsupported MAC version, sequence suppression, or header IEs")
    row["mac_sequence"] = c.number()
    dst_mode, src_mode = (fc >> 10) & 3, (fc >> 14) & 3
    if 1 in (src_mode, dst_mode):
        raise ParseError("reserved MAC address mode")
    compressed = bool(fc & 0x40)
    if compressed and not (src_mode and dst_mode):
        raise ParseError("invalid legacy MAC PAN compression")
    if dst_mode:
        row["mac_dst_pan"] = c.address(2)
        row["mac_dst"] = c.address(2 if dst_mode == 2 else 8)
    if src_mode:
        row["mac_src_pan"] = row["mac_dst_pan"] if compressed else c.address(2)
        row["mac_src"] = c.address(2 if src_mode == 2 else 8)
    row["mac_header_length"] = c.pos
    if fc & 8:
        row["status"] = "mac_security_unsupported"
    elif kind == 1:
        parse_nwk(c.take(len(data) - c.pos), row)
    else:
        row["status"] = {0: "mac_beacon", 2: "mac_ack", 3: "mac_command"}.get(kind, "other_mac")
        if kind == 3:
            row["mac_command_id"] = c.number()


def parse_nwk(data, row):
    c = Cursor(data)
    fc = c.number(2)
    version, kind = (fc >> 2) & 15, fc & 3
    row.update(nwk_frame_control=f"0x{fc:04x}", nwk_version=version, nwk_frame_type=kind)
    if version != 2 or kind not in (0, 1):
        raise ParseError("unsupported NWK version/type")
    row.update(nwk_dst=c.address(2), nwk_src=c.address(2), nwk_radius=c.number(), nwk_sequence=c.number())
    if fc & 0x0800:
        row["nwk_dst_ieee"] = c.address(8)
    if fc & 0x1000:
        row["nwk_src_ieee"] = c.address(8)
    if fc & 0x0100:
        row["nwk_multicast_control"] = c.number()
    if fc & 0x0400:
        count = c.number()
        row["nwk_relay_index"] = c.number()
        row["nwk_relays"] = [c.address(2) for _ in range(count)]
    row.update(nwk_header_length=c.pos, nwk_security=bool(fc & 0x0200))
    if row["nwk_security"]:
        start = c.pos
        control = c.number()
        row.update(security_control=f"0x{control:02x}", security_level_on_wire=control & 7,
                   security_key_id=(control >> 3) & 3, security_frame_counter=c.number(4))
        if control & 0x20:
            row["security_src_ieee"] = c.address(8)
        if row["security_key_id"] == 1:
            row["security_key_sequence"] = c.number()
        row["security_header_length"] = c.pos - start
        # Do not decode encrypted bytes as APS/ZCL, or infer the MIC length.
        row.update(protected_payload_hex=data[c.pos:].hex(), protected_payload_length=len(data) - c.pos,
                   status="nwk_protected")
    else:
        row.update(nwk_payload_hex=data[c.pos:].hex(), nwk_payload_length=len(data) - c.pos,
                   status="nwk_unsecured")


def analyze(path, lock="0x4dc7", gateway="0x0000", channel=26, gap=1.0):
    data = Path(path).read_bytes()
    rows, groups = [], []
    seen_zep, seen_mac, seen_security = {}, {}, {}
    first = None
    for index, timestamp, linktype, packet, original in pcap_records(data):
        if first is None:
            first = timestamp
        seconds, nanos = divmod(timestamp, 1_000_000_000)
        utc = datetime.fromtimestamp(seconds, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
        row = {"record": index, "timestamp_ns": timestamp, "timestamp_utc": f"{utc}.{nanos:09d}Z",
               "relative_seconds": (timestamp - first) / 1_000_000_000, "status": "unparsed"}
        try:
            if len(packet) != original:
                raise ParseError("capture snaplen truncated this record")
            payload = udp_payload(packet, linktype, row)
            if payload is not None:
                parse_zep(payload, row)
                if payload in seen_zep:
                    row["same_zep_as_record"] = seen_zep[payload]
                else:
                    seen_zep[payload] = index
                if "raw_frame_hex" in row:
                    # Repeated MAC bytes can be a retry OR duplicate observation.
                    # Exclude radio trailer (RSSI/LQI may differ on each reception).
                    key = (row["channel"], row["raw_frame_hex"][:-4])
                    if key in seen_mac:
                        row["same_mac_bytes_as_record"] = seen_mac[key]
                    else:
                        seen_mac[key] = index
                if row.get("status") == "nwk_protected" and "security_src_ieee" in row:
                    key = (row["channel"], row.get("mac_src_pan"), row["security_src_ieee"],
                           row["security_control"], row["security_key_id"],
                           row.get("security_key_sequence"), row["security_frame_counter"])
                    previous = seen_security.get(key)
                    if previous and previous[1] != row["protected_payload_hex"]:
                        row["different_payload_same_security_counter_as_record"] = previous[0]
                    elif previous is None:
                        seen_security[key] = (index, row["protected_payload_hex"])
        except ParseError as exc:
            row.update(status="parse_error", error=str(exc))
        if row["status"] in ("nwk_protected", "nwk_unsecured") and row["channel"] == channel:
            pair = (row["nwk_src"], row["nwk_dst"])
            if pair in ((gateway, lock), (lock, gateway)):
                row["direction"] = "gateway_to_lock" if pair[0] == gateway else "lock_to_gateway"
                if not groups or timestamp - groups[-1][-1]["timestamp_ns"] > gap * 1_000_000_000:
                    groups.append([])
                groups[-1].append(row)
        rows.append(row)
    bursts = [{"id": i, "start_seconds": group[0]["relative_seconds"],
               "end_seconds": group[-1]["relative_seconds"], "records": [r["record"] for r in group]}
              for i, group in enumerate(groups, 1)]
    shapes = Counter(shape(r) for r in rows if "direction" in r and "same_zep_as_record" not in r)
    return {"file": str(Path(path).resolve()), "sha256": hashlib.sha256(data).hexdigest(),
            "record_count": len(rows), "duration_seconds": rows[-1]["relative_seconds"] if rows else 0,
            "status_counts": dict(Counter(r["status"] for r in rows)), "bursts": bursts,
            "security_counter_conflict_records": [r["record"] for r in rows
                if "different_payload_same_security_counter_as_record" in r],
            "shape_counts": dict(sorted(shapes.items())), "records": rows}


def shape(row):
    payload = row.get("protected_payload_length", row.get("nwk_payload_length"))
    return (f"{row['direction']} nwk_type={row['nwk_frame_type']} security={row['nwk_security']} "
            f"payload_with_mic_if_secured={payload}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("captures", nargs="+", type=Path)
    parser.add_argument("--output", type=Path, help="write full JSON report (exclusive create; no overwrite)")
    parser.add_argument("--lock", type=lambda v: int(v, 0), default=0x4dc7, help="NWK short address (default 0x4dc7)")
    parser.add_argument("--gateway", type=lambda v: int(v, 0), default=0, help="NWK short address (default 0x0000)")
    parser.add_argument("--channel", type=int, default=26)
    parser.add_argument("--burst-gap", type=float, default=1.0, help="silence in seconds separating temporal groups")
    args = parser.parse_args()
    if not (0 <= args.lock < 0xfff8 and 0 <= args.gateway < 0xfff8 and args.lock != args.gateway
            and 11 <= args.channel <= 26 and 0 < args.burst_gap < float("inf")):
        parser.error("invalid address, channel, or burst gap")
    try:
        captures = [analyze(p, f"0x{args.lock:04x}", f"0x{args.gateway:04x}", args.channel, args.burst_gap)
                    for p in args.captures]
        all_shapes = sorted({s for capture in captures for s in capture["shape_counts"]})
        report = {"schema_version": 1,
                  "limitations": ["No decryption or command identification. Protected payload includes MIC.",
                                  "Bursts are temporal groups, not proven request/response transactions.",
                                  "Identical MAC bytes do not prove retries; identical ZEP may be capture duplication.",
                                  "Different protected bytes with the same source/key/counter are flagged, not explained as retries.",
                                  "Shapes use visible metadata only; equality or uniqueness does not identify a command.",
                                  "Address filtering uses NWK short addresses and channel, not authenticated device identity.",
                                  "MAC FCS is not verified in CRC mode; CC24xx CRC-valid flag is checked in LQI mode."],
                  "filters": {"lock": f"0x{args.lock:04x}", "gateway": f"0x{args.gateway:04x}",
                              "channel": args.channel, "burst_gap_seconds": args.burst_gap},
                  "captures": captures,
                  "comparison": [{"shape": s, "counts_in_capture_order": [c["shape_counts"].get(s, 0) for c in captures]}
                                 for s in all_shapes]}
        if args.output:
            with args.output.open("x") as stream:
                json.dump(report, stream, indent=2)
                stream.write("\n")
        for capture in captures:
            print(f"{capture['file']}: {capture['record_count']} records, {capture['duration_seconds']:.3f}s")
            print("  statuses:", json.dumps(capture["status_counts"]))
            if capture["security_counter_conflict_records"]:
                print("  WARNING: differing protected bytes with same security counter:",
                      capture["security_counter_conflict_records"])
            for burst in capture["bursts"]:
                print(f"  burst {burst['id']}: +{burst['start_seconds']:.3f}..{burst['end_seconds']:.3f}s")
                for number in burst["records"]:
                    r = capture["records"][number - 1]
                    repeated = f" same MAC bytes as #{r['same_mac_bytes_as_record']}" if "same_mac_bytes_as_record" in r else ""
                    print(f"    #{number} +{r['relative_seconds']:.3f} {r['direction']} raw={r['raw_frame_length']} "
                          f"payload+MIC={r.get('protected_payload_length', '-')} NWKseq={r['nwk_sequence']}{repeated}")
        print("Visible shapes (NOT command identities):")
        for comparison in report["comparison"]:
            print(" ", comparison["counts_in_capture_order"], comparison["shape"])
    except (OSError, ParseError) as exc:
        parser.exit(1, f"error: {exc}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
