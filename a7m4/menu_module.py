"""The menu card module (plans/card-loader.md, milestone M3): the generated header native/card-loader/modules/menu/
builds from.

    menu_module.h  the stock 6.02 sites menu.so changes in appFw.so (relative to its load base), each with the bytes
                   it must find there, and the guards for libObj.so's text maker

menu.so turns Sony's hidden De-Squeeze Display item (MENU > Display Option, leaf 0x5913fb8) into an "Open Gate" row
(methods/17-module-menu/README.en.md). Two batches, both checked against these old bytes at init:

    init   shown (leaf +0x52 and each row's +0x6a: the kit's dsqmenu_v7 values) and the leaf's getter, setter and
           commit (+0x78/+0x80/+0x88, relocated pointers) pointed at the module
    label  on the first getter call: the leaf's title (+0x0) and help (+0xc), and each row's text (+0x8) and help
           (+0x10), set to text ids made at run time by libObj.so's text maker

The header is committed so the M1 build stays one zig call per module; tests/test_menu_module.py regenerates it from
the kit's dsqmenu_v7 design and stock 6.02's appFw.so and libObj.so and requires the committed bytes. Offline only.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import struct
from dataclasses import dataclass
from pathlib import Path

from .common import require

_ROOT = Path(__file__).resolve().parents[1]
MODULE_DIR = _ROOT / "native/card-loader/modules/menu"
HEADER = "menu_module.h"

APPFW_SHA256 = "1e1b9202eaa69198f20df03dbfdab2f103b206cc4ebcd2e7bd817e6a710018a2"
LIBOBJ_SHA256 = "0d4957f95e73b3ab643ef584c53f37de71098d3e353de15d3088651710ca2ba6"

# De-Squeeze Display (data index 1085): three rows of setting 0x815, values 0..2 = off, 4K 3:2, 5.7K 3:2.
LEAF = 0x5913FB8
ROWS = 0x3FEA070
ROW_STRIDE = 0x80
ALIAS_BASE = 3273                  # row ids 3273..3275; the commit gets the chosen row's id
OPTIONS = 3
CALLBACKS = {0x78: ("getter", 0x1C4E814), 0x80: ("setter", 0x1CC12F8), 0x88: ("commit", 0x1CD5F18)}

# libObj.so's text maker (read from the kit's DSQ7 block; tests/test_module_menu_map.py pins both readings).
GET_INSTANCE = "_ZN2ux6resmgr15ResourceManager15sys_getInstanceEv"
GET_INSTANCE_VA = 0x170A5C
GET_INSTANCE_WORDS = bytes.fromhex("000b00b000ac40f91f0000f1000b00b00080059100109f9ac0035fd6")
MAKE_TEXT_DELTA = 0x50A70          # MAKE_TEXT = sys_getInstance - this
MAKE_TEXT_WORDS = bytes.fromhex("fd7bbba9fd030091f35301a9f40300aae00301aaf55b02a9f50301aaf60302aa")
INSTANCE_DELTA = 0x1606FC          # the ResourceManager instance pointer: sys_getInstance + this
INSTANCE_OBJ = 0x20                # MAKE_TEXT's first argument: *(instance + this)

# The texts, in label-index order: the row labels are indexes 2..4 (value 0..2).
TEXTS = ("Open Gate", "Applies at the next start", "Off", "4K 3:2", "5.7K 3:2")
TITLE, HELP, OFF = 0, 1, 2

KIND_BYTES, KIND_CALLBACK, KIND_TEXT = 0, 1, 2
_CALLBACK_INDEX = {"getter": 0, "setter": 1, "commit": 2}
_R_AARCH64_RELATIVE = 1027
_PT_LOAD, _PT_DYNAMIC = 1, 2
_DT_RELA, _DT_RELASZ = 7, 8


@dataclass(frozen=True)
class Site:
    va: int            # appFw.so VA (the module adds the load base)
    kind: int          # KIND_*
    index: int         # callback (getter 0, setter 1, commit 2) or text (TEXTS index); 0 for bytes
    old: bytes         # bytes there on stock 6.02; for a callback, the stock target's VA (the load base is added)
    new: bytes         # KIND_BYTES only; empty otherwise
    what: str


class _Elf:
    def __init__(self, data: bytes):
        self.data = data
        phoff, = struct.unpack_from("<Q", data, 0x20)
        phnum, = struct.unpack_from("<H", data, 0x38)
        self.phdrs = [struct.unpack_from("<IIQQQQQQ", data, phoff + i * 56) for i in range(phnum)]

    def offset(self, va: int, n: int) -> int:
        for kind, _, off, vaddr, _, filesz, _, _ in self.phdrs:
            if kind == _PT_LOAD and vaddr <= va and va + n <= vaddr + filesz:
                return va - vaddr + off
        raise AssertionError(f"{va:#x} is in no PT_LOAD")

    def read(self, va: int, n: int) -> bytes:
        at = self.offset(va, n)
        return self.data[at:at + n]

    def relocations(self) -> dict[int, tuple[int, int]]:
        """r_offset -> (type, addend) for every RELA entry."""
        dynamic = next(p for p in self.phdrs if p[0] == _PT_DYNAMIC)
        tags, at = {}, dynamic[2]
        while True:
            tag, value = struct.unpack_from("<qQ", self.data, at)
            at += 16
            if tag == 0:
                break
            tags.setdefault(tag, value)
        rela = self.offset(tags[_DT_RELA], tags[_DT_RELASZ])
        return {r_offset: (info & 0xFFFFFFFF, addend) for r_offset, info, addend in
                struct.iter_unpack("<QQq", self.data[rela:rela + tags[_DT_RELASZ]])}


def _kit_patch(design: dict, va: int) -> tuple[bytes, bytes]:
    patch = next((p for p in design["patches"] if int(p["va"], 16) == va), None)
    require(patch is not None, "MENU_KIT", f"the kit's dsqmenu_v7 has no patch at {va:#x}")
    return bytes.fromhex(patch["old"]), bytes.fromhex(patch["new"])


def sites(appfw: bytes, design: dict) -> tuple[tuple[Site, ...], tuple[Site, ...]]:
    """The init and label batches, each site's old bytes read from stock 6.02 appFw.so (and checked there)."""
    require(hashlib.sha256(appfw).hexdigest() == APPFW_SHA256, "MENU_INPUT", "appFw.so is not stock 6.02's")
    elf = _Elf(appfw)
    relocs = elf.relocations()

    def stock(va: int, n: int) -> bytes:
        for at in range(va - 7, va + n):       # no relocation may touch a site the module compares as plain bytes
            require(at not in relocs, "MENU_INPUT", f"a relocation touches {va:#x}")
        return elf.read(va, n)

    init: list[Site] = []
    # Shown: the kit's column-19 flag on the leaf (+0x52; the kit's 6-byte patch also raises the row count, which we
    # keep at 3) and on each row (+0x6a).
    old, new = _kit_patch(design, LEAF + 0x52)
    init.append(Site(LEAF + 0x52, KIND_BYTES, 0, stock(LEAF + 0x52, 2), new[:2], "leaf +0x52: column-19 flag on"))
    require(old[:2] == init[-1].old, "MENU_KIT", "the kit's leaf +0x52 old bytes are not stock 6.02's")
    for i in range(OPTIONS):
        va = ROWS + i * ROW_STRIDE + 0x6A
        old, new = _kit_patch(design, va)
        require(old == stock(va, len(old)), "MENU_KIT", f"the kit's {va:#x} old bytes are not stock 6.02's")
        init.append(Site(va, KIND_BYTES, 0, old, new, f"row {ALIAS_BASE + i} +0x6a: column-19 flag on"))
    for field, (name, target) in CALLBACKS.items():
        va = LEAF + field
        require(relocs.get(va) == (_R_AARCH64_RELATIVE, target) and elf.read(va, 8) == struct.pack("<Q", target),
                "MENU_INPUT", f"leaf +{field:#x} is not a relocated pointer to {target:#x}")
        init.append(Site(va, KIND_CALLBACK, _CALLBACK_INDEX[name], struct.pack("<Q", target), b"",
                         f"leaf +{field:#x}: the {name} -> menu.so's"))

    label = [Site(LEAF + 0x0, KIND_TEXT, TITLE, stock(LEAF + 0x0, 4), b"", "leaf +0x0: title"),
             Site(LEAF + 0xC, KIND_TEXT, HELP, stock(LEAF + 0xC, 4), b"", "leaf +0xc: help")]
    for i in range(OPTIONS):
        row = ROWS + i * ROW_STRIDE
        require(struct.unpack("<I", stock(row, 4))[0] == ALIAS_BASE + i, "MENU_INPUT", f"row {i} is not {ALIAS_BASE + i}")
        require(struct.unpack("<III", stock(row + 0x30, 12)) == (0, i, 0x815), "MENU_INPUT", f"row {i} is not value {i}")
        label.append(Site(row + 0x8, KIND_TEXT, OFF + i, stock(row + 0x8, 4), b"",
                          f"row {ALIAS_BASE + i} +0x8: text '{TEXTS[OFF + i]}'"))
        label.append(Site(row + 0x10, KIND_TEXT, HELP, stock(row + 0x10, 4), b"", f"row {ALIAS_BASE + i} +0x10: help"))
    return tuple(init), tuple(label)


