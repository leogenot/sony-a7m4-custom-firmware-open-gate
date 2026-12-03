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

from a7m4.cine_ei_module import (
    GUARDS,
    HEADER,
    MANAGER_ADRP_VA,
    MANAGER_LDR_VA,
    MODULE_DIR,
    PARAMS,
    REGISTRY_BEGIN,
    REGISTRY_END,
    SET_INH_STATUS_VA,
    header,
    inhibit_ceiling,
    layout,
    manager,
    targets,
)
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


def test_the_target_value_nodes_are_derived_from_the_name_and_type_tables(stock):
    """Log Shooting's values 1..3 own value-node ids 11949/11950/11951 (name table), kind 4 with value 1/2/3."""
    tgs = targets(stock)
    assert [(t.pv_id, t.value, t.label) for t in tgs] == [
        (11949, 1, "Flexible ISO"),
        (11950, 2, "Cine EI Quick"),
        (11951, 3, "Cine EI"),
    ]
    # Every target is a value node (below the counter array it indexes) and unique.
    lay = layout(stock)
    assert all(t.pv_id < lay.counter_count for t in tgs)
    assert len({t.pv_id for t in tgs}) == 3


def test_the_manager_instance_is_decoded_from_run_exclusions_adrp_and_ldr(stock):
    """The exclusion_manager instance pointer sits at .bss 0x7fc6af8; both load words are guarded."""
    assert manager(stock) == 0x7FC6AF8
    guarded = {g.va + 4 * k for g in GUARDS for k in range(g.words)}
    assert MANAGER_ADRP_VA in guarded and MANAGER_LDR_VA in guarded
    # set_inh_status's entry (the method the write step calls) is guarded too.
    assert SET_INH_STATUS_VA in guarded


def test_the_inhibit_ceiling_counts_model_difference_records_targeting_log_shooting(stock):
    """26 registry records target 0x3a3; the header's CINE_EI_MAX_INHIBIT equals that count."""
    assert inhibit_ceiling(stock) == 26
    rows = _Elf(stock).read(REGISTRY_BEGIN, REGISTRY_END - REGISTRY_BEGIN)
    direct = sum(1 for off in range(0, len(rows), 16) if struct.unpack_from("<I", rows, off + 12)[0] == 0x3A3)
    assert direct == 26
    assert "#define CINE_EI_MAX_INHIBIT 26u" in header(stock)


def test_another_appfw_is_refused(stock):
    with pytest.raises(ToolError) as error:
        layout(stock[:-1] + bytes([stock[-1] ^ 1]))
    assert error.value.code == "CINE_EI_INPUT"


def test_the_guards_are_read_only_and_not_menu_so_s_or_dci_so_s():
    """Neither module raw-patches appFw.so (cine_ei.so writes only through set_inh_status, never memory_patch/cp_mem);
    the guards don't overlap a byte menu.so or dci.so writes either."""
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


