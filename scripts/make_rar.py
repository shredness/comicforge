#!/usr/bin/env python3
"""Write a minimal valid RAR4 archive (stored, no compression) for tests.

There is no RAR writer in the image (rar is proprietary), so CI builds a fixture
by hand to prove unrar really extracts a .cbr. Usage:
    make_rar.py OUT.rar NAME=BYTES_FILE [NAME=BYTES_FILE ...]
    make_rar.py OUT.rar --pages N [--wrap DIR] [--mode OCTAL]
"""
import struct
import sys
import zlib

MARKER = b"Rar!\x1a\x07\x00"
END_BLOCK = bytes.fromhex("c43d7b00400700")
DOS_TIME = ((2020 - 1980) << 25) | (1 << 21) | (1 << 16)


def _crc16(data):
    return zlib.crc32(data) & 0xFFFF


def main_header():
    body = struct.pack("<BHHHI", 0x73, 0x0000, 13, 0, 0)
    return struct.pack("<H", _crc16(body)) + body


def file_block(name, data, mode=0o100644):
    raw = name.encode("utf-8")
    head_size = 32 + len(raw)
    body = struct.pack(
        "<BHHIIBIIBBHI",
        0x74, 0x8000, head_size, len(data), len(data),
        3, zlib.crc32(data) & 0xFFFFFFFF, DOS_TIME, 20, 0x30, len(raw), mode,
    ) + raw
    return struct.pack("<H", _crc16(body)) + body + data


def build(files, mode=0o100644):
    out = bytearray(MARKER) + main_header()
    for name, data in files:
        out += file_block(name, data, mode)
    return bytes(out + END_BLOCK)


def main(argv):
    out = argv[1]
    mode = 0o100644
    if "--pages" in argv:
        n = int(argv[argv.index("--pages") + 1])
        wrap = argv[argv.index("--wrap") + 1] if "--wrap" in argv else ""
        prefix = wrap.rstrip("/") + "/" if wrap else ""
        mode = int(argv[argv.index("--mode") + 1], 8) if "--mode" in argv else 0o100644
        files = [(f"{prefix}{i:03d}.jpg", (b"\xff\xd8page%d" % i) * 64) for i in range(1, n + 1)]
    else:
        files = []
        for spec in argv[2:]:
            name, path = spec.split("=", 1)
            files.append((name, open(path, "rb").read()))
    with open(out, "wb") as f:
        f.write(build(files, mode if "--pages" in argv else 0o100644))


if __name__ == "__main__":
    main(sys.argv)