def check_libobj(libobj: bytes) -> None:
    """The text maker's guards are stock 6.02 libObj.so's bytes at the addresses the module computes."""
    require(hashlib.sha256(libobj).hexdigest() == LIBOBJ_SHA256, "MENU_INPUT", "libObj.so is not stock 6.02's")
    elf = _Elf(libobj)
    require(elf.read(GET_INSTANCE_VA, len(GET_INSTANCE_WORDS)) == GET_INSTANCE_WORDS, "MENU_INPUT",
            "sys_getInstance is not the guarded words")
    require(elf.read(GET_INSTANCE_VA - MAKE_TEXT_DELTA, len(MAKE_TEXT_WORDS)) == MAKE_TEXT_WORDS, "MENU_INPUT",
            "the text maker is not the guarded words")


def _c_bytes(data: bytes) -> str:
    return "{" + ", ".join(f"0x{b:02x}" for b in data) + "}"


def _c_site(site: Site) -> str:
    return (f"    {{{site.va:#x}u, {len(site.old)}, {site.kind}, {site.index}, {_c_bytes(site.old)}, "
            f"{_c_bytes(site.new) if site.new else '{0}'}}},  /* {site.what} */")


def header(appfw: bytes, libobj: bytes, design: dict) -> str:
    init, label = sites(appfw, design)
    check_libobj(libobj)
    texts = ",\n".join(f'    "{t}"' for t in TEXTS)
    return ("/* Generated by a7m4/menu_module.py from the kit's dsqmenu_v7 design and stock 6.02 appFw.so and libObj.so;\n"
            " * tests/test_menu_module.py regenerates it. Do not edit. */\n"
            "#ifndef MENU_MODULE_H\n#define MENU_MODULE_H\n#include <stdint.h>\n\n"
            f'#define MENU_APPFW_SHA256 "{APPFW_SHA256}"\n'
            f'#define MENU_LIBOBJ_SHA256 "{LIBOBJ_SHA256}"\n'
            f'#define MENU_GET_INSTANCE "{GET_INSTANCE}"\n'
            f"#define MENU_GET_INSTANCE_VA {GET_INSTANCE_VA:#x}u\n"
            f"#define MENU_MAKE_TEXT_DELTA {MAKE_TEXT_DELTA:#x}u\n"
            f"#define MENU_INSTANCE_DELTA {INSTANCE_DELTA:#x}u\n"
            f"#define MENU_INSTANCE_OBJ {INSTANCE_OBJ:#x}u\n"
            f"#define MENU_ALIAS_BASE {ALIAS_BASE}u\n"
            f"#define MENU_OPTIONS {OPTIONS}u\n\n"
            f"static const uint8_t menu_get_instance_words[{len(GET_INSTANCE_WORDS)}] = {_c_bytes(GET_INSTANCE_WORDS)};\n"
            f"static const uint8_t menu_make_text_words[{len(MAKE_TEXT_WORDS)}] = {_c_bytes(MAKE_TEXT_WORDS)};\n\n"
            f"enum {{ MENU_SITE_BYTES = {KIND_BYTES}, MENU_SITE_CALLBACK = {KIND_CALLBACK}, MENU_SITE_TEXT = {KIND_TEXT} }};\n"
            f"enum {{ MENU_TEXT_TITLE = {TITLE}, MENU_TEXT_HELP = {HELP}, MENU_TEXT_OFF = {OFF}, "
            f"MENU_TEXT_COUNT = {len(TEXTS)} }};\n\n"
            "/* va: appFw.so VA (the module adds the load base). kind MENU_SITE_BYTES: old -> new. MENU_SITE_CALLBACK: old\n"
            " * is the stock target's VA (plus the load base), new is menu.so's getter (0), setter (1) or commit (2).\n"
            " * MENU_SITE_TEXT: old is Sony's text id, new is the id made at run time for text[index]. */\n"
            "typedef struct {\n    uint32_t va;\n    uint8_t length;\n    uint8_t kind;\n    uint8_t index;\n"
            "    uint8_t old[8];\n    uint8_t new_bytes[8];\n} menu_site;\n\n"
            f"static const char *const menu_texts[{len(TEXTS)}] = {{\n{texts}\n}};\n\n"
            f"/* At init, in this order, with the module's fuse armed. */\n"
            f"static const menu_site menu_init_sites[{len(init)}] = {{\n" + "\n".join(map(_c_site, init)) + "\n};\n\n"
            f"/* On the first getter call (the menu's thread), in this order, with the module's fuse armed. */\n"
            f"static const menu_site menu_label_sites[{len(label)}] = {{\n" + "\n".join(map(_c_site, label)) + "\n};\n\n"
            "#endif\n")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--appfw", type=Path, required=True, help="stock 6.02 nflasha15 lib/appFw.so")
    parser.add_argument("--libobj", type=Path, required=True, help="stock 6.02 nflasha15 lib/libObj.so")
    parser.add_argument("--dsqmenu", type=Path, required=True, help="the kit's designs/dsqmenu_v7.json")
    args = parser.parse_args()
    text = header(args.appfw.read_bytes(), args.libobj.read_bytes(), json.loads(args.dsqmenu.read_text("utf-8")))
    MODULE_DIR.mkdir(parents=True, exist_ok=True)
    (MODULE_DIR / HEADER).write_text(text, "utf-8")
    print(MODULE_DIR / HEADER)


if __name__ == "__main__":
    main()
