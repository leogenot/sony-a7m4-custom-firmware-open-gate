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
