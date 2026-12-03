"""The HD probe card module (plans/card-loader.md, milestone M6): the generated header
native/card-loader/modules/hd_probe/ builds hd_probe.so from.

    hd_probe_module.h  the coprocessor working state the probe reads (all runtime RAM, beyond cpapp-b.bin's loaded
                       image), and the stock 6.02 coprocessor code it checks first (the guards)

hd_probe.so answers M6's deciding question on the camera: which sensor readout each XAVC S HD frame rate runs on
(route A: the 4K drive modes 0x8c0/0x880, route B: the 3x-binned modes; plans/open-gate-hd-research.md). It reads the
state the kit's read-only levels 8 and 15 report (ct6_level1_run.py at 2f2a021, lines 836-849 and 532-545):

    0x011d1194  8 x u16: readout W, H; crop start X, Y; crop W, H; front end W, H        (level 8)
    0x011d11ac  u16 W, H, u32 drive-mode id: the size source and the readout mode       (level 8)
    0x0145091c  10 x u16: second scaler input W, H; window start X, Y; size W, H; fractions (level 8)
    0x0143c734  the movie size table up to 0x0143c8a8; 0x143c7bc is size class 3's output W, H, the 4K entry the
                kit's outsz2560_v1 edits (level 15)

The size table's base and end are what stock 6.02's coprocessor code builds with movw/movt (83 and 28 builders); the
first builder of each is a guard. The three level-8 addresses are fields of structures the code reaches through other
registers, so no instruction pins them; the guards stand for "this is stock 6.02's coprocessor", which the kit's
level 8 read them on. Read only: nothing here writes camera memory.

The header is committed so the M1 build stays one zig call per module; tests/test_hd_probe_module.py regenerates it
from stock 6.02's cpapp-b.bin and requires the committed bytes. Offline only.
"""
from __future__ import annotations

import argparse
import hashlib
import struct
from dataclasses import dataclass
from pathlib import Path

from .common import require

_ROOT = Path(__file__).resolve().parents[1]
MODULE_DIR = _ROOT / "native/card-loader/modules/hd_probe"
HEADER = "hd_probe_module.h"

CPAPP_SHA256 = "7b9b137d696e5972d20db7f9119076172ed8e0730805d7f0b4c31b87689e2c2b"
CP_IMAGE_VA = 0x108000                 # cpapp-b.bin file offset = CP VA - 0x108000 (a7m4/open_gate_sites.py)
CP_READ_MIN = 0x128000                 # start of CPAPP-B.BIN's code in CP RAM (pilot.h names it too)
SIZE_TABLE = 0x0143C734
SIZE_TABLE_END = 0x0143C8A8
SIZE_CLASS3_OUTPUT = 0x0143C7BC        # outsz2560_v1's site: 000f7008 = 3840x2160


@dataclass(frozen=True)
class Read:
    va: int
    length: int
    what: str


READS = (
    Read(0x011D1194, 16, "readout W,H; crop start X,Y; crop W,H; front end W,H (8 x u16)"),
    Read(0x011D11AC, 12, "size source W,H (u16), drive-mode id (u32), spare"),
    Read(0x0145091C, 20, "second scaler: input W,H; start X,Y; size W,H; four 12-bit fractions (10 x u16)"),
    Read(SIZE_TABLE, SIZE_TABLE_END - SIZE_TABLE, "movie size table (0x143c7bc: size class 3's output W,H)"),
)


@dataclass(frozen=True)
class Guard:
    va: int
    length: int
    what: str


def _t2_movwt(h1: int, h2: int):
    """('movw'|'movt', rd, imm16) for a Thumb-2 MOVW/MOVT (T3/T1) halfword pair, else None."""
    if h1 & 0xFBF0 == 0xF240:
        kind = "movw"
    elif h1 & 0xFBF0 == 0xF2C0:
        kind = "movt"
    else:
        return None
    if h2 & 0x8000:
        return None
    imm = (h1 & 0xF) << 12 | ((h1 >> 10) & 1) << 11 | ((h2 >> 12) & 7) << 8 | (h2 & 0xFF)
    return kind, (h2 >> 8) & 0xF, imm


