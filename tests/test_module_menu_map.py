"""Method 17 (plans/card-loader.md, milestone M3): the stock 6.02 menu facts a card module `menu.so` would build on,
checked against stock appFw.so. Research only: no module exists yet (methods/17-module-menu/README.en.md, "Map").

Needs the unpacked stock appFw.so (workspace layout, as tests/test_card_loader.py). The dsqmenu_v7 check also needs
ArcaneLantern's kit design file; set CL_DSQMENU or keep the workspace layout.
"""
import json
import os
import struct
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
WORKSPACE = ROOT.parent
APPFW = WORKSPACE / "unpacked/BODYDATA-6.02/firmware.tar_unpacked/0700_part_image/dev/nflasha15_unpacked/lib/appFw.so"
DSQMENU = Path(os.environ.get(
    "CL_DSQMENU", WORKSPACE / "a7iv-open-gate-test/windows/tools/modding/designs/dsqmenu_v7.json"))

needs_appfw = pytest.mark.skipif(not APPFW.is_file(), reason=f"unpacked stock appFw.so is not at {APPFW}")
needs_dsqmenu = pytest.mark.skipif(not DSQMENU.is_file(), reason=f"the kit's dsqmenu_v7 design is not at {DSQMENU}")

R_AARCH64_RELATIVE = 1027
PT_LOAD, PT_DYNAMIC, PT_GNU_RELRO = 1, 2, 0x6474E552
DT_RELA, DT_RELASZ = 7, 8

# De-Squeeze Display (leaf 1085, MENU > Display Option): three rows, values 0..2 of setting 0x815, and its getter,
# setter and commit as relocated pointers, the same leaf layout beta's og_menu.c fills (+0x78/+0x80/+0x88).
LEAF = 0x5913FB8
LEAF_ROWS = {0x58: 0x3FEA070}
LEAF_CALLBACKS = {0x70: 0x1C9EFBC, 0x78: 0x1C4E814, 0x80: 0x1CC12F8, 0x88: 0x1CD5F18, 0xA8: 0x1C4E734}
ROW_STRIDE = 0x80
ROWS = [  # (row id, text id, help id, value)
    (3273, 0x021C6E1A, 0x021C6E0F, 0),
    (3274, 0x021C6E1C, 0x021C6E18, 1),
    (3275, 0x021C6E1B, 0x021C6E09, 2),
]
SETTING = 0x815


