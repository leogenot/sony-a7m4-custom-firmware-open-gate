"""The Cine EI card modules (plans/card-loader.md, milestone M5 route B): the generated header against stock 6.02's
appFw.so, and cine_ei_probe.so / cine_ei.so run on the host over fake memory (tests/native/cine_ei_emu.c).

Needs the unpacked stock 6.02 tree (workspace layout, as tests/test_dci_module.py).
"""
import os
import re
import shutil
import struct
import subprocess
from pathlib import Path

import pytest

from a7m4.cine_ei_module import GUARDS, HEADER, MODULE_DIR, PARAMS, header, layout
from a7m4.common import ToolError
from a7m4.menu_module import _Elf

ROOT = Path(__file__).resolve().parents[1]
WORKSPACE = ROOT.parent
APPFW = WORKSPACE / "unpacked/BODYDATA-6.02/firmware.tar_unpacked/0700_part_image/dev/nflasha15_unpacked/lib/appFw.so"


@pytest.fixture(scope="module")
def stock():
    if not APPFW.is_file():
        pytest.skip("needs stock 6.02's appFw.so")
    return APPFW.read_bytes()


def test_committed_header_regenerates_from_stock_602(stock):
    assert (MODULE_DIR / HEADER).read_text("utf-8") == header(stock), "stale: rerun a7m4/cine_ei_module.py"


