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


# --- Host simulation: dci.c over stock 6.02 bytes in fake memory (tests/native/dci_emu.c) --------------------------

import os
import shutil

EMU_SRC = ROOT / "tests/native/dci_emu.c"
CC = os.environ.get("CC") or shutil.which("cc") or shutil.which("clang")
BASE = 0x5500000000
WINDOWS = ((0x4007AF0, ROW), (0x4069270, 6 * ROW), (0x597BA50, LEAF))   # every record a site lives in
MODE_TXT = "X:/pilot/modules/open_gate/mode.txt"
OK = ("result=ok: XAVC S-I DCI 4K shown in File Format, with 30p, 25p, 24p (29.97p, 23.98p) in its Rec Frame Rate; "
      "Sony's own checks still decide what is available")


@pytest.fixture(scope="module")
def emu(tmp_path_factory):
    if not CC:
        pytest.skip("no C compiler")
    out = tmp_path_factory.mktemp("dci_emu") / "emu"
    done = subprocess.run([CC, "-std=c11", "-O1", "-g", "-Wall", "-Wextra", "-Werror", "-fsanitize=address,undefined",
                           "-fno-sanitize-recover=all", "-I", str(ROOT / "native/card-loader"), "-I", str(MODULE_DIR),
                           str(EMU_SRC), "-o", str(out)], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    return out


@pytest.fixture(scope="module")
def seeds(stock):
    """The records as the running camera holds them (relocated pointers = load base + addend), from stock 6.02."""
    appfw, v013 = stock
    elf = _Elf(appfw)
    relocs = elf.relocations()
    lines = []
    for va, n in WINDOWS:
        data = bytearray(elf.read(va, n))
        for at in range(va, va + n - 7):
            if at in relocs and relocs[at][0] == 1027:
                struct.pack_into("<Q", data, at - va, BASE + relocs[at][1])
        lines.append(f"appfw {va:#x} {data.hex()}")
    return lines, sites(appfw, v013)


def _run(emu, lines, commands):
    done = subprocess.run([str(emu)], input="\n".join([*lines, *commands]) + "\n", capture_output=True, text=True,
                          timeout=60)
    assert done.returncode == 0, done.stdout[-3000:] + done.stderr[-3000:]
    out = {"log": [], "order": [], "patches": [], "diffs": {}, "fuse": []}
    for line in done.stdout.splitlines():
        kind, _, rest = line.partition(" ")
        if kind == "log":
            out["log"].append(rest)
        elif kind == "fuse":
            out["fuse"].append(rest)
            out["order"].append(rest)
        elif kind == "p":
            va, old, new = rest.split()
            out["patches"].append((int(va, 16), old, new))
            out["order"].append("p")
        elif kind == "d":
            va, byte = rest.split()
            out["diffs"][int(va, 16)] = int(byte, 16)
        elif kind == "FAIL":
            pytest.fail(line)
    return out


def test_emu_init_writes_exactly_the_flags_in_order_inside_the_fuse(emu, seeds):
    """Check 3: over stock 6.02 bytes, every flag 0 -> 1 in alpha-dci's order, the fuse armed before the first write
    and cleared after the last, and no other byte changed."""
    lines, found = seeds
    out = _run(emu, lines, ["init"])
    assert out["log"] == [OK]
    assert out["patches"] == [(s.va, "0000", "0100") for s in found]
    assert out["order"] == ["armed", *["p"] * len(found), "clear"]
    assert out["diffs"] == {s.va: 1 for s in found}


def _refused(out, why):
    assert len(out["log"]) == 1 and out["log"][0].startswith("result=refused: " + why), out["log"]
    assert out["patches"] == [] and out["diffs"] == {} and out["fuse"] == []


@pytest.mark.parametrize("which", ["first record's head", "a middle flag", "the leaf's title"])
def test_emu_one_foreign_byte_means_zero_patches(emu, seeds, which):
    lines, found = seeds
    va = {"first record's head": found[0].record + 8, "a middle flag": found[3].va,
          "the leaf's title": found[-1].record}[which]
    window = next(i for i, (lo, n) in enumerate(WINDOWS) if lo <= va < lo + n)
    lo, hexdata = lines[window].split()[1:]
    data = bytearray.fromhex(hexdata)
    data[va - int(lo, 16)] ^= 0x04
    tampered = [*lines[:window], f"appfw {lo} {data.hex()}", *lines[window + 1:]]
    reported = va if which == "a middle flag" else next(s.record for s in found if s.record <= va < s.record + HEAD)
    _refused(_run(emu, tampered, ["init"]), f"appFw.so {reported:#x} does not hold its stock 6.02 bytes")


def test_emu_an_armed_fuse_at_start_means_nothing_runs(emu, seeds):
    _refused(_run(emu, seeds[0], ["fuse armed", "init"]), "the last change didn't finish (fuse armed); delete "
                                                           "pilot/modules/dci/fuse to retry")


@pytest.mark.parametrize("text,mode", [("4k", "4k"), (" 5.7k\\r\\n", "5.7k"), ("4k" + " " * 12 + "\\n", "4k"),
                                       ("5.7k" + " " * 10 + "\\n", "5.7k")])
def test_emu_open_gate_on_means_zero_patches(emu, seeds, text, mode):
    """mode.txt as open gate reads it, including menu.so's 15-byte padded values."""
    _refused(_run(emu, seeds[0], [f"file {MODE_TXT} {text}", "init"]),
             f"open gate is on (open_gate/mode.txt reads {mode}) and rewrites the 4K presets; DCI stays hidden; "
             "nothing written")


@pytest.mark.parametrize("text", [None, "off", "off" + " " * 11 + "\\n", "4K", "garbage", "5.7kx",
                                  "4k" + " " * 13 + "\\n"])
def test_emu_open_gate_off_lets_dci_through(emu, seeds, text):
    """Absent, off, anything else, or over 15 bytes (open gate's read fails, so it is off): the flags are set."""
    start = [] if text is None else [f"file {MODE_TXT} {text}"]
    out = _run(emu, seeds[0], [*start, "init"])
    assert out["log"] == [OK] and len(out["patches"]) == len(seeds[1])


@pytest.mark.parametrize("name", ["Fsys_Open", "pf2_inerrnum"])
def test_emu_no_way_to_read_mode_txt_means_zero_patches(emu, seeds, name):
    _refused(_run(emu, seeds[0], [f"nosym {name}", "init"]),
             f"{name} is not exported, so open gate's mode.txt can't be read; nothing written")


def test_emu_a_failed_write_puts_back_what_was_written(emu, seeds):
    lines, found = seeds
    out = _run(emu, lines, ["failpatch 4", "init"])
    written = [(s.va, "0000", "0100") for s in found[:3]]
    assert out["patches"] == [*written, *((va, new, old) for va, old, new in reversed(written))]
    assert out["log"] == [f"result=failed: the write at appFw.so {found[3].va:#x} failed; the flags written are put back"]
    assert out["diffs"] == {} and out["order"][0] == "armed" and out["order"][-1] == "clear"
