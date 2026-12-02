"""The DCI card module (plans/card-loader.md, milestone M4): its generated header against stock 6.02's appFw.so and the
v0.1.3 appFw.so alpha-dci edited.

Needs the unpacked stock 6.02 and v0.1.3 trees (workspace layout, as tests/test_menu_module.py).
"""
import json
import re
import struct
import subprocess
from pathlib import Path

import pytest

from a7m4.common import ToolError
from a7m4.dci_module import (ALPHA_DCI, HEAD, HEADER, LEAF, LEAF_FLAG, MODULE_DIR, NEW, OLD, ROW, ROW_FLAG, header,
                             locate, sites)
from a7m4.menu_module import _Elf

ROOT = Path(__file__).resolve().parents[1]
WORKSPACE = ROOT.parent
LIB = "firmware.tar_unpacked/0700_part_image/dev/nflasha15_unpacked/lib/appFw.so"
APPFW, V013 = WORKSPACE / "unpacked/BODYDATA-6.02" / LIB, WORKSPACE / "unpacked/BODYDATA-custom-v0.1.3" / LIB
FILE_FORMAT_LEAF = 0x594DF48


@pytest.fixture(scope="module")
def stock():
    if not (APPFW.is_file() and V013.is_file()):
        pytest.skip("needs stock 6.02's and v0.1.3's appFw.so")
    return APPFW.read_bytes(), V013.read_bytes()


def test_committed_header_regenerates_from_stock_602_and_v013(stock):
    assert (MODULE_DIR / HEADER).read_text("utf-8") == header(*stock), "stale: rerun a7m4/dci_module.py"


def test_each_site_is_the_stock_602_copy_of_the_record_alpha_dci_edited(stock):
    """Check 2: each v0.1.3 record alpha-dci edited occurs once in stock 6.02, byte for byte, and the site is that
    record's A7 IV flag, off on stock 6.02."""
    appfw, v013 = stock
    s, v = _Elf(appfw), _Elf(v013)
    found = sites(appfw, v013)
    assert [x.edit for x in found] == list(ALPHA_DCI)
    for site in found:
        edit = site.edit
        assert s.read(site.record, edit.size) == v.read(edit.v013_va, edit.size)          # same record, by content
        assert struct.unpack("<I", s.read(site.record, 4))[0] == edit.key
        assert site.va == site.record + edit.field and site.head == s.read(site.record, HEAD)
        assert s.read(site.va, 2) == v.read(edit.v013_va + edit.field, 2) == OLD and site.new == NEW
    # The records keep their v0.1.3 addresses (alpha-dci's custom firmware moved none of these tables).
    assert locate(appfw, v013) == tuple(e.v013_va for e in ALPHA_DCI)


def test_the_edits_are_alpha_dci_s_flag_edits():
    """ALPHA_DCI is alpha-dci's "menu_edits" (at 8272796, unchanged to the branch's tip) minus the DCI row's +0x30
    availability index, which the module leaves to Sony."""
    done = subprocess.run(["git", "-C", str(ROOT), "show", "8272796:native/open-gate/layout.json"], capture_output=True)
    if done.returncode:
        pytest.skip("alpha-dci's commit 8272796 is not in this clone")
    edits = json.loads(done.stdout)["menu_edits"]["edits"]
    flags = [(int(e["va"], 16), e.get("alias", int(e.get("title", "0"), 16)), int(e["at"], 16), int(e["old"], 16),
              int(e["new"], 16)) for e in edits if int(e["at"], 16) in (ROW_FLAG, LEAF_FLAG)]
    assert flags == [(e.v013_va, e.key, e.field, 0, 1) for e in ALPHA_DCI]
    assert [(int(e["va"], 16), int(e["at"], 16)) for e in edits if (int(e["va"], 16), int(e["at"], 16)) not in
            {(x.v013_va, x.field) for x in ALPHA_DCI}] == [(0x4007AF0, 0x30)]


def test_the_sites_are_the_a7iv_flags_sony_s_checks_read(stock):
    """Rows: +0x44 + 2 x 19, the 60p, 50p, 59.94p and 24.00p rows stay hidden; leaf: +0x2c + 2 x 19. File Format's own
    leaf already has its flag on, so its item needs no change."""
    appfw, v013 = stock
    s = _Elf(appfw)
    assert (ROW_FLAG, LEAF_FLAG) == (0x44 + 2 * 19, 0x2C + 2 * 19)
    assert [x.edit.key for x in sites(appfw, v013) if x.edit.size == ROW] == [141, 202, 203, 204, 206, 207]
    rates = 0x4069170
    assert [struct.unpack("<I", s.read(rates + ROW * i, 4))[0] for i in range(10)] == list(range(200, 210))
    assert all(s.read(rates + ROW * i + ROW_FLAG, 2) == OLD for i in (0, 1, 5, 8))
    assert s.read(FILE_FORMAT_LEAF + LEAF_FLAG, 2) == NEW
    assert [x.edit.size for x in sites(appfw, v013)] == [ROW] * 6 + [LEAF]


def test_the_sites_are_not_menu_so_s():
    """dci.so and menu.so both write appFw.so; no byte is both's."""
    menu = (ROOT / "native/card-loader/modules/menu/menu_module.h").read_text("utf-8")
    dci = (MODULE_DIR / HEADER).read_text("utf-8")
    taken = {int(va, 16) + i for va, n in re.findall(r"\{(0x[0-9a-f]+)u, (\d), \d, \d,", menu) for i in range(int(n))}
    ours = {int(va, 16) + i for va in re.findall(r"^    \{(0x[0-9a-f]+)u, 0x", dci, re.M) for i in range(2)}
    assert len(ours) == 2 * len(ALPHA_DCI) and not taken & ours


def test_the_header_s_table_is_the_generated_sites(stock):
    """Parse the C table back (guards the C rendering): VA, record, head and old bytes, in order."""
    text = (MODULE_DIR / HEADER).read_text("utf-8")
    parsed = [(int(va, 16), int(rec, 16), bytes(int(b, 16) for b in head.split(", ")),
               bytes(int(b, 16) for b in old.split(", ")), bytes(int(b, 16) for b in new.split(", ")))
              for va, rec, head, old, new in
              re.findall(r"\{(0x[0-9a-f]+)u, (0x[0-9a-f]+)u, \{([^}]*)\}, \{([^}]*)\}, \{([^}]*)\}\}", text)]
    assert parsed == [(s.va, s.record, s.head, s.old, s.new) for s in sites(*stock)]


def test_another_appfw_is_refused(stock):
    appfw, v013 = stock
    for changed in ((appfw[:-1] + bytes([appfw[-1] ^ 1]), v013), (appfw, v013[:-1] + bytes([v013[-1] ^ 1]))):
        with pytest.raises(ToolError) as error:
            sites(*changed)
        assert error.value.code == "DCI_INPUT"