def test_the_layout_is_decoded_from_set_inh_status_and_init(stock):
    """The .bss arrays come from Sony's own instructions and match the method-19 map (tests/test_cine_ei_map.py)."""
    lay = layout(stock)
    assert (lay.counters, lay.counter_count) == (0x7F90128, 0x1C13C // 4)
    assert (lay.values, lay.value_stride, lay.param_count) == (0x7FAC268, 0x18, 4402)
    # Each address/size word the decode reads sits inside a guard, so a non-stock build is refused before .bss is read.
    guarded = {g.va + 4 * k for g in GUARDS for k in range(g.words)}
    for va in (0x24D052C, 0x24D0538, 0x24D21F8, 0x24D21FC, 0x24D2200, 0x24D2204, 0x24D2130, 0x24D2148, 0x24D21B8,
               0x24D21C8):
        assert va in guarded, hex(va)
    # Every log-target parameter is a parameter (below the value array's 4402 entries).
    assert all(pid < lay.param_count for pid, _ in PARAMS)


def test_another_appfw_is_refused(stock):
    with pytest.raises(ToolError) as error:
        layout(stock[:-1] + bytes([stock[-1] ^ 1]))
    assert error.value.code == "CINE_EI_INPUT"


def test_the_guards_are_read_only_and_not_menu_so_s_or_dci_so_s():
    """Neither module writes appFw.so; its guards don't overlap a byte menu.so or dci.so writes either."""
    menu = (ROOT / "native/card-loader/modules/menu/menu_module.h").read_text("utf-8")
    dci = (ROOT / "native/card-loader/modules/dci/dci_module.h").read_text("utf-8")
    taken = {int(va, 16) + i for va, n in re.findall(r"\{(0x[0-9a-f]+)u, (\d), \d, \d,", menu) for i in range(int(n))}
    taken |= {int(va, 16) + i for va in re.findall(r"^    \{(0x[0-9a-f]+)u, 0x", dci, re.M) for i in range(2)}
    assert taken
    ours = {g.va + i for g in GUARDS for i in range(4 * g.words)}
    assert not taken & ours
    for source in ("cine_ei_probe.c", "cine_ei.c", "cine_ei_live.h"):
        code = re.sub(r"/\*.*?\*/", "", (MODULE_DIR / source).read_text("utf-8"), flags=re.S)
        assert "memory_patch" not in code and "cp_mem" not in code, source


# --- Host simulation ------------------------------------------------------------------------------------------------

CC = os.environ.get("CC") or shutil.which("cc") or shutil.which("clang")
EMU_SRC = ROOT / "tests/native/cine_ei_emu.c"
LOG_SHOOTING = 0x3A3


def _build(tmp_path_factory, source):
    if not CC:
        pytest.skip("no C compiler")
    out = tmp_path_factory.mktemp("cine_ei_emu") / "emu"
    done = subprocess.run([CC, "-std=c11", "-O1", "-g", "-Wall", "-Wextra", "-Werror", "-fsanitize=address,undefined",
                           "-fno-sanitize-recover=all", f'-DCINE_EI_SRC="{source}"', "-I",
                           str(ROOT / "native/card-loader"), "-I", str(MODULE_DIR), str(EMU_SRC), "-o", str(out)],
                          capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    return out


@pytest.fixture(scope="module")
def probe(tmp_path_factory):
    return _build(tmp_path_factory, "cine_ei_probe.c")


@pytest.fixture(scope="module")
def guards(stock):
    elf = _Elf(stock)
    return [f"appfw {g.va:#x} {elf.read(g.va, 4 * g.words).hex()}" for g in GUARDS]


def _run(emu, commands):
    done = subprocess.run([str(emu)], input="\n".join(commands) + "\n", capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stdout[-3000:] + done.stderr[-3000:]
    out = {"log": [], "writes": [], "patches": [], "diffs": [], "fuse": []}
    for line in done.stdout.splitlines():
        kind, _, rest = line.partition(" ")
        key = {"log": "log", "w": "writes", "p": "patches", "d": "diffs", "fuse": "fuse"}.get(kind)
        if key:
            out[key].append(rest)
    return out


def _fnv(data: bytes) -> str:
    h = 0xCBF29CE484222325
    for b in data:
        h = ((h ^ b) * 0x100000001B3) & 0xFFFFFFFFFFFFFFFF
    return f"{h:016x}"


COUNTERS = {9713: 1, 9714: 2, 28750: 7}   # a few live counters; the rest are 0, as .bss starts


def _fingerprint(counters):
    data = bytearray(4 * 28751)
    for at, n in counters.items():
        struct.pack_into("<I", data, 4 * at, n)
    return _fnv(bytes(data)), bytes(data)


def test_emu_probe_logs_the_live_state_and_dumps_it_without_writing_memory(probe, guards):
    entry = "0300000002000000020000000200000000000000"
    out = _run(probe, [*guards, *(f"ctr {k} {v}" for k, v in COUNTERS.items()), f"val {LOG_SHOOTING:x} {entry}",
                       "init"])
    fingerprint, data = _fingerprint(COUNTERS)
    assert out["log"][0] == "appFw.so base=0x5500000000"
    assert out["log"][1] == "guards ok: set_inh_status and init hold stock 6.02's words"
    assert out["log"][2] == (f"counters appFw.so 0x7f90128 count=28751 nonzero=3 max=7 at id 28750 "
                             f"fingerprint={fingerprint}")
    assert out["log"][3] == f"value 0x3a3 setting_log_shooting: {entry}00000000"
    assert [line.split(":")[0] for line in out["log"][3:9]] == [f"value {pid:#x} {name}" for pid, name in PARAMS]
    assert out["log"][-1] == "result=ok: read only; send pilot/modules/cine_ei_probe/ (log, counters.bin, values.bin)"
    assert out["writes"][0] == f"counters.bin {len(data)} {fingerprint}"
    assert out["writes"][1].startswith(f"values.bin {4402 * 24} ")
    assert out["patches"] == [] and out["diffs"] == [] and out["fuse"] == []


@pytest.mark.parametrize("guard", range(len(GUARDS)))
def test_emu_probe_reads_no_bss_when_a_guard_word_is_not_stock(probe, guards, guard):
    lo, data = guards[guard].split()[1:]
    words = bytearray.fromhex(data)
    words[-1] ^= 0x10
    tampered = [*guards[:guard], f"appfw {lo} {words.hex()}", *guards[guard + 1:]]
    out = _run(probe, [*tampered, "init"])
    last = GUARDS[guard].va + 4 * (GUARDS[guard].words - 1)
    assert out["log"][-1].startswith(f"result=refused: appFw.so {last:#x} holds ")
    assert out["log"][-1].endswith("; nothing read from .bss")
    assert out["writes"] == [] and out["patches"] == [] and out["diffs"] == []


def test_emu_probe_without_appfw_reads_nothing(probe, guards):
    out = _run(probe, [*guards, "nobase", "init"])
    assert out["log"] == ["result=refused: appFw.so is not loaded; nothing read"]
    assert out["writes"] == [] and out["patches"] == []


@pytest.fixture(scope="module")
def cine_ei(tmp_path_factory):
    return _build(tmp_path_factory, "cine_ei.c")


OFF = 'result=off: pilot/modules/cine_ei/enable does not hold "on"; nothing read or written'


def _nothing_changed(out):
    assert out["writes"] == [] and out["patches"] == [] and out["diffs"] == [] and out["fuse"] == []


@pytest.mark.parametrize("enable", [None, "off", "On", "on please", "1", "on\\non"])
def test_emu_cine_ei_is_off_unless_enable_holds_exactly_on(cine_ei, guards, enable):
    start = [] if enable is None else [f"file enable {enable}"]
    out = _run(cine_ei, [*guards, *start, "init"])
    assert out["log"] == [OFF]
    _nothing_changed(out)


def test_emu_cine_ei_an_armed_fuse_means_nothing_runs(cine_ei, guards):
    out = _run(cine_ei, [*guards, "file enable on", "file fuse armed\\n", "init"])
    assert out["log"] == ["result=refused: the last change didn't finish (fuse armed); delete "
                          "pilot/modules/cine_ei/fuse to retry"]
    _nothing_changed(out)


def test_emu_cine_ei_a_non_stock_guard_reads_no_bss(cine_ei, guards):
    lo, data = guards[0].split()[1:]
    words = bytearray.fromhex(data)
    words[4 * 6] ^= 0x01                                   # set_inh_status's adrp of the counter page
    out = _run(cine_ei, [f"appfw {lo} {words.hex()}", *guards[1:], "file enable on", "init"])
    assert len(out["log"]) == 1 and out["log"][0].startswith("result=refused: appFw.so 0x24d052c holds ")
    assert out["log"][0].endswith("; nothing written")
    _nothing_changed(out)


@pytest.mark.parametrize("confirmed", [None, "0000000000000000", "the fingerprint plus"])
def test_emu_cine_ei_refuses_unless_confirmed_holds_the_live_fingerprint(cine_ei, guards, confirmed):
    fingerprint, _ = _fingerprint(COUNTERS)
    start = [] if confirmed is None else [f"file confirmed {confirmed.replace('the fingerprint', fingerprint)}"]
    out = _run(cine_ei, [*guards, *(f"ctr {k} {v}" for k, v in COUNTERS.items()), "file enable  on",
                         *start, "init"])
    assert out["log"] == [f"result=refused: pilot/modules/cine_ei/confirmed does not hold the live counters' "
                          f"fingerprint {fingerprint} (run cine_ei_probe.so and check its log first); nothing written"]
    _nothing_changed(out)


def test_emu_cine_ei_confirmed_still_writes_nothing_until_targets_are_pinned(cine_ei, guards):
    """Route B's write step waits for the ids the probe's dump settles (methods/19-cine-ei-module, "Route B")."""
    fingerprint, _ = _fingerprint(COUNTERS)
    out = _run(cine_ei, [*guards, *(f"ctr {k} {v}" for k, v in COUNTERS.items()), "file enable  on \\n",
                         f"file confirmed {fingerprint}\\n", "init"])
    assert out["log"] == [f"result=refused: fingerprint {fingerprint} confirmed, but no param_and_value_id for Log "
                          "Shooting's Cine EI values is pinned yet (the probe's dump settles them); nothing written"]
    _nothing_changed(out)