@pytest.fixture(scope="module")
def appfw():
    data = APPFW.read_bytes()
    phoff, = struct.unpack_from("<Q", data, 0x20)
    phnum, = struct.unpack_from("<H", data, 0x38)
    phdrs = [struct.unpack_from("<IIQQQQQQ", data, phoff + i * 56) for i in range(phnum)]
    loads = [p for p in phdrs if p[0] == PT_LOAD]

    def offset(va):
        for _, _, off, vaddr, _, filesz, _, _ in loads:
            if vaddr <= va < vaddr + filesz:
                return va - vaddr + off
        raise AssertionError(f"{va:#x} is in no PT_LOAD")

    dynamic = next(p for p in phdrs if p[0] == PT_DYNAMIC)
    tags, at = {}, dynamic[2]
    while True:
        tag, value = struct.unpack_from("<qQ", data, at)
        at += 16
        if tag == 0:
            break
        tags.setdefault(tag, value)
    rela = offset(tags[DT_RELA])
    relocs = {}
    for i in range(tags[DT_RELASZ] // 24):
        r_offset, r_info, addend = struct.unpack_from("<QQq", data, rela + i * 24)
        relocs[r_offset] = (r_info & 0xFFFFFFFF, addend)
    return data, phdrs, offset, relocs


@needs_appfw
@needs_dsqmenu
def test_every_dsqmenu_v7_site_holds_its_old_bytes_in_stock_602(appfw):
    data, _, offset, _ = appfw
    patches = json.loads(DSQMENU.read_text())["patches"]
    assert len(patches) == 40
    for p in patches:
        va, old = int(p["va"], 16), bytes.fromhex(p["old"])
        at = offset(va)  # VA == file offset in the first PT_LOAD; the leaf's three sites are in RELRO (+0x10000)
        assert int(p["file_off"], 16) == at, p["note"]
        assert data[at:at + len(old)] == old, p["note"]
    assert not any(p["code"] for p in patches)  # data only: no instruction is patched


@needs_appfw
def test_the_de_squeeze_leaf_has_three_rows_of_one_setting(appfw):
    data, _, offset, _ = appfw
    at = offset(LEAF)
    assert struct.unpack_from("<I", data, at + 0x54)[0] == len(ROWS)
    assert struct.unpack_from("<II", data, at + 0x60) == (0xFFFFFFFF, SETTING)
    first = LEAF_ROWS[0x58]
    for i, (row_id, text, help_id, value) in enumerate(ROWS):
        row = first + i * ROW_STRIDE
        assert struct.unpack_from("<I", data, row)[0] == row_id
        assert struct.unpack_from("<I", data, row + 0x08)[0] == text
        assert struct.unpack_from("<I", data, row + 0x10)[0] == help_id
        assert struct.unpack_from("<III", data, row + 0x30) == (0, value, SETTING)


@needs_appfw
def test_the_leaf_callbacks_are_relocated_pointers_a_module_can_swap(appfw):
    """menu.so would swap +0x78/+0x80/+0x88 in RAM with memory_patch: old = load base + addend, checked first."""
    data, phdrs, offset, relocs = appfw
    relro = next(p for p in phdrs if p[0] == PT_GNU_RELRO)
    rw = next(p for p in phdrs if p[0] == PT_LOAD and p[3] == relro[3])
    assert rw[1] & 2  # PF_W: pilot_memory_patch maps it writable and back
    assert relro[3] <= LEAF and LEAF + 0xB0 <= relro[3] + relro[6]  # inside RELRO: read-only after start-up
    code = next(p for p in phdrs if p[0] == PT_LOAD and p[3] == 0)
    for field, addend in {**LEAF_ROWS, **LEAF_CALLBACKS}.items():
        assert relocs[LEAF + field] == (R_AARCH64_RELATIVE, addend), hex(field)
        assert struct.unpack_from("<Q", data, offset(LEAF + field))[0] == addend
        if field in LEAF_CALLBACKS:
            assert addend < code[5] and code[1] & 1  # code in the first PT_LOAD (R-X)


# --- Step 1: the kit's English labels are runtime text records made by a guarded call into libObj.so ---------------
#
# The kit's helper (libJit_level37_dsqmenu_v7.so, read here, never run) carries a code block (magic "DSQ7" at file
# 0x1408). Lazily, from the leaf's callbacks, the block resolves the exported ux::resmgr::ResourceManager::
# sys_getInstance with dlsym, requires its 7 instructions, takes MAKE_TEXT = sys_getInstance - 0x50a70 and requires
# its 8 instructions, reads the instance pointer at sys_getInstance + 0x1606fc, then per label calls
# MAKE_TEXT(*(instance + 0x20), label, out16) -> a text id whose top byte is 0x01, and writes that id to the row's
# text (+0x8) and help (+0x10). Both functions are in stock 6.02's libObj.so (not appFw.so).

LIBOBJ = APPFW.with_name("libObj.so")
LIBOBJ_SHA256 = "0d4957f95e73b3ab643ef584c53f37de71098d3e353de15d3088651710ca2ba6"
HELPER = Path(os.environ.get(
    "CL_DSQMENU_HELPER",
    WORKSPACE / "a7iv-open-gate-test/windows/tools/camera_tests/CT6_memory_read_check/helper/libJit_level37_dsqmenu_v7.so"))
HELPER_SHA256 = "9039edd9c097095c0af505e417f7e3340f523f112f761e35d767a0c94d7f7367"  # the kit's DSQ_MENU pin
needs_libobj = pytest.mark.skipif(not LIBOBJ.is_file(), reason=f"unpacked stock libObj.so is not at {LIBOBJ}")
needs_helper = pytest.mark.skipif(not HELPER.is_file(), reason=f"the kit's dsqmenu_v7 helper is not at {HELPER}")

GET_INSTANCE = "_ZN2ux6resmgr15ResourceManager15sys_getInstanceEv"
GET_INSTANCE_VA = 0x170A5C
# adrp x0, #0x2d1000; ldr x0, [x0, #0x158]; cmp x0, #0; adrp x0, #0x2d1000; add x0, x0, #0x160; csel x0, x0, xzr, ne; ret
GET_INSTANCE_WORDS = bytes.fromhex("000b00b000ac40f91f0000f1000b00b00080059100109f9ac0035fd6")
MAKE_TEXT_DELTA = 0x50A70                       # MAKE_TEXT = sys_getInstance - this
MAKE_TEXT_VA = GET_INSTANCE_VA - MAKE_TEXT_DELTA  # 0x11ffec, not exported
# stp x29, x30, [sp, #-0x50]!; mov x29, sp; stp x19, x20, [sp, #0x10]; mov x20, x0; mov x0, x1;
# stp x21, x22, [sp, #0x20]; mov x21, x1; mov x22, x2
MAKE_TEXT_WORDS = bytes.fromhex("fd7bbba9fd030091f35301a9f40300aae00301aaf55b02a9f50301aaf60302aa")
INSTANCE_DELTA = 0x1606FC                       # the instance pointer: sys_getInstance + this (0x2d1158)


def _elf_reader(data):
    phoff, = struct.unpack_from("<Q", data, 0x20)
    phnum, = struct.unpack_from("<H", data, 0x38)
    loads = [p for p in (struct.unpack_from("<IIQQQQQQ", data, phoff + i * 56) for i in range(phnum)) if p[0] == PT_LOAD]

    def read(va, n):
        for _, flags, off, vaddr, _, filesz, _, _ in loads:
            if vaddr <= va < vaddr + filesz:
                return data[va - vaddr + off:va - vaddr + off + n], flags
        raise AssertionError(f"{va:#x} is in no PT_LOAD")
    return read


@needs_libobj
def test_the_text_maker_and_its_guard_are_stock_602_libobj():
    import hashlib
    import io

    from elftools.elf.elffile import ELFFile
    data = LIBOBJ.read_bytes()
    assert hashlib.sha256(data).hexdigest() == LIBOBJ_SHA256
    exported = {s.name: s for s in ELFFile(io.BytesIO(data)).get_section_by_name(".dynsym").iter_symbols()}
    assert exported[GET_INSTANCE]["st_value"] == GET_INSTANCE_VA and exported[GET_INSTANCE]["st_shndx"] != "SHN_UNDEF"
    read = _elf_reader(data)
    words, flags = read(GET_INSTANCE_VA, len(GET_INSTANCE_WORDS))
    assert words == GET_INSTANCE_WORDS and flags & 1
    words, flags = read(MAKE_TEXT_VA, len(MAKE_TEXT_WORDS))
    assert words == MAKE_TEXT_WORDS and flags & 1
    # sys_getInstance's adrp/ldr reads the pointer at 0x2d1158, the address the kit's block reads directly.
    assert GET_INSTANCE_VA + INSTANCE_DELTA == 0x2D1000 + 0x158


@needs_helper
def test_the_kit_block_makes_its_labels_with_that_call():
    """Pins the reading above to the kit's own bytes, so a later kit change that moves the call is caught."""
    import hashlib
    data = HELPER.read_bytes()
    assert hashlib.sha256(data).hexdigest() == HELPER_SHA256
    assert data[0x1408:0x140C] == b"DSQ7"                         # the block's magic, "DSQ7"
    block = 0x1408                                                   # the block's page base: its strings sit at +0xadc..
    assert data[block + 0xADC:].split(b"\0", 1)[0].decode() == GET_INSTANCE
    assert data[block + 0xB20:block + 0xB20 + 0x1C] == GET_INSTANCE_WORDS
    assert data[0x23DC:0x23DC + 0x20] == MAKE_TEXT_WORDS
    words = {0x19E8: "094041d1",   # sub x9, x0, #0x50, lsl #12
             0x19F0: "38c129d1",   # sub x24, x9, #0xa70            -> MAKE_TEXT = sys_getInstance - 0x50a70
             0x1A18: "88df8052",   # mov w8, #0x6fc
             0x1A1C: "c802a072",   # movk w8, #0x16, lsl #16
             0x1A20: "086868f8",   # ldr x8, [x0, x8]               -> instance pointer at sys_getInstance + 0x1606fc
             0x1A28: "131140f9",   # ldr x19, [x8, #0x20]           -> MAKE_TEXT's first argument
             0x1AC4: "00033fd6",   # blr x24                        -> MAKE_TEXT(x19, label, out16)
             0x1ACC: "1f050071"}   # cmp w8, #1 (after lsr w8, w0, #24): the id's top byte is 0x01
    for at, word in words.items():
        assert data[at:at + 4].hex() == word, hex(at)
    # Its label table: (row VA, stock text id, stock help id, 12-byte label); the first is row 3275 of our leaf.
    row, text, help_id = struct.unpack_from("<III", data, block + 0xB3C)
    assert (row, text, help_id) == (LEAF_ROWS[0x58] + 2 * ROW_STRIDE, ROWS[2][1], ROWS[2][2])
    assert data[block + 0xB48:block + 0xB54].rstrip(b"\0") == b"2.25:1"


# --- Step 2: the leaf's title, help and callback contract on stock 6.02 (beta's og_menu.c contract) ----------------

LEAF_TITLE, LEAF_HELP = 0x021C6E17, 0x021C6E16   # leaf +0x0 and +0xc
STOCK_CALLBACK_WORDS = {
    # getter () -> u32: no argument read before the call that returns the value's address; returns ldr w20, [x0]
    0x1C4E814: "fd7bbda9fd030091f35301a9b3a30091e00313aa",
    # setter (u32 raw): mov w19, w0 at +0x14, then stores it as setting 0x815 (mov w1, #0x815)
    0x1CC12F8: "fd7bb9a9fd030091f55b02a9b5030191f35301a9f303002a",
    # commit (u32 alias): x0 untouched until bl 0x1c18368, whose mov w1, w0 takes the alias (row id)
    0x1CD5F18: "fd7bbda9fd030091f35301a9b3a30091",
}


@needs_appfw
def test_the_leaf_title_help_and_callbacks_take_beta_s_contract(appfw):
    data, _, offset, _ = appfw
    at = offset(LEAF)
    assert struct.unpack_from("<I", data, at + 0x0)[0] == LEAF_TITLE
    assert struct.unpack_from("<I", data, at + 0xC)[0] == LEAF_HELP
    assert struct.unpack_from("<H", data, at + 0x52)[0] == 0           # column-19 flag off: hidden on stock A7 IV
    for i in range(len(ROWS)):
        assert struct.unpack_from("<H", data, offset(LEAF_ROWS[0x58] + i * ROW_STRIDE + 0x6A))[0] == 0
    for va, words in STOCK_CALLBACK_WORDS.items():
        assert data[offset(va):offset(va) + len(words) // 2].hex() == words, hex(va)
    # setter: the raw value goes to setting 0x815 (mov w1, #0x815 at +0x34); commit's alias lookup reads w0.
    assert data[offset(0x1CC132C):offset(0x1CC132C) + 4].hex() == "a1028152"
    assert data[offset(0x1C18384):offset(0x1C18384) + 4].hex() == "e103002a"   # mov w1, w0
