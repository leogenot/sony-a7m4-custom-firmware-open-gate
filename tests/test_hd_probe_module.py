"""The HD probe card module (plans/card-loader.md, milestone M6): the generated header against stock 6.02's
cpapp-b.bin, and hd_probe.so run on the host over fake coprocessor memory (tests/native/hd_probe_emu.c): Pilot's
cp_mem as the loader ships it (every call UNSUPPORTED) and CP RAM behind a fake libsencore DMA, as og_mem.c reads it.

Needs the unpacked stock 6.02 tree (workspace layout, as tests/test_cine_ei_module.py).
"""
import json
import os
import re
import shutil
import struct
import subprocess
from pathlib import Path

import pytest

from a7m4.common import ToolError
from a7m4.hd_probe_module import (
    CP_IMAGE_VA,
    HEADER,
    MODULE_DIR,
    READS,
    SIZE_CLASS3_OUTPUT,
    SIZE_TABLE,
    SIZE_TABLE_END,
    builders,
    guards,
    header,
)

ROOT = Path(__file__).resolve().parents[1]
WORKSPACE = ROOT.parent
CPAPP = WORKSPACE / "unpacked/BODYDATA-6.02/firmware.tar_unpacked/0700_part_image/dev/nflasha8_unpacked/cpapp-b.bin"
DESIGNS = WORKSPACE / "a7iv-open-gate-test/windows/tools/modding/designs"


@pytest.fixture(scope="module")
def stock():
    if not CPAPP.is_file():
        pytest.skip("needs stock 6.02's cpapp-b.bin")
    return CPAPP.read_bytes()


def test_committed_header_regenerates_from_stock_602(stock):
    assert (MODULE_DIR / HEADER).read_text("utf-8") == header(stock), "stale: rerun a7m4/hd_probe_module.py"


def test_the_guards_are_stock_code_inside_pilots_cp_read_range(stock):
    """Each guard is stock 6.02 bytes Pilot's cp_mem can read (code 0x128000..0x11d7fff, not the DACR window)."""
    gs = guards(stock)
    assert [g.va for g in gs] == [0x128000, 0x41DF3C, 0x4307B6]
    for g in gs:
        assert 0x128000 <= g.va and g.va + g.length <= 0x11D8000
        assert g.va + g.length <= 0xC12D68 or g.va >= 0xC12FC0
    # The two builders are Thumb-2 movw/movt pairs that build the size table's base and end.
    assert builders(stock, SIZE_TABLE)[0] == (0x41DF3C, 0x41DF48) and len(builders(stock, SIZE_TABLE)) == 83
    assert builders(stock, SIZE_TABLE_END)[0] == (0x4307B6, 0x4307BE) and len(builders(stock, SIZE_TABLE_END)) == 28


def test_the_reads_are_the_kits_level_8_and_15_state_beyond_the_loaded_image(stock):
    """Runtime RAM only (nothing to pin against the file), within one Pilot CP transfer each, and the size table
    covers the 4K entry the kit's outsz2560_v1 edits."""
    image_end = CP_IMAGE_VA + len(stock)
    assert [(r.va, r.length) for r in READS] == [(0x11D1194, 16), (0x11D11AC, 12), (0x145091C, 20),
                                                 (0x143C734, 0x174)]
    assert all(r.va >= image_end and r.length <= 4096 for r in READS)
    assert SIZE_TABLE <= SIZE_CLASS3_OUTPUT < SIZE_TABLE_END
    if DESIGNS.is_dir():
        site = json.loads((DESIGNS / "outsz2560_v1.json").read_text("utf-8"))["sites"][0]
        assert int(site["ram_address"], 16) == SIZE_CLASS3_OUTPUT and site["old"] == "000f7008"


def test_another_cpapp_is_refused(stock):
    with pytest.raises(ToolError) as error:
        guards(stock[:-1] + bytes([stock[-1] ^ 1]))
    assert error.value.code == "HD_PROBE_INPUT"


def test_the_reads_fit_the_dma_reader(stock):
    """Every guard and read lies in og_mem.c's CP window (og_config.h OG_CP_VA_MIN..OG_CP_VA_END) and its whole
    64-byte lines fit the 4 KB DMA buffer."""
    config = (ROOT / "native/card-loader/modules/open_gate/og_config.h").read_text("utf-8")
    lo, hi, buffer = (int(re.search(rf"#define {name} (0x[0-9a-f]+)u", config)[1], 16)
                      for name in ("OG_CP_VA_MIN", "OG_CP_VA_END", "OG_DMM_BYTES"))
    for va, length in [(g.va, g.length) for g in guards(stock)] + [(r.va, r.length) for r in READS]:
        assert lo <= va and va + length <= hi
        assert ((va + length + 63) & ~63) - (va & ~63) <= buffer


