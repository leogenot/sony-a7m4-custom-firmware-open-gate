"""The DCI card module (plans/card-loader.md, milestone M4): the generated header native/card-loader/modules/dci/
builds from.

    dci_module.h  the stock 6.02 sites dci.so changes in appFw.so (relative to its load base), each with the bytes it
                  must find there, and the head of each record a site belongs to, checked but never written

dci.so shows Sony's own XAVC S-I DCI 4K row in File Format and its Rec Frame Rate item and rows by setting their
per-product flag for the A7 IV (index 19), the data alpha-dci set in v0.1.3's appFw.so (methods/18-dci-module):

    rows   +0x6a (+0x44 + 2 x 19), read by Sony's row check 0x1c20420: File Format's DCI row (141) and DCI Rec Frame
           Rate 30p, 25p, 24p, 29.97p, 23.98p (202, 203, 204, 206, 207); alpha-dci 697c2f0
    leaf   +0x52 (+0x2c + 2 x 19), read by Sony's item check 0x1c2006c: the DCI Rec Frame Rate item (42); 8272796

Each site is found by content: the record alpha-dci edited in v0.1.3's appFw.so must occur exactly once in stock
6.02's, and its stock 6.02 address is the site's. alpha-dci's other data edit, the DCI row's +0x30 availability index
(0x15 -> 0), is not taken: alpha-dci-0.3's camera log read that check's setting 0x2530 as 2, which passes it, so
Sony's check stays.

The header is committed so the M1 build stays one zig call per module; tests/test_dci_module.py regenerates it from
stock 6.02's and v0.1.3's appFw.so and requires the committed bytes. Offline only.
"""
from __future__ import annotations

import argparse
import hashlib
import struct
from dataclasses import dataclass
from pathlib import Path

from .common import require
from .menu_module import _Elf

_ROOT = Path(__file__).resolve().parents[1]
MODULE_DIR = _ROOT / "native/card-loader/modules/dci"
HEADER = "dci_module.h"

APPFW_SHA256 = "1e1b9202eaa69198f20df03dbfdab2f103b206cc4ebcd2e7bd817e6a710018a2"
V013_APPFW_SHA256 = "c5f9bc7c6e0401b92a3b244122f3e013f61db4ae0ba2e423f02b2760adccf5fc"

ROW, LEAF = 0x80, 0xC0          # record sizes: an option row, an item's leaf
ROW_FLAG, LEAF_FLAG = 0x6A, 0x52  # the A7 IV's per-product flag (index 19) in each
HEAD = 16                       # record bytes checked as its identity (alias or title first)


@dataclass(frozen=True)
class Edit:
    """One alpha-dci flag edit in v0.1.3's appFw.so (native/open-gate/layout.json "menu_edits" on alpha-dci)."""
    v013_va: int
    size: int       # ROW or LEAF
    key: int        # the record's first word: an option row's alias, a leaf's title text id
    field: int      # ROW_FLAG or LEAF_FLAG
    commit: str     # the alpha-dci commit that set it
    what: str


ALPHA_DCI = (
    Edit(0x4007AF0, ROW, 141, ROW_FLAG, "697c2f0", "File Format: XAVC S-I DCI 4K"),
    Edit(0x4069270, ROW, 202, ROW_FLAG, "697c2f0", "DCI Rec Frame Rate: 30p"),
    Edit(0x40692F0, ROW, 203, ROW_FLAG, "697c2f0", "DCI Rec Frame Rate: 25p"),
    Edit(0x4069370, ROW, 204, ROW_FLAG, "697c2f0", "DCI Rec Frame Rate: 24p"),
    Edit(0x4069470, ROW, 206, ROW_FLAG, "697c2f0", "DCI Rec Frame Rate: 29.97p"),
    Edit(0x40694F0, ROW, 207, ROW_FLAG, "697c2f0", "DCI Rec Frame Rate: 23.98p"),
    Edit(0x597BA50, LEAF, 0x200A46F, LEAF_FLAG, "8272796", "Rec Frame Rate item 42 (XAVC S-I DCI 4K's) leaf"),
)
OLD, NEW = b"\0\0", b"\1\0"     # flag off -> on (16-bit 0 -> 1, as alpha-dci)


@dataclass(frozen=True)
class Site:
    va: int         # stock 6.02 appFw.so VA of the flag (the module adds the load base)
    record: int     # stock 6.02 VA of its record
    head: bytes     # the record's first HEAD bytes on stock 6.02
    old: bytes
    new: bytes
    edit: Edit