def builders(cpapp: bytes, target: int) -> list[tuple[int, int]]:
    """(movw VA, movt VA + 4) of every movw/movt pair (same register, movt within 24 bytes) that builds `target`."""
    out = []
    for off in range(0, len(cpapp) - 4, 2):
        r = _t2_movwt(*struct.unpack_from("<HH", cpapp, off))
        if not r or r[0] != "movt" or r[2] != target >> 16:
            continue
        for back in range(4, 28, 2):
            if off - back < 0:
                break
            q = _t2_movwt(*struct.unpack_from("<HH", cpapp, off - back))
            if q and q[0] == "movw" and q[1] == r[1]:
                if q[2] == target & 0xFFFF:
                    out.append((off - back + CP_IMAGE_VA, off + 4 + CP_IMAGE_VA))
                break
    return out


def guards(cpapp: bytes) -> tuple[Guard, ...]:
    require(hashlib.sha256(cpapp).hexdigest() == CPAPP_SHA256, "HD_PROBE_INPUT", "cpapp-b.bin is not stock 6.02's")
    out = [Guard(CP_READ_MIN, 64, "the first 64 bytes of CPAPP-B.BIN's code in CP RAM")]
    for target, name in ((SIZE_TABLE, "size table base"), (SIZE_TABLE_END, "size table end")):
        found = builders(cpapp, target)
        require(found, "HD_PROBE_INPUT", f"no movw/movt builds {target:#x}")
        lo, hi = found[0]
        out.append(Guard(lo, hi - lo, f"movw/movt building the {name} {target:#x} (first of {len(found)})"))
    for r in READS:
        require(r.va >= CP_IMAGE_VA + len(cpapp), "HD_PROBE_INPUT", f"{r.va:#x} is inside the loaded image")
    return tuple(out)


def _bytes(cpapp: bytes, g: Guard) -> bytes:
    return cpapp[g.va - CP_IMAGE_VA:g.va - CP_IMAGE_VA + g.length]


def header(cpapp: bytes) -> str:
    gs = guards(cpapp)
    flat, rows, at = b"", [], 0
    for g in gs:
        rows.append(f"    {{{g.va:#x}u, {at}u, {g.length}u}},  /* {g.what} */")
        flat += _bytes(cpapp, g)
        at += g.length
    body = "\n".join("    " + ", ".join(f"0x{b:02x}" for b in flat[i:i + 16]) + "," for i in range(0, len(flat), 16))
    reads = "\n".join(f"    {{{r.va:#x}u, {r.length}u}},  /* {r.what} */" for r in READS)
    return ("/* Generated by a7m4/hd_probe_module.py from stock 6.02's cpapp-b.bin; tests/test_hd_probe_module.py\n"
            " * regenerates it. Do not edit. */\n"
            "#ifndef HD_PROBE_MODULE_H\n#define HD_PROBE_MODULE_H\n#include <stdint.h>\n\n"
            f'#define HD_PROBE_CPAPP_SHA256 "{CPAPP_SHA256}"\n'
            f"#define HD_PROBE_SIZE_CLASS3_OUTPUT {SIZE_CLASS3_OUTPUT:#x}u   /* outsz2560_v1's 4K entry */\n\n"
            f"#define HD_PROBE_STATE_BYTES {sum(r.length for r in READS)}u   /* the reads, back to back */\n\n"
            "typedef struct {\n    uint32_t va;\n    uint32_t length;\n} hd_probe_read;\n\n"
            "/* Coprocessor working state (runtime RAM), read in this order each poll. */\n"
            f"static const hd_probe_read hd_probe_reads[{len(READS)}] = {{\n{reads}\n}};\n\n"
            "/* Coprocessor code that must hold stock 6.02's bytes before any state is read: bytes[first .. first + length). */\n"
            "typedef struct {\n    uint32_t va;\n    uint32_t first;\n    uint32_t length;\n} hd_probe_guard;\n\n"
            f"static const hd_probe_guard hd_probe_guards[{len(gs)}] = {{\n" + "\n".join(rows) + "\n};\n\n"
            f"static const uint8_t hd_probe_guard_bytes[{len(flat)}] = {{\n{body}\n}};\n\n"
            "#endif\n")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--cpapp", type=Path, required=True, help="stock 6.02 nflasha8 cpapp-b.bin")
    args = parser.parse_args()
    MODULE_DIR.mkdir(parents=True, exist_ok=True)
    (MODULE_DIR / HEADER).write_text(header(args.cpapp.read_bytes()), "utf-8")
    print(MODULE_DIR / HEADER)


if __name__ == "__main__":
    main()
