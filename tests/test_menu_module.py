"""The menu card module (plans/card-loader.md, milestone M3): its generated header against the kit's dsqmenu_v7 design
and stock 6.02's appFw.so and libObj.so.

Needs the unpacked stock 6.02 tree and the kit's design (workspace layout, as tests/test_module_menu_map.py); set
CL_DSQMENU to point at another dsqmenu_v7.json.
"""
import json
import os
import re
import struct
from pathlib import Path

import pytest

from a7m4.common import ToolError
from a7m4.menu_module import (ALIAS_BASE, APPFW_SHA256, CALLBACKS, GET_INSTANCE_VA, GET_INSTANCE_WORDS, HEADER, KIND_BYTES,
                              KIND_CALLBACK, KIND_TEXT, LEAF, MAKE_TEXT_DELTA, MAKE_TEXT_WORDS, MODULE_DIR, ROWS,
                              TEXTS, header, sites)

ROOT = Path(__file__).resolve().parents[1]
WORKSPACE = ROOT.parent
LIB = WORKSPACE / "unpacked/BODYDATA-6.02/firmware.tar_unpacked/0700_part_image/dev/nflasha15_unpacked/lib"
APPFW, LIBOBJ = LIB / "appFw.so", LIB / "libObj.so"
DSQMENU = Path(os.environ.get(
    "CL_DSQMENU", WORKSPACE / "a7iv-open-gate-test/windows/tools/modding/designs/dsqmenu_v7.json"))


@pytest.fixture(scope="module")
def stock():
    if not (APPFW.is_file() and LIBOBJ.is_file() and DSQMENU.is_file()):
        pytest.skip("needs stock 6.02 appFw.so and libObj.so and the kit's dsqmenu_v7 design")
    return APPFW.read_bytes(), LIBOBJ.read_bytes(), json.loads(DSQMENU.read_text("utf-8"))


def test_committed_header_regenerates_from_the_kit_and_stock_602(stock):
    assert (MODULE_DIR / HEADER).read_text("utf-8") == header(*stock), "stale: rerun a7m4/menu_module.py"


def test_the_sites_are_the_planned_ones_with_stock_602_old_bytes(stock):
    appfw, _, design = stock
    init, label = sites(appfw, design)
    rows = [ROWS + i * 0x80 for i in range(3)]
    # Init: shown first (the kit's +0x52 / +0x6a flags, 0 -> 1), then the three callbacks.
    assert [(s.va, s.kind, s.old, s.new) for s in init[:4]] == [
        (LEAF + 0x52, KIND_BYTES, b"\0\0", b"\1\0"), *((r + 0x6A, KIND_BYTES, b"\0\0", b"\1\0") for r in rows)]
    assert [(s.va, s.kind, s.index, struct.unpack("<Q", s.old)[0]) for s in init[4:]] == [
        (LEAF + field, KIND_CALLBACK, i, target) for i, (field, (_, target)) in enumerate(CALLBACKS.items())]
    # Labels: title, help, then each row's text and help; every old value is Sony's 0x021c6exx text id.
    assert [(s.va, s.index) for s in label] == [
        (LEAF, 0), (LEAF + 0xC, 1), (rows[0] + 8, 2), (rows[0] + 0x10, 1), (rows[1] + 8, 3), (rows[1] + 0x10, 1),
        (rows[2] + 8, 4), (rows[2] + 0x10, 1)]
    assert all(s.kind == KIND_TEXT and s.old[2:] == b"\x1c\x02" and s.old[1] == 0x6E for s in label)
    assert [TEXTS[s.index] for s in label if s.va in {r + 8 for r in rows}] == ["Off", "4K 3:2", "5.7K 3:2"]
    assert ALIAS_BASE == 3273


def test_the_header_s_patch_table_is_the_generated_sites(stock):
    """The C table carries each site's VA and old bytes; parse it back and compare (guards the C rendering)."""
    appfw, _, design = stock
    text = (MODULE_DIR / HEADER).read_text("utf-8")
    parsed = [(int(va, 16), int(n), bytes(int(b, 16) for b in old.split(", ")))
              for va, n, old in re.findall(r"\{(0x[0-9a-f]+)u, (\d), \d, \d, \{([^}]*)\}", text)]
    init, label = sites(appfw, design)
    assert parsed == [(s.va, len(s.old), s.old) for s in (*init, *label)]


def test_a_changed_stock_byte_or_a_kit_mismatch_is_refused(stock):
    appfw, libobj, design = stock
    tampered = json.loads(json.dumps(design))
    next(p for p in tampered["patches"] if int(p["va"], 16) == ROWS + 0x6A)["old"] = "0100"
    with pytest.raises(ToolError) as error:
        sites(appfw, tampered)
    assert error.value.code == "MENU_KIT"
    with pytest.raises(ToolError) as error:          # one byte of libObj.so's text maker changed
        changed = bytearray(libobj)
        at = libobj.find(MAKE_TEXT_WORDS)
        changed[at] ^= 1
        header(appfw, bytes(changed), design)
    assert error.value.code == "MENU_INPUT"


def test_the_guards_are_the_map_s(stock):
    """Same words and addresses tests/test_module_menu_map.py pins against the kit's own block."""
    from tests import test_module_menu_map as m
    assert (GET_INSTANCE_VA, GET_INSTANCE_WORDS, MAKE_TEXT_DELTA, MAKE_TEXT_WORDS) == (
        m.GET_INSTANCE_VA, m.GET_INSTANCE_WORDS, m.MAKE_TEXT_DELTA, m.MAKE_TEXT_WORDS)
    assert APPFW_SHA256 == json.loads((ROOT / "native/card-loader/layout.json").read_text())["appfw"]["input_sha256"]