def _build(tmp_path_factory, source, *defines):
    if not CC:
        pytest.skip("no C compiler")
    out = tmp_path_factory.mktemp("cine_ei_emu") / "emu"
    done = subprocess.run([CC, "-std=c11", "-O1", "-g", "-Wall", "-Wextra", "-Werror", "-fsanitize=address,undefined",
                           "-fno-sanitize-recover=all", f'-DCINE_EI_SRC="{source}"', *defines, "-I",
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
    out = {"log": [], "writes": [], "patches": [], "diffs": [], "fuse": [], "calls": []}
    for line in done.stdout.splitlines():
        kind, _, rest = line.partition(" ")
        key = {"log": "log", "w": "writes", "p": "patches", "d": "diffs", "fuse": "fuse", "s": "calls"}.get(kind)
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
    assert out["log"][1] == ("guards ok: set_inh_status, notify_inh_status, the manager load and init hold stock 6.02's "
                             "words")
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


@pytest.fixture(scope="module")
def cine_ei_write(tmp_path_factory):
    """cine_ei.c with its write step on (CINE_EI_WRITE_STEP=1); the shipped build has it off."""
    return _build(tmp_path_factory, "cine_ei.c", "-DCINE_EI_WRITE_STEP=1")


OFF = 'result=off: pilot/modules/cine_ei/enable does not hold "on"; nothing read or written'


def _nothing_changed(out):
    assert (out["writes"] == [] and out["patches"] == [] and out["diffs"] == [] and out["fuse"] == []
            and out["calls"] == [])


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


# The three Log Shooting value-node counters the write step lowers, and a boot state the probe could have confirmed.
TARGETS = [(11949, "Flexible ISO"), (11950, "Cine EI Quick"), (11951, "Cine EI")]
MGR = "0xc0ffee00"   # the emu's non-null exclusion_manager instance pointer


def _confirmed_run(cine_ei, guards, counters, *extra):
    fingerprint, _ = _fingerprint(counters)
    return _run(cine_ei, [*guards, *(f"ctr {k} {v}" for k, v in counters.items()), "file enable on",
                          f"file confirmed {fingerprint}", *extra, "init"]), fingerprint


def test_emu_cine_ei_this_build_refuses_the_write_step_even_when_confirmed(cine_ei, guards):
    """The shipped build: enabled, confirmed, manager live and every counter in range, yet it refuses before arming
    the fuse, so nothing is called or written until the exclusion lock is settled."""
    counters = {11949: 1, 11950: 1, 11951: 2}
    out, _ = _confirmed_run(cine_ei, guards, counters)
    assert out["log"] == ["result=refused: write step disabled until the camera run settles the exclusion lock; "
                          "nothing written"]
    _nothing_changed(out)


def test_emu_cine_ei_in_range_lowers_each_counter_through_set_inh_status(cine_ei_write, guards):
    """Confirmed + every target counter in range: arm, one set_inh_status(clear) each, then clear the fuse."""
    counters = {11949: 1, 11950: 1, 11951: 2, 28750: 7}
    out, _ = _confirmed_run(cine_ei_write, guards, counters)
    assert out["fuse"] == ["armed", "cleared"]
    assert out["calls"] == [f"mgr={MGR} src={pv} target={pv} inhibit=0 -> {counters[pv] - 1}" for pv, _ in TARGETS]
    assert [line for line in out["log"] if line.startswith("lowered")] == [
        f"lowered {name}: id {pv} counter {counters[pv]} -> {counters[pv] - 1}" for pv, name in TARGETS]
    assert out["log"][-1] == ("result=ok: lowered 3 Log Shooting inhibit counters by 1, live now: check Log Shooting "
                              "Setting in this session (a restart drops it); set it back to Off before removing the "
                              "card or enable (fuse cleared)")
    # Exactly the three counters moved, each down by one; no raw patch.
    assert {d.split()[0] for d in out["diffs"]} == {f"{0x7F90128 + 4 * pv:#x}" for pv, _ in TARGETS}
    assert out["patches"] == []


def test_emu_cine_ei_never_lowers_a_counter_below_zero(cine_ei_write, guards):
    """Each target at exactly 1 reaches 0 and the clear never underflows (the emu aborts if it would)."""
    counters = {11949: 1, 11950: 1, 11951: 1}
    out, _ = _confirmed_run(cine_ei_write, guards, counters)
    assert out["calls"] == [f"mgr={MGR} src={pv} target={pv} inhibit=0 -> 0" for pv, _ in TARGETS]
    assert out["log"][-1].startswith("result=ok")
    assert out["fuse"] == ["armed", "cleared"]


@pytest.mark.parametrize("bad", [0, 27, 99])
def test_emu_cine_ei_an_out_of_range_counter_is_refused_before_arming(cine_ei, guards, bad):
    """A target counter outside 1..CINE_EI_MAX_INHIBIT (26) is refused with no fuse, no call, nothing changed."""
    counters = {11949: 1, 11950: 1, 11951: bad}
    out, _ = _confirmed_run(cine_ei, guards, counters)
    assert out["log"] == [f"result=refused: Cine EI counter (id 11951) is {bad}, not 1..26; nothing written"]
    _nothing_changed(out)


def test_emu_cine_ei_without_the_manager_instance_is_refused(cine_ei, guards):
    """No live exclusion_manager (CINE_EI_MANAGER is null) means nothing is called or written."""
    counters = {11949: 1, 11950: 1, 11951: 2}
    out, _ = _confirmed_run(cine_ei, guards, counters, "nomgr")
    assert out["log"] == ["result=refused: the exclusion_manager instance is not live at appFw.so 0x7fc6af8; "
                          "nothing written"]
    _nothing_changed(out)


def test_emu_cine_ei_a_clear_that_does_not_take_stops_with_the_fuse_armed(cine_ei_write, guards):
    """If a counter is not before-1 after the clear, it stops with result=failed and leaves the fuse armed."""
    counters = {11949: 1, 11950: 1, 11951: 2}
    out, _ = _confirmed_run(cine_ei_write, guards, counters, "misclear")
    assert out["fuse"] == ["armed"]                       # armed, never cleared
    assert out["calls"] == [f"mgr={MGR} src=11949 target=11949 inhibit=0 -> 0"]   # stopped after the first
    assert out["log"][-1] == ("result=failed: Flexible ISO counter (id 11949) is 1 after the clear, expected 0; "
                              "stopped, fuse left armed (no further calls)")
    assert out["diffs"] == []                             # misclear left the counter unchanged


def test_emu_cine_ei_rereads_each_counter_right_before_its_clear(cine_ei_write, guards):
    """If the live counter moved after the range check (here the first clear also drops Cine EI Quick to 0), it stops
    before calling set_inh_status on it: no underflow (the emu aborts on one), result=failed, the fuse left armed."""
    counters = {11949: 1, 11950: 1, 11951: 2}
    out, _ = _confirmed_run(cine_ei_write, guards, counters, "cascade 11949 11950")
    assert out["calls"] == [f"mgr={MGR} src=11949 target=11949 inhibit=0 -> 0"]   # never called on 11950 or 11951
    assert out["fuse"] == ["armed"]
    assert out["log"][-1] == ("result=failed: Cine EI Quick counter (id 11950) is 0 before the clear, expected 1; "
                              "stopped, fuse left armed (no further calls)")