def _va(elf: _Elf, offset: int, n: int) -> int:
    """The VA a file offset loads at (inside one PT_LOAD's file bytes)."""
    for kind, _, off, vaddr, _, filesz, _, _ in elf.phdrs:
        if kind == 1 and off <= offset and offset + n <= off + filesz:
            return offset - off + vaddr
    raise AssertionError(f"file offset {offset:#x} is in no PT_LOAD")


def locate(appfw: bytes, v013: bytes) -> tuple[int, ...]:
    """Each alpha-dci record's stock 6.02 VA: the one place stock 6.02's file holds that record's v0.1.3 bytes."""
    require(hashlib.sha256(appfw).hexdigest() == APPFW_SHA256, "DCI_INPUT", "appFw.so is not stock 6.02's")
    require(hashlib.sha256(v013).hexdigest() == V013_APPFW_SHA256, "DCI_INPUT", "the v0.1.3 appFw.so is not v0.1.3's")
    stock, old = _Elf(appfw), _Elf(v013)
    found = []
    for edit in ALPHA_DCI:
        record = old.read(edit.v013_va, edit.size)
        require(struct.unpack_from("<I", record)[0] == edit.key, "DCI_INPUT",
                f"v0.1.3 {edit.v013_va:#x} is not the record with key {edit.key:#x}")
        at = appfw.find(record)
        require(at >= 0, "DCI_INPUT", f"stock 6.02 has no copy of v0.1.3's {edit.what} record")
        require(appfw.find(record, at + 1) < 0, "DCI_INPUT", f"stock 6.02 has more than one {edit.what} record")
        found.append(_va(stock, at, edit.size))
    return tuple(found)


def sites(appfw: bytes, v013: bytes) -> tuple[Site, ...]:
    """The flag sites in alpha-dci's order, each with stock 6.02's old bytes (0) and record head (checked there)."""
    elf = _Elf(appfw)
    relocs = elf.relocations()
    out = []
    for edit, record in zip(ALPHA_DCI, locate(appfw, v013)):
        for lo, n in ((record, HEAD), (record + edit.field, len(OLD))):   # compared as plain bytes: no relocation
            for at in range(lo - 7, lo + n):
                require(at not in relocs, "DCI_INPUT", f"a relocation touches {lo:#x}")
        old = elf.read(record + edit.field, len(OLD))
        require(old == OLD, "DCI_INPUT", f"{edit.what}: the A7 IV flag is not off on stock 6.02")
        out.append(Site(record + edit.field, record, elf.read(record, HEAD), old, NEW, edit))
    return tuple(out)


def _c_bytes(data: bytes) -> str:
    return "{" + ", ".join(f"0x{b:02x}" for b in data) + "}"


def header(appfw: bytes, v013: bytes) -> str:
    rows = "\n".join(
        f"    {{{s.va:#x}u, {s.record:#x}u, {_c_bytes(s.head)}, {_c_bytes(s.old)}, {_c_bytes(s.new)}}},"
        f"  /* {s.edit.what}: +{s.edit.field:#x} (alpha-dci {s.edit.commit}) */" for s in sites(appfw, v013))
    return ("/* Generated by a7m4/dci_module.py from stock 6.02's and v0.1.3's appFw.so; tests/test_dci_module.py\n"
            " * regenerates it. Do not edit. */\n"
            "#ifndef DCI_MODULE_H\n#define DCI_MODULE_H\n#include <stdint.h>\n\n"
            f'#define DCI_APPFW_SHA256 "{APPFW_SHA256}"\n'
            f"#define DCI_HEAD {HEAD}u\n\n"
            "/* va: the A7 IV's per-product flag (appFw.so VA; the module adds the load base), old -> new_bytes.\n"
            " * record: the record it belongs to, whose first DCI_HEAD bytes must read back as head (never written). */\n"
            "typedef struct {\n    uint32_t va;\n    uint32_t record;\n    uint8_t head[DCI_HEAD];\n"
            "    uint8_t old[2];\n    uint8_t new_bytes[2];\n} dci_site;\n\n"
            "/* At init, in this order, with the module's fuse armed. */\n"
            f"static const dci_site dci_sites[{len(ALPHA_DCI)}] = {{\n{rows}\n}};\n\n"
            "#endif\n")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--appfw", type=Path, required=True, help="stock 6.02 nflasha15 lib/appFw.so")
    parser.add_argument("--v013-appfw", type=Path, required=True, help="v0.1.3 nflasha15 lib/appFw.so (alpha-dci's base)")
    args = parser.parse_args()
    text = header(args.appfw.read_bytes(), args.v013_appfw.read_bytes())
    MODULE_DIR.mkdir(parents=True, exist_ok=True)
    (MODULE_DIR / HEADER).write_text(text, "utf-8")
    print(MODULE_DIR / HEADER)


if __name__ == "__main__":
    main()