def test_the_probe_source_never_writes_camera_memory():
    """Read only by construction: no memory_patch, no Pilot cp_mem at all (the loader's is UNSUPPORTED stubs), no
    file-descriptor write, and every sen_dma_transfer call passes the from-CP direction constant."""
    code = re.sub(r"/\*.*?\*/", "", (MODULE_DIR / "hd_probe.c").read_text("utf-8"), flags=re.S)
    assert "memory_patch" not in code and "cp_mem" not in code
    assert not re.search(r"\bog_(p?write|pwrite64)\b", code) and "DMA_TO_CP" not in code
    assert re.search(r"#define HD_DMA_FROM_CP 0\n", code)
    calls = re.findall(r"\.dma\(([^,]*),", code)
    assert calls == ["HD_DMA_FROM_CP"]


# --- Host simulation ------------------------------------------------------------------------------------------------

CC = os.environ.get("CC") or shutil.which("cc") or shutil.which("clang")
EMU_SRC = ROOT / "tests/native/hd_probe_emu.c"


@pytest.fixture(scope="module")
def emu(tmp_path_factory):
    if not CC:
        pytest.skip("no C compiler")
    out = tmp_path_factory.mktemp("hd_probe_emu") / "emu"
    done = subprocess.run([CC, "-std=c11", "-O1", "-g", "-Wall", "-Wextra", "-Werror", "-fsanitize=address,undefined",
                           "-fno-sanitize-recover=all", "-D_DEFAULT_SOURCE", "-I", str(ROOT / "native/card-loader"),
                           "-I", str(MODULE_DIR), str(EMU_SRC), "-o", str(out)], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    return out


@pytest.fixture(scope="module")
def guard_lines(stock):
    return [f"cp {g.va:x} {stock[g.va - CP_IMAGE_VA:g.va - CP_IMAGE_VA + g.length].hex()}" for g in guards(stock)]


def _run(emu, commands):
    done = subprocess.run([str(emu)], input="\n".join(commands) + "\n", capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stdout[-3000:] + done.stderr[-3000:]
    assert "FAIL" not in done.stdout, done.stdout[-3000:]
    kinds = {"log": "log", "w": "files", "W": "writes", "r": "cp_mem", "dma": "dma", "d": "changed", "free": "free"}
    out = {k: [] for k in kinds.values()}
    for line in done.stdout.splitlines():
        kind, _, rest = line.partition(" ")
        if kind in kinds:
            out[kinds[kind]].append(rest)
    return out


def _read_only(out):
    """No DMA to the CP, cp_mem write or patch, or memory_patch; no CP byte changed; every DMA buffer opened freed."""
    assert out["writes"] == [] and out["changed"] == []
    freed, _, opened = out["free"][0].partition(" opens ")
    assert int(freed) == int(opened) >= 1


GUARD_LINES = {0x128000, 0x41DF00, 0x430780}   # the 64-byte lines holding the three guards


def _u16s(*values):
    return struct.pack(f"<{len(values)}H", *values).hex()


# Illustrative states: 4K-like on drive mode 0x8c0 (the stage size from the research plan's table), then binned.
WINDOW_4K = _u16s(7008, 3942, 0, 0, 7008, 3942, 7008, 3942)
SOURCE_4K = _u16s(7008, 3942) + struct.pack("<II", 0x8C0, 0).hex()
SCALER = _u16s(7008, 3942, 0, 0, 7008, 3941, 0, 0, 0, 0)
# The binned HD readout (route B): 2334x1314 on 0xae0.
WINDOW_BIN = _u16s(2334, 1314, 0, 0, 2334, 1314, 2334, 1314)
SOURCE_BIN = _u16s(2334, 1314) + struct.pack("<II", 0xAE0, 0).hex()


def _table():
    table = bytearray(SIZE_TABLE_END - SIZE_TABLE)
    struct.pack_into("<HH", table, SIZE_CLASS3_OUTPUT - SIZE_TABLE, 3840, 2160)
    return table.hex()


def _state(window, source):
    return [f"cp 11d1194 {window}", f"cp 11d11ac {source}", f"cp 145091c {SCALER}", f"cp 143c734 {_table()}"]


def test_emu_probe_logs_each_state_change_and_writes_nothing(emu, guard_lines):
    out = _run(emu, [*guard_lines, *_state(WINDOW_4K, SOURCE_4K), f"at 3 11d1194 {WINDOW_BIN}",
                     f"at 3 11d11ac {SOURCE_BIN}", "init"])
    log = out["log"]
    assert log[0].startswith("watching every 2 ms for 200 ms once libsencore and stock coprocessor code are ready")
    assert log[1] == "guards ok: the coprocessor code holds stock 6.02's bytes (try 1)"
    assert log[2] == ("state 0: drive_mode=0x8c0 source=7008x3942 readout=7008x3942 crop_start=0,0 crop=7008x3942 "
                      "front_end=7008x3942")
    assert log[3] == "state 0: scaler in=7008x3942 start=0,0 size=7008x3941 fractions=000,000,000,000"
    assert log[4] == "state 0: size table class 3 output=3840x2160 (4K stock 3840x2160); whole table in state0.bin"
    assert log[5].startswith("state 1: drive_mode=0xae0 source=2334x1314 readout=2334x1314")
    assert len([line for line in log if line.startswith("state ")]) == 6        # two states, three lines each
    assert log[-1].startswith("result=ok: read only; 2 states over ")
    assert [f.split()[:2] for f in out["files"]] == [["state0.bin", "420"], ["state1.bin", "420"]]
    _read_only(out)


def test_emu_probe_reads_cp_ram_by_dma_not_through_pilots_unsupported_cp_mem(emu, guard_lines):
    """The loader's cp_mem answers UNSUPPORTED to every call (pilot_cp_mem.c). The probe never asks it: it reads the
    guards and the state through libsencore's DMA, in whole 64-byte lines, and gets to its states."""
    out = _run(emu, [*guard_lines, *_state(WINDOW_4K, SOURCE_4K), "init"])
    assert out["cp_mem"] == []
    assert out["log"][1] == "guards ok: the coprocessor code holds stock 6.02's bytes (try 1)"
    assert out["log"][-1].startswith("result=ok: read only; 1 states over ")
    lines = [tuple(int(x, 0) for x in d.split()) for d in out["dma"]]
    assert lines[:3] == [(0x128000, 64), (0x41DF00, 128), (0x430780, 64)]          # the guards
    assert lines[3:7] == [(0x11D1180, 64), (0x11D1180, 64), (0x1450900, 64), (0x143C700, 0x1C0)]   # one poll
    _read_only(out)


@pytest.mark.parametrize("guard", range(3))
def test_emu_probe_reads_no_state_when_a_guard_byte_is_not_stock(emu, guard_lines, guard):
    head, va, data = guard_lines[guard].split()
    data = bytearray.fromhex(data)
    data[-1] ^= 0x10
    tampered = [*guard_lines[:guard], f"cp {va} {data.hex()}", *guard_lines[guard + 1:]]
    out = _run(emu, [*tampered, *_state(WINDOW_4K, SOURCE_4K), "init"])
    last = int(va, 16) + len(data) - 1
    log = out["log"]
    assert len(log) == 3 and log[1].startswith(f"waiting: CP {last:#x} holds ") and log[1].endswith(" (try 1)")
    assert re.fullmatch(rf"result=refused after \d+ tries over 20 ms: CP {last:#x} holds .*; no working state read",
                        log[2])
    assert {int(d.split()[0], 0) for d in out["dma"]} <= GUARD_LINES          # retried the guards, read no state
    assert out["files"] == []
    _read_only(out)


def test_emu_probe_without_libsencore_reads_nothing(emu, guard_lines):
    out = _run(emu, [*guard_lines, "nosencore", "init"])
    why = "libsencore's dmm_alloc, dmm_free or sen_dma_transfer is not loaded"
    assert out["log"][1:] == [f"waiting: {why} (try 1)", out["log"][2]]
    assert re.fullmatch(rf"result=refused after \d+ tries over 20 ms: {why}; nothing read", out["log"][2])
    assert out["files"] == [] and out["dma"] == [] and out["writes"] == [] and out["changed"] == []
    assert out["free"] == ["0 opens 0"]


def test_emu_probe_waits_for_libsencore_loaded_after_start_up(emu, guard_lines):
    """At start-up libsencore (and the coprocessor) may not be ready yet; the probe retries, as open_gate.c does,
    instead of refusing at once and wasting the camera run."""
    out = _run(emu, [*guard_lines, *_state(WINDOW_4K, SOURCE_4K), "sencore 3", "init"])
    log = out["log"]
    assert log[1:3] == ["waiting: libsencore's dmm_alloc, dmm_free or sen_dma_transfer is not loaded (try 1)",
                        "guards ok: the coprocessor code holds stock 6.02's bytes (try 3)"]
    assert log[3].startswith("state 0: drive_mode=0x8c0 ")
    assert log[-1].startswith("result=ok: read only; 1 states over ")
    _read_only(out)


def test_emu_probe_stops_on_a_failed_read(emu, guard_lines):
    out = _run(emu, [*guard_lines, *_state(WINDOW_4K, SOURCE_4K), "fail 145091c", "init"])
    assert out["log"][-1] == "result=failed after 0 states: DMA read failed at CP 0x145091c"
    assert out["files"] == []
    _read_only(out)
