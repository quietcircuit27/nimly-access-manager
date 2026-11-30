"""Independent packet fixtures exercise offsets, malformed data, and comparison limits."""
import importlib.util
from pathlib import Path
import struct
import tempfile
import unittest


spec = importlib.util.spec_from_file_location(
    "analyze_zshark", Path(__file__).resolve().parents[1] / "scripts" / "analyze_zshark.py")
sniffer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sniffer)


def mac_frame(extended=False, body=b"\xaa" * 17, sequence=7, route=False):
    # MAC short addressing, PAN compression; NWK security, Zigbee v2.
    mac = bytes.fromhex("6188074760c74d0000")
    fc = 0x0248 | (0x1800 if extended else 0) | (0x400 if route else 0)
    nwk = struct.pack("<HHHBB", fc, 0x4dc7, 0, 30, sequence)
    if extended:
        nwk += bytes.fromhex("08070605040302011817161514131211")
    if route:
        nwk += bytes.fromhex("020134127856")  # 2 relays, index 1, 0x1234/0x5678
    security = bytes.fromhex("287b000000181716151413121100")  # counter 123, source, key seq 0
    return mac + nwk + security + body + b"\x40\x80"


def zep(raw, sequence=1, mode=0):
    return (b"EX\x02\x01\x1a\x00\x00" + bytes([mode, 0]) + b"\x00" * 8
            + struct.pack("!I", sequence) + b"\x00" * 10 + bytes([len(raw)]) + raw)


def sll2(payload, fragment=0):
    udp = struct.pack("!HHHH", 40000, 17754, len(payload) + 8, 0) + payload
    ip = struct.pack("!BBHHHBBH4s4s", 0x45, 0, 20 + len(udp), 0, fragment,
                     64, 17, 0, b"\x7f\x00\x00\x01", b"\x7f\x00\x00\x01") + udp
    return struct.pack("!HHIHBB8s", 0x0800, 0, 1, 772, 0, 0, b"\x00" * 8) + ip


def capture(packets, endian="<", nanoseconds=False, times=None):
    magic = 0xa1b23c4d if nanoseconds else 0xa1b2c3d4
    result = struct.pack(endian + "IHHIIII", magic, 2, 4, 0, 0, 262144, 276)
    for i, packet in enumerate(packets):
        sec, frac = times[i] if times else (1000 + i, 123456 if not nanoseconds else 123456789)
        result += struct.pack(endian + "IIII", sec, frac, len(packet), len(packet)) + packet
    return result


def analyze_bytes(data, **kwargs):
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "test.pcap"
        path.write_bytes(data)
        return sniffer.analyze(path, **kwargs)


