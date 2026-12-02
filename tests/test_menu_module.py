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


def test_dladdr_s_offset_is_the_libobj_va(stock):
    """menu.c checks sys_getInstance's address as (address - dladdr's dli_fbase); that is the VA only when libObj.so's
    first PT_LOAD maps file offset 0 at VA 0."""
    from a7m4.menu_module import _Elf
    first = next(p for p in _Elf(stock[1]).phdrs if p[0] == 1)
    assert (first[2], first[3]) == (0, 0) and first[1] & 1          # offset 0 at VA 0, executable


# --- Host simulation: menu.c over stock 6.02 bytes in fake memory (tests/native/menu_emu.c) ------------------------

import shutil
import subprocess

from a7m4.menu_module import INSTANCE_DELTA, OPTIONS, _Elf

EMU_SRC = ROOT / "tests/native/menu_emu.c"
CC = os.environ.get("CC") or shutil.which("cc") or shutil.which("clang")
BASE = 0x5500000000
WINDOWS = ((ROWS, OPTIONS * 0x80), (LEAF, 0xB0))     # the rows and the leaf: every site lives in one of these
MODE_TXT = "X:/pilot/modules/open_gate/mode.txt"


@pytest.fixture(scope="module")
def emu(tmp_path_factory):
    if not CC:
        pytest.skip("no C compiler")
    out = tmp_path_factory.mktemp("menu_emu") / "emu"
    done = subprocess.run([CC, "-std=c11", "-O1", "-g", "-Wall", "-Wextra", "-Werror", "-fsanitize=address,undefined",
                           "-fno-sanitize-recover=all", "-I", str(ROOT / "native/card-loader"), "-I", str(MODULE_DIR),
                           str(EMU_SRC), "-o", str(out)], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    return out


@pytest.fixture(scope="module")
def seeds(stock):
    """The appFw windows as the running camera holds them (relocated pointers = load base + addend), and libObj.so's
    two guarded ranges, both from stock 6.02's files."""
    appfw, libobj, design = stock
    elf = _Elf(appfw)
    relocs = elf.relocations()
    lines = []
    for va, n in WINDOWS:
        data = bytearray(elf.read(va, n))
        for at in range(va, va + n - 7):
            if at in relocs and relocs[at][0] == 1027:
                struct.pack_into("<Q", data, at - va, BASE + relocs[at][1])
        lines.append(f"appfw {va:#x} {data.hex()}")
    lob = _Elf(libobj)
    for va, n in ((GET_INSTANCE_VA, len(GET_INSTANCE_WORDS)), (GET_INSTANCE_VA - MAKE_TEXT_DELTA, len(MAKE_TEXT_WORDS))):
        lines.append(f"lobj {va:#x} {lob.read(va, n).hex()}")
    init, label = sites(appfw, design)
    return lines, init, label


def _run(emu, seeds, commands):
    lines = seeds[0]
    done = subprocess.run([str(emu)], input="\n".join([*lines, *commands]) + "\n", capture_output=True, text=True,
                          timeout=60)
    assert done.returncode == 0, done.stdout[-3000:] + done.stderr[-3000:]
    out = {"log": [], "order": [], "patches": [], "texts": [], "got": [], "diffs": {}, "files": {}, "fuse": []}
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
        elif kind == "t":
            out["texts"].append(rest.split(" ", 1)[1])
        elif kind == "got":
            out["got"].append(int(rest))
        elif kind == "stock":
            out["got"].append("stock")
        elif kind == "d":
            va, byte = rest.split()
            out["diffs"][int(va, 16)] = int(byte, 16)
        elif kind == "file":
            path, _, data = rest.partition(" ")
            out["files"][path] = bytes.fromhex(data)
        elif kind == "FAIL":
            pytest.fail(line)
    return out


def _expected_init(init):
    names = ("getter", "setter", "commit")
    return [(s.va, s.old.hex(), s.new.hex()) if s.kind == KIND_BYTES else
            (s.va, struct.pack("<Q", BASE + struct.unpack("<Q", s.old)[0]).hex(), names[s.index]) for s in init]


def test_emu_init_writes_exactly_the_init_batch_in_order_inside_the_fuse(emu, seeds):
    out = _run(emu, seeds, ["init"])
    assert out["log"][-1] == ("result=ok mode=off: Open Gate is in MENU > Display Option; "
                              "English texts when it is first shown")
    assert out["patches"] == _expected_init(seeds[1])
    assert out["order"] == ["armed", *["p"] * len(seeds[1]), "clear"]      # armed before the first, clear after the last
    assert out["texts"] == []                                                # texts wait for the menu's own thread
    assert set(out["diffs"]) <= {s.va + i for s in seeds[1] for i in range(len(s.old))}


def test_emu_the_first_get_makes_the_english_texts_and_swaps_them_in(emu, seeds):
    _, init, label = seeds
    out = _run(emu, seeds, ["init", "get", "get"])
    assert out["texts"] == list(TEXTS)                                       # made once, in order
    ids = {i: 0x01000101 + i for i in range(len(TEXTS))}
    assert out["patches"][len(init):] == [(s.va, s.old.hex(), struct.pack("<I", ids[s.index]).hex()) for s in label]
    assert out["order"] == ["armed", *["p"] * len(init), "clear", "armed", *["p"] * len(label), "clear"]
    assert out["log"][-1] == "labels=ok: Open Gate / Off / 4K 3:2 / 5.7K 3:2"
    assert out["got"] == [0, 0]


@pytest.mark.parametrize("text,value", [(None, 0), ("4k", 1), ("5.7k\\r\\n", 2), (" 4k ", 1), ("off", 0),
                                        ("4K", 0), ("garbage", 0), ("5.7kx", 0), ("5.7k5.7k5.7k5.7k", 0)])
def test_emu_the_getter_shows_mode_txt_off_when_absent_or_garbage(emu, seeds, text, value):
    start = [] if text is None else [f"file {MODE_TXT} {text}"]
    out = _run(emu, seeds, [*start, "init", "get"])
    assert out["got"] == [value]
    assert out["log"][0].startswith(f"result=ok mode={('off', '4k', '5.7k')[value]}:")


def test_emu_setter_stages_and_commit_writes_the_strings_open_gate_parses(emu, seeds):
    out = _run(emu, seeds, ["init", "get", "set 2", "get"])
    assert out["got"] == [0, 2] and MODE_TXT not in out["files"]             # browsing writes nothing
    for alias, text in ((3275, b"5.7k".ljust(14) + b"\n"), (3274, b"4k".ljust(14) + b"\n"), (3273, b"off".ljust(14) + b"\n")):
        value, start = alias - ALIAS_BASE, "off" if alias == 3275 else "5.7k"
        out = _run(emu, seeds, [f"file {MODE_TXT} {start}", "init", "get", f"set {value}", f"commit {alias}", "get"])
        assert out["files"][MODE_TXT] == text            # same length every time, so no old tail survives
        assert out["got"] == [0 if start == "off" else 2, value]
        assert out["log"][-1] == f"mode={text.strip().decode()} written to open_gate/mode.txt; applies at the next start"
    out = _run(emu, seeds, ["init", "commit 3276", "get"])                     # not a row of this item
    assert MODE_TXT not in out["files"] and out["got"] == [0]
    assert out["log"][-2] == "commit ignored: 3276 is not one of this item's rows"


def _refused(out, why):
    assert out["log"][-1].startswith("result=refused: " + why), out["log"]
    assert out["log"][-1].endswith("nothing written") or "fuse armed" in why
    assert out["patches"] == [] and out["diffs"] == {} and out["fuse"] == [] and out["texts"] == []
    assert out["got"] == ["stock"]                                           # the menu still calls Sony's getter


@pytest.mark.parametrize("which", ["first init", "last init", "last label"])
def test_emu_one_foreign_site_byte_means_zero_patches(emu, seeds, which):
    lines, init, label = seeds
    site = {"first init": init[0], "last init": init[-1], "last label": label[-1]}[which]
    window = next(i for i, (va, n) in enumerate(WINDOWS) if va <= site.va < va + n)
    va, hexdata = lines[window].split()[1:]
    data = bytearray.fromhex(hexdata)
    data[site.va - int(va, 16)] ^= 0x04
    tampered = [*lines[:window], f"appfw {va} {data.hex()}", *lines[window + 1:]]
    out = _run(emu, (tampered, init, label), ["init", "get"])
    _refused(out, f"appFw.so {site.va:#x} does not hold its stock 6.02 bytes")


def test_emu_an_armed_fuse_at_start_means_nothing_runs(emu, seeds):
    _refused(_run(emu, seeds, ["fuse armed", "init", "get"]), "the last change didn't finish (fuse armed)")


@pytest.mark.parametrize("change,why", [
    (["nosym"], "libObj.so's ResourceManager::sys_getInstance is not exported"),
    ([f"lobj {GET_INSTANCE_VA + 4:#x} 01"], "sys_getInstance is not stock 6.02's"),
    ([f"lobj {GET_INSTANCE_VA - MAKE_TEXT_DELTA + 31:#x} ab"], "the text maker is not stock 6.02's")])
def test_emu_a_failed_text_maker_guard_refuses_the_whole_module(emu, seeds, change, why):
    _refused(_run(emu, seeds, [*change, "init", "get"]), why)


def test_emu_texts_wait_for_the_resource_manager_then_apply(emu, seeds):
    _, init, label = seeds
    out = _run(emu, seeds, ["instance 3", "init", "get", "get", "get", "get"])
    assert out["got"] == [0, 0, 0, 0]
    assert [line for line in out["log"] if line.startswith("labels")] == [
        "labels waiting: the ResourceManager is not up yet; Sony's texts until the item is shown again",
        "labels=ok: Open Gate / Off / 4K 3:2 / 5.7K 3:2"]                      # logged once while waiting
    assert len(out["patches"]) == len(init) + len(label) and out["texts"] == list(TEXTS)


def test_emu_a_longer_hand_written_mode_txt_leaves_no_tail_without_truncation(emu, seeds):
    """The fake card doesn't truncate on create (worst case): picking 4K over a 6-byte file open gate reads as 5.7k must
    still read back as 4k, as open_gate.c parses it (first 15 bytes, blanks trimmed)."""
    out = _run(emu, seeds, [f"file {MODE_TXT} \\r\\r5.7k", "init", "get", "set 1", "commit 3274"])
    written = out["files"][MODE_TXT]
    assert len(written) == 15 and written.decode().strip() == "4k"


def test_emu_a_mode_txt_over_15_bytes_is_reported_not_claimed(emu, seeds):
    """Without truncation a hand-written 20-byte file stays over open gate's 15-byte read limit, so open gate would read
    it as off: the commit must say so instead of claiming the mode applies."""
    out = _run(emu, seeds, [f"file {MODE_TXT} 5.7k_______________x", "init", "get", "set 1", "commit 3274", "get"])
    assert len(out["files"][MODE_TXT]) == 20 and out["got"] == [0, 0]
    assert out["log"][-1].startswith("mode=4k written, but open_gate/mode.txt reads back as off: it is over 15 bytes")


def test_emu_a_text_maker_that_returns_no_id_leaves_sony_s_texts(emu, seeds):
    _, init, _ = seeds
    out = _run(emu, seeds, ["maketext fail", "init", "get", "get", "set 1", "commit 3274"])
    assert out["patches"] == _expected_init(init) and out["texts"] == []
    assert out["log"][1] == "labels waiting: the text maker returned no text id; Sony's texts until the item is shown again"
    assert out["files"][MODE_TXT] == b"4k".ljust(14) + b"\n"                # the row still works


def test_emu_a_failed_write_puts_back_what_was_written(emu, seeds):
    _, init, _ = seeds
    out = _run(emu, seeds, ["failpatch 3", "init", "get"])
    written = _expected_init(init)[:2]
    assert out["patches"] == [*written, *((va, new, old) for va, old, new in reversed(written))]
    assert out["log"][-1] == f"result=failed: the write at appFw.so {init[2].va:#x} failed; the sites written are put back"
    assert out["diffs"] == {} and out["order"][0] == "armed" and out["order"][-1] == "clear"
    assert out["got"] == ["stock"]