class CaptureTests(unittest.TestCase):
    def test_endianness_and_timestamp_resolution(self):
        for endian in ("<", ">"):
            for nanos in (False, True):
                with self.subTest(endian=endian, nanos=nanos):
                    report = analyze_bytes(capture([sll2(zep(mac_frame()))], endian, nanos))
                    row = report["records"][0]
                    self.assertEqual(row["timestamp_ns"], 1_000_000_000_000 + (123456789 if nanos else 123456000))
                    self.assertEqual(row["nwk_dst"], "0x4dc7")
                    self.assertEqual(row["nwk_src"], "0x0000")
                    self.assertEqual(row["mac_sequence"], 7)
                    self.assertEqual(row["security_frame_counter"], 123)

    def test_longer_frame_has_shorter_protected_payload(self):
        packets = [sll2(zep(mac_frame())), sll2(zep(mac_frame(True, b"\xbb" * 12)))]
        short, long = analyze_bytes(capture(packets))["records"]
        self.assertEqual((short["raw_frame_length"], long["raw_frame_length"]), (50, 61))
        self.assertEqual((short["protected_payload_length"], long["protected_payload_length"]), (17, 12))
        self.assertEqual((short["nwk_header_length"], long["nwk_header_length"]), (8, 24))
        self.assertEqual(long["nwk_src_ieee"], "0x1112131415161718")
        self.assertEqual(long["nwk_dst_ieee"], "0x0102030405060708")
        self.assertEqual(long["security_level_on_wire"], 0)
        self.assertEqual(long["status"], "nwk_protected")
        self.assertNotIn("command_id", long)

    def test_source_route_and_security_offsets(self):
        row = analyze_bytes(capture([sll2(zep(mac_frame(True, route=True)))]))["records"][0]
        self.assertEqual(row["nwk_relays"], ["0x1234", "0x5678"])
        self.assertEqual(row["nwk_header_length"], 30)
        self.assertEqual(row["security_header_length"], 14)
        self.assertEqual(row["protected_payload_hex"], "aa" * 17)

    def test_ack_and_mac_poll_are_not_nwk_commands(self):
        poll = bytes.fromhex("63888b47600000c74d043e80")
        ack = bytes.fromhex("0200074080")
        packets = [sll2(b"EX\x02\x02\x00\x00\x00\x01"), sll2(zep(poll)), sll2(zep(ack))]
        report = analyze_bytes(capture(packets))
        self.assertEqual([r["status"] for r in report["records"]], ["zep_ack", "mac_command", "mac_ack"])
        self.assertEqual(report["records"][1]["mac_command_id"], 4)
        self.assertEqual(report["bursts"], [])

    def test_duplicates_and_conflicts_remain_distinct(self):
        original = zep(mac_frame())
        # Same radio frame, new ZEP reception; then a conflicting payload under the same counter.
        payloads = [original, original, zep(mac_frame(), sequence=2), zep(mac_frame(body=b"\xbb" * 17), sequence=3)]
        report = analyze_bytes(capture([sll2(p) for p in payloads]))
        rows = report["records"]
        self.assertEqual(rows[1]["same_zep_as_record"], 1)
        self.assertEqual(rows[2]["same_mac_bytes_as_record"], 1)
        self.assertNotIn("same_zep_as_record", rows[2])
        self.assertEqual(rows[3]["different_payload_same_security_counter_as_record"], 1)
        self.assertEqual(sum(report["shape_counts"].values()), 3)
        self.assertEqual(report["security_counter_conflict_records"], [4])

    def test_temporal_bursts_use_capture_start_and_gap(self):
        poll = bytes.fromhex("63888b47600000c74d043e80")
        packets = [sll2(zep(poll)), sll2(zep(mac_frame())), sll2(zep(mac_frame(sequence=8)))]
        report = analyze_bytes(capture(packets, times=[(1000, 0), (1015, 0), (1025, 0)]))
        self.assertEqual([b["start_seconds"] for b in report["bursts"]], [15, 25])
        self.assertEqual(report["duration_seconds"], 25)
        self.assertEqual(analyze_bytes(capture(packets), channel=20)["bursts"], [])

    def test_bad_frames_report_errors_without_losing_next_record(self):
        good = zep(mac_frame())
        bad_crc = zep(mac_frame()[:-1] + b"\x00")
        modern_mac = zep(b"\x61\xa8" + mac_frame()[2:])
        packets = [sll2(good[:-1]), sll2(good, fragment=0x2000), sll2(bad_crc), sll2(modern_mac), sll2(good)]
        rows = analyze_bytes(capture(packets))["records"]
        self.assertEqual([r["status"] for r in rows], ["parse_error", "parse_error", "radio_crc_failed", "parse_error", "nwk_protected"])
        self.assertNotIn("direction", rows[0])

    def test_truncated_pcap_is_rejected(self):
        data = capture([sll2(zep(mac_frame()))])
        for truncated in (data[:3], data[:23], data[:30], data[:-1]):
            with self.subTest(length=len(truncated)), self.assertRaises(sniffer.ParseError):
                analyze_bytes(truncated)
        with self.assertRaisesRegex(sniffer.ParseError, "PCAPNG"):
            analyze_bytes(b"\x0a\x0d\x0d\x0a")


if __name__ == "__main__":
    unittest.main()
