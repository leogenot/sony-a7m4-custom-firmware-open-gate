"""Card loader hardening bench: the failures a real A7 IV would otherwise show first (power cuts, full, locked,
pulled and swapped cards, late mounts, hostile files, patch_set faults), replayed on the host under AddressSanitizer
and UBSan.

Run the whole bench with one command (docs in methods/15-card-loader/README.en.md, "Hardening bench"):

    python -m pytest tests/test_card_loader.py tests/test_card_loader_hardening.py

The host simulation needs only a C compiler. Tests that need the pinned Zig, Unicorn or the stock 6.02 firmware skip
cleanly without them. CL_NATIVE_DIR points the bench at another copy of native/card-loader (tests/card_loader_mutants.py
uses it to show each test can fail).
"""
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

import test_card_loader as cl

ROOT = Path(__file__).resolve().parents[1]
NATIVE = Path(os.environ.get("CL_NATIVE_DIR", ROOT / "native/card-loader"))
CUT = 86                                   # card_loader_emu.c's power-cut exit status
SANITIZE = ["-fsanitize=address,undefined", "-fno-sanitize-recover=all", "-fno-omit-frame-pointer", "-g"]
SAN_ENV = {"ASAN_OPTIONS": "detect_leaks=0:abort_on_error=0:exitcode=66", "UBSAN_OPTIONS": "halt_on_error=1"}
needs_cc = cl.needs_cc


def _build_emu(work, rounds=3, extra=()):
    stage = work / "stage"
    stage.mkdir(parents=True)
    out = work / "emu"
    cl._compile(["-std=c11", "-DPILOT_PORT_SYNC", "-DPILOT_PORT_META_SCAN", f'-DPILOT_PORT_STAGE_ROOT="{stage}"',
                 f"-DPILOT_PORT_POLL_ROUNDS={rounds}u", "-DPILOT_PORT_POLL_INTERVAL_NS=1000000l",
                 "-DPILOT_PORT_INITIAL_DELAY_NS=0l", "-DPILOT_PORT_MOUNT_RETRY_NS=0l", "-O1", "-Wall", "-Wextra",
                 "-Werror", "-Wno-unused-parameter", *SANITIZE, *extra, "-I", str(NATIVE),
                 *[str(NATIVE / s) for s in cl.HOST_SRC], str(cl.EMU_SRC), "-o", str(out)])
    return out


@pytest.fixture(scope="module")
def emu(tmp_path_factory):
    """The loader under ASan and UBSan, against the fault-injecting Fsys shims."""
    if not cl.CC:
        pytest.skip("no C compiler")
    return _build_emu(tmp_path_factory.mktemp("emu_san"))


def _run(emu, drives, **env):
    specs = [f"{letter}={path}" for letter, path in sorted(drives.items())]
    done = subprocess.run([str(emu), *specs], capture_output=True, text=True, timeout=60,
                          env={"PATH": "/usr/bin:/bin", **SAN_ENV, **{k: str(v) for k, v in env.items()}})
    assert "Sanitizer" not in done.stderr and "runtime error" not in done.stderr, done.stderr[-4000:]
    return done


def _stats(done):
    match = re.search(r"emu calls=(\d+) events=(\d+) mount_calls=(\d+) read_bytes=(\d+)", done.stderr)
    assert match, done.stderr
    return {"calls": int(match[1]), "events": int(match[2]), "mount_calls": int(match[3]),
            "read_bytes": int(match[4])}


def _journal(path):
    return [line.split(" ", 1) for line in path.read_text().splitlines()] if path.is_file() else []


# A module whose init checks the guard rule from inside: its own fuse.log must end in a durable ARMED record while it
# runs. It writes the verdict outside the card (EMU_PROBE_DIR) so a failing card can't hide it.
_PROBE_INIT = r'''
PilotStatus pilot_module_init(const PilotApi *a) {
    const char *card = getenv("EMU_CARD_DIR"), *probe = getenv("EMU_PROBE_DIR");
    char path[1024], tail[256] = {0};
    snprintf(path, sizeof path, "%s/pilot/state/%s/fuse.log", card, ID);
    FILE *fuse = fopen(path, "rb");
    size_t used = 0;
    if (fuse) {
        fseek(fuse, 0, SEEK_END);
        long end = ftell(fuse);
        fseek(fuse, end > 200 ? end - 200 : 0, SEEK_SET);
        used = fread(tail, 1, sizeof tail - 1, fuse);
        fclose(fuse);
    }
    const char *last = used ? tail + used - 1 : tail;
    int armed = used && *last == '\n';
    if (armed) {
        while (last > tail && last[-1] != '\n') --last;
        armed = strncmp(last, "PILOT_FUSE state=ARMED ", 23) == 0;
    }
    mkdir(probe, 0755);
    snprintf(path, sizeof path, "%s/%s", probe, ID);
    FILE *out = fopen(path, "a");
    if (out) { fputs(armed ? "armed\n" : "NOT_ARMED\n", out); fclose(out); }
    a->mlog->print(a->mlog, "ran");
    return PILOT_STATUS_OK;
}
'''


_BUILT = {}


def _module(tmp_path, card, filename, body):
    """cl._module, compiled once per (file name, body) and copied after that."""
    key = (filename, body)
    if key not in _BUILT:
        _BUILT[key] = cl._module(tmp_path, tmp_path / "build_cache", filename, body).read_bytes()
    target = card / "pilot" / filename
    target.write_bytes(_BUILT[key])
    return target


def _probe_module(tmp_path, card, ident):
    return _module(tmp_path, card, f"{ident}.so", f'#include <sys/stat.h>\n#define ID "{ident}"\n' + _PROBE_INIT)


def _probe_card(tmp_path, idents=("a_one", "b_two", "c_three"), name="card"):
    card = cl._card(tmp_path, name)
    for ident in idents:
        _probe_module(tmp_path, card, ident)
    return card


def _probe_verdicts(probe):
    return {p.name: p.read_text().split() for p in probe.iterdir()} if probe.is_dir() else {}


def _open_window(card, ident):
    """True when fuse.log says the camera may have died inside this module's window: its last record is ARMED, or
    the file ends in a torn record (docs/card-layout.md, Crash guard)."""
    path = card / "pilot/state" / ident / "fuse.log"
    data = path.read_bytes() if path.is_file() else b""
    if not data:
        return False
    if not data.endswith(b"\n"):
        return True
    return data.splitlines()[-1].startswith(b"PILOT_FUSE state=ARMED ")


def _quarantined(card):
    return {ident for ident, (result, rest) in cl._results(card).items()
            if result == "skipped" and "reason=quarantined" in rest}


def _assert_only_pilot_writes(journal, drive="B"):
    stray = [(kind, path) for kind, path in journal if not path.startswith(f"{drive}:/pilot/")]
    assert not stray, stray


# ---- 1 and 2: a power cut at every card write -------------------------------------------------------------------

IDS = ("a_one", "b_two", "c_three")


def _cut_sweep(emu, tmp_path, template, mode):
    """Cuts power at each card event of one boot of `template`, boots again cleanly, and checks the crash guard."""
    clean = tmp_path / "clean"
    shutil.copytree(template, clean)
    events = _stats(_run(emu, {"B": clean}, EMU_CARD_DIR=clean, EMU_PROBE_DIR=tmp_path / "p0"))["events"]
    assert events > 10 and _probe_verdicts(tmp_path / "p0") == {i: ["armed"] for i in IDS}
    for n in range(1, events + 1):
        card, probe, journal = tmp_path / f"cut{n}", tmp_path / f"probe{n}", tmp_path / f"journal{n}"
        shutil.copytree(template, card)
        env = dict(EMU_CARD_DIR=card, EMU_PROBE_DIR=probe, EMU_JOURNAL=journal)
        done = _run(emu, {"B": card}, EMU_CUT_EVENT=n, EMU_CUT_MODE=mode, **env)
        assert done.returncode == CUT, (n, done.returncode, done.stderr[-2000:])
        _assert_only_pilot_writes(_journal(journal))
        fuse_writes = [path for kind, path in _journal(journal) if path.endswith("/fuse.log")]
        window = {ident for ident in IDS if _open_window(card, ident)}
        assert len(window) <= 1, (n, window)
        # Only the module that wrote the last guard record before the cut can be left open.
        for ident in window:
            assert fuse_writes and fuse_writes[-1] == f"B:/pilot/state/{ident}/fuse.log", (n, fuse_writes, window)
        cut_path = _journal(journal)[-1][1]

        done = _run(emu, {"B": card}, **env)
        assert done.returncode == 0, (n, done.stderr[-2000:])
        assert _quarantined(card) == window, (n, cut_path)
        results = cl._results(card)
        assert {i for i in IDS if results.get(i, ("",))[0] == "loaded"} == set(IDS) - window, (n, results)
        assert all(v == ["armed"] * len(v) for v in _probe_verdicts(probe).values()), (n, _probe_verdicts(probe))
        loader = dict(line.split("=", 1) for line in (card / "pilot/loader.txt").read_text().splitlines())
        assert loader["drive"] == "B" and loader["abi"] == "3", (n, loader)
        _assert_only_pilot_writes(_journal(journal))


@needs_cc
@pytest.mark.parametrize("mode", ["before", "torn", "after"])
def test_a_power_cut_at_any_card_write_of_a_first_boot_quarantines_at_most_the_open_module(emu, tmp_path, mode):
    _cut_sweep(emu, tmp_path, _probe_card(tmp_path), mode)


@needs_cc
@pytest.mark.parametrize("mode", ["before", "torn", "after"])
def test_a_power_cut_at_any_card_write_of_a_later_boot_quarantines_at_most_the_open_module(emu, tmp_path, mode):
    template = _probe_card(tmp_path)
    assert _run(emu, {"B": template}, EMU_CARD_DIR=template, EMU_PROBE_DIR=tmp_path / "first").returncode == 0
    shutil.rmtree(tmp_path / "first")
    _cut_sweep(emu, tmp_path, template, mode)


@needs_cc
def test_a_crash_at_each_start_up_stage_quarantines_only_that_module(emu, tmp_path):
    """A power cut before every Fsys call of a boot (list, read, guard, ARMED, init's writes, COMPLETE, log)."""
    template = _probe_card(tmp_path)
    calls = _stats(_run(emu, {"B": shutil.copytree(template, tmp_path / "c0")}, EMU_CARD_DIR=tmp_path / "c0",
                        EMU_PROBE_DIR=tmp_path / "p0"))["calls"]
    for n in range(1, calls + 1):
        card, probe = tmp_path / f"c{n}", tmp_path / f"p{n}"
        shutil.copytree(template, card)
        env = dict(EMU_CARD_DIR=card, EMU_PROBE_DIR=probe)
        assert _run(emu, {"B": card}, EMU_CUT_CALL=n, **env).returncode == CUT
        window = {ident for ident in IDS if _open_window(card, ident)}
        assert len(window) <= 1
        assert _run(emu, {"B": card}, **env).returncode == 0
        assert _quarantined(card) == window, n
        assert {i for i, (r, _) in cl._results(card).items() if r == "loaded"} == set(IDS) - window


@needs_cc
@pytest.mark.parametrize("module_crash", ["constructor", "init"])
def test_a_module_that_dies_in_dlopen_or_init_is_the_only_one_quarantined(emu, tmp_path, module_crash):
    card = _probe_card(tmp_path, ("a_one", "c_three"))
    body = ("__attribute__((constructor)) static void boom(void) { _exit(7); }\n" + cl._LOG_INIT
            if module_crash == "constructor" else cl._CRASH_INIT)
    cl._module(tmp_path, card, "b_dies.so", body)
    env = dict(EMU_CARD_DIR=card, EMU_PROBE_DIR=tmp_path / "probe")
    assert _run(emu, {"B": card}, **env).returncode == 7
    assert _run(emu, {"B": card}, **env).returncode == 0
    assert _quarantined(card) == {"b_dies"}
    assert {i for i, (r, _) in cl._results(card).items() if r == "loaded"} == {"a_one", "c_three"}


# ---- 2: torn, truncated and missing guard files --------------------------------------------------------------------

_HISTORY = ("PILOT_FUSE state=ARMED retry=- so=0123456789abcdef\n"
            "PILOT_FUSE state=COMPLETE retry=- so=0123456789abcdef\n").encode()


@needs_cc
def test_a_fuse_log_cut_at_every_byte_loads_only_when_its_last_record_is_complete(emu, tmp_path):
    for cut in range(len(_HISTORY) + 1):
        card = _probe_card(tmp_path, ("solo",), name=f"card{cut}")
        fuse = card / "pilot/state/solo/fuse.log"
        fuse.parent.mkdir(parents=True)
        fuse.write_bytes(_HISTORY[:cut])
        assert _run(emu, {"B": card}, EMU_CARD_DIR=card, EMU_PROBE_DIR=tmp_path / f"p{cut}").returncode == 0
        result = cl._results(card)["solo"]
        complete = cut == 0 or _HISTORY[:cut].endswith(b"COMPLETE retry=- so=0123456789abcdef\n")
        assert (result[0] == "loaded") == complete, (cut, result)
        if not complete:
            assert result[0] == "skipped" and "reason=quarantined" in result[1], (cut, result)


@needs_cc
@pytest.mark.parametrize("fuse, retry", [
    (b"\0" * 300, None),
    (b"x" * 5000 + b"\n", None),
    (b"PILOT_FUSE state=COMPLETE retry=- so=0123456789abcdef\r\n", None),
    (b"PILOT_FUSE state=COMPLETE retry=- so=0123456789abcdef\n\n", None),
    (b"PILOT_FUSE state=COMPLETE retry=" + b"f" * 200 + b" so=0123456789abcdef\n", None),
    (b"PILOT_FUSE state=TRIPPED retry=- so=0123456789abcdef\n", b"0123456789abcdef" * 8),
    (b"PILOT_FUSE state=TRIPPED retry=- so=0123456789abcdef\n", b"\xff\xfe0123456789abcdef"),
    (b"PILOT_FUSE state=TRIPPED retry=- so=0123456789abcdef\n", b""),
    ("dir", None),
    (b"PILOT_FUSE state=TRIPPED retry=- so=0123456789abcdef\n", "dir"),
])
def test_damaged_guard_files_never_crash_and_never_load_a_quarantined_module(emu, tmp_path, fuse, retry):
    card = _probe_card(tmp_path, ("solo", "zz_ok"))
    state = card / "pilot/state/solo"
    state.mkdir(parents=True)
    if fuse == "dir":
        (state / "fuse.log").mkdir()
    else:
        (state / "fuse.log").write_bytes(fuse)
    if retry == "dir":
        (state / "retry").mkdir()
    elif retry is not None:
        (state / "retry").write_bytes(retry)
    assert _run(emu, {"B": card}, EMU_CARD_DIR=card, EMU_PROBE_DIR=tmp_path / "probe").returncode == 0
    results = cl._results(card)
    assert results["zz_ok"][0] == "loaded"
    tail = fuse.rstrip(b"\r\n").splitlines()[-1] if isinstance(fuse, bytes) and fuse.strip(b"\0\r\n") else b""
    if fuse != "dir" and tail.startswith(b"PILOT_FUSE state=COMPLETE retry=- so=") and fuse.endswith(b"\n") \
            and not fuse.endswith(b"\n\n") and len(tail) < 100:
        assert results["solo"][0] == "loaded"
    else:
        assert results["solo"][0] == "skipped", results["solo"]


# ---- 2: a full, write-protected, pulled or swapped card --------------------------------------------------------------

@needs_cc
def test_a_full_card_never_runs_a_module_without_a_durable_armed_record(emu, tmp_path):
    template = _probe_card(tmp_path)
    for budget in [0, 1, 40, 100, 200, 300, 400, 500, 700, 900, 1200, 1600, 2400]:
        card, probe = tmp_path / f"full{budget}", tmp_path / f"probe{budget}"
        shutil.copytree(template, card)
        env = dict(EMU_CARD_DIR=card, EMU_PROBE_DIR=probe)
        assert _run(emu, {"B": card}, EMU_CARD_BYTES=budget, **env).returncode == 0
        verdicts = _probe_verdicts(probe)
        assert all(v == ["armed"] for v in verdicts.values()), (budget, verdicts)
        assert _run(emu, {"B": card}, **env).returncode == 0       # space freed: next boot is sane
        assert len(_quarantined(card)) <= 1, (budget, cl._results(card))


@needs_cc
def test_a_write_protected_card_is_left_untouched_and_runs_no_module(emu, tmp_path):
    card = _probe_card(tmp_path)
    before = cl._tree(card)
    probe = tmp_path / "probe"
    assert _run(emu, {"B": card}, EMU_READONLY=1, EMU_CARD_DIR=card, EMU_PROBE_DIR=probe).returncode == 0
    assert cl._tree(card) == before
    assert _probe_verdicts(probe) == {}


@needs_cc
def test_a_card_pulled_at_any_moment_of_boot_never_hangs_or_runs_an_unguarded_module(emu, tmp_path):
    template = _probe_card(tmp_path)
    calls = _stats(_run(emu, {"B": shutil.copytree(template, tmp_path / "c0")}, EMU_CARD_DIR=tmp_path / "c0",
                        EMU_PROBE_DIR=tmp_path / "p0"))["calls"]
    for n in range(1, calls + 1):
        card, probe = tmp_path / f"c{n}", tmp_path / f"p{n}"
        shutil.copytree(template, card)
        env = dict(EMU_CARD_DIR=card, EMU_PROBE_DIR=probe)
        assert _run(emu, {"B": card}, EMU_PULL_CALL=n, **env).returncode == 0, n
        assert all(v == ["armed"] for v in _probe_verdicts(probe).values()), n
        window = {ident for ident in IDS if _open_window(card, ident)}
        assert _run(emu, {"B": card}, **env).returncode == 0      # the card goes back in
        assert _quarantined(card) == window and len(window) <= 1, n


@needs_cc
def test_a_card_swapped_mid_boot_for_a_plain_card_is_never_written(emu, tmp_path):
    template = _probe_card(tmp_path)
    plain_template = tmp_path / "plain"
    (plain_template / "DCIM/100MSDCF").mkdir(parents=True)
    (plain_template / "DCIM/100MSDCF/DSC00001.JPG").write_bytes(b"\xff\xd8 photo")
    calls = _stats(_run(emu, {"B": shutil.copytree(template, tmp_path / "c0")}, EMU_CARD_DIR=tmp_path / "c0",
                        EMU_PROBE_DIR=tmp_path / "p0"))["calls"]
    for n in range(1, calls + 1):
        card, plain, journal = tmp_path / f"c{n}", tmp_path / f"plain{n}", tmp_path / f"j{n}"
        shutil.copytree(template, card)
        shutil.copytree(plain_template, plain)
        done = _run(emu, {"B": card}, EMU_SWAP_CALL=n, EMU_SWAP_DIR=plain, EMU_CARD_DIR=card,
                    EMU_PROBE_DIR=tmp_path / f"p{n}", EMU_JOURNAL=journal)
        assert done.returncode == 0, n
        assert cl._tree(plain) == cl._tree(plain_template), (n, sorted(cl._tree(plain)))


# ---- 3: hostile files -------------------------------------------------------------------------------------------------

@needs_cc
def test_odd_long_and_non_ascii_file_names_are_skipped_out_loud(emu, tmp_path):
    card = _probe_card(tmp_path, ("ok",))
    names = ["é.so", "日本語.so", "has space.so", ".so", "a.so.so", "dot.in.name.so", "x" * 31 + ".so",
             "y" * 32 + ".so", "z" * 59 + ".so", "w" * 60 + ".so", "v" * 120 + ".so", "u" * 251 + ".so",
             "tab\tname.so", "-dash.so", "_under.so"]
    for name in names:
        (card / "pilot" / name).write_bytes(b"not a module")
    assert _run(emu, {"B": card}, EMU_CARD_DIR=card, EMU_PROBE_DIR=tmp_path / "probe").returncode == 0
    lines = cl._boot_lines(card)
    results = cl._results(card)
    assert results["ok"][0] == "loaded"
    for name in names:
        stem = name[:-3].lower()
        valid = re.fullmatch(r"[a-z0-9_-]{1,31}", stem) is not None
        if valid:
            assert results[stem] == ("skipped", "reason=meta_missing"), name
        else:                                   # every refused name leaves a trace, however long
            assert any(line.startswith("file=") and "reason=bad_name" in line and name[:40] in line
                       for line in lines), name


@needs_cc
def test_zero_length_and_truncated_module_files_are_refused_before_dlopen(emu, tmp_path):
    card = _probe_card(tmp_path, ("ok",))
    (card / "pilot/empty.so").write_bytes(b"")
    good = cl._module(tmp_path, card, "cut.so", cl._LOG_INIT).read_bytes()
    (card / "pilot/cut.so").write_bytes(good[:200])
    assert _run(emu, {"B": card}, EMU_CARD_DIR=card, EMU_PROBE_DIR=tmp_path / "probe").returncode == 0
    results = cl._results(card)
    assert results["empty"] == ("skipped", "reason=meta_missing")
    assert results["cut"][0] in ("skipped", "failed")
    assert results["ok"][0] == "loaded"


_PAD = "__attribute__((used)) static const unsigned char pad[{size}] = {{1}};\n"


@needs_cc
@pytest.mark.parametrize("listed", ["true", "zero"])
def test_the_8_mib_total_skips_only_the_modules_past_it(emu, tmp_path, listed):
    """Also when FindFirst/FindNext report a size of 0: the loader counts the bytes it really read."""
    card = _probe_card(tmp_path, ())
    for ident in ("m1", "m2", "m3", "m4", "m5"):
        _module(tmp_path, card, f"{ident}.so", _PAD.format(size=1_900_000) + cl._LOG_INIT)
    _module(tmp_path, card, "m6.so", cl._LOG_INIT)               # small: still fits after m5 is refused
    assert sum((card / f"pilot/m{i}.so").stat().st_size for i in range(1, 6)) > 8 * 1024 * 1024
    env = {"EMU_LIST_SIZE": 0} if listed == "zero" else {}
    assert _run(emu, {"B": card}, **env).returncode == 0
    results = cl._results(card)
    assert [results[f"m{i}"][0] for i in range(1, 7)] == ["loaded"] * 4 + ["skipped", "loaded"]
    assert results["m5"] == ("skipped", "reason=too_big")


@needs_cc
def test_limits_before_reading_skip_a_huge_file_without_reading_it(emu, tmp_path):
    card = _probe_card(tmp_path, ("ok",))
    huge = card / "pilot/huge.so"
    with huge.open("wb") as stream:
        stream.truncate(64 * 1024 * 1024)                          # sparse
    done = _run(emu, {"B": card}, EMU_CARD_DIR=card, EMU_PROBE_DIR=tmp_path / "probe")
    assert done.returncode == 0 and cl._results(card)["huge"] == ("skipped", "reason=too_big")
    assert _stats(done)["read_bytes"] < 1024 * 1024                # ok.so and the guard files, never huge.so


# ---- 4: no card, late cards, the disable marker ---------------------------------------------------------------------

@needs_cc
def test_no_card_polls_a_bounded_window_and_writes_nothing(emu, tmp_path):
    done = _run(emu, {})
    assert done.returncode == 0 and _stats(done)["mount_calls"] == 3      # PILOT_PORT_POLL_ROUNDS in this build
    port = (NATIVE / "pilot_port.h").read_text()
    value = lambda name: int(re.search(rf"#define {name} (\d+)", port)[1])  # noqa: E731
    seconds = (value("PILOT_PORT_INITIAL_DELAY_NS") + value("PILOT_PORT_POLL_ROUNDS") *
               value("PILOT_PORT_POLL_INTERVAL_NS")) / 1e9
    assert seconds <= 61, seconds                                        # the camera build gives up after ~60 s


@needs_cc
@pytest.mark.parametrize("round_, loads", [(1, True), (3, True), (4, False), (0, False)])
def test_a_card_that_mounts_late_or_never(emu, tmp_path, round_, loads):
    card = _probe_card(tmp_path, ("ok",))
    before = cl._tree(card)
    journal = tmp_path / "journal"
    done = _run(emu, {"B": card}, EMU_MOUNT_ROUND=round_, EMU_JOURNAL=journal, EMU_CARD_DIR=card,
                EMU_PROBE_DIR=tmp_path / "probe")
    assert done.returncode == 0 and _stats(done)["mount_calls"] == (round_ if loads else 3)
    if loads:
        assert cl._results(card)["ok"][0] == "loaded"
        _assert_only_pilot_writes(_journal(journal))
    else:
        assert cl._tree(card) == before and not _journal(journal)


@needs_cc
def test_two_cards_where_only_the_late_one_has_pilot(emu, tmp_path):
    plain = tmp_path / "plain"
    (plain / "DCIM").mkdir(parents=True)
    card = _probe_card(tmp_path, ("ok",))
    journal = tmp_path / "journal"
    assert _run(emu, {"B": plain, "C": card}, EMU_JOURNAL=journal, EMU_CARD_DIR=card,
                EMU_PROBE_DIR=tmp_path / "probe").returncode == 0
    assert cl._tree(plain) == {"DCIM": None}
    assert cl._results(card)["ok"][0] == "loaded"
    _assert_only_pilot_writes(_journal(journal), drive="C")


@needs_cc
@pytest.mark.parametrize("marker", ["file", "dir"])
def test_the_disable_marker_runs_no_module_and_touches_no_guard(emu, tmp_path, marker):
    card = _probe_card(tmp_path)
    (card / "pilot/disable").mkdir() if marker == "dir" else (card / "pilot/disable").write_bytes(b"")
    journal, probe = tmp_path / "journal", tmp_path / "probe"
    assert _run(emu, {"B": card}, EMU_JOURNAL=journal, EMU_CARD_DIR=card, EMU_PROBE_DIR=probe).returncode == 0
    assert _probe_verdicts(probe) == {} and not (card / "pilot/state").exists()
    assert {path for _, path in _journal(journal)} <= {"B:/pilot/log.txt", "B:/pilot/loader.txt"}


# ---- 3 and 5: sanitizer fuzzing of the parsers, and patch_set under every protect failure ---------------------------

UNITS_SRC = ROOT / "tests/native/card_loader_units.c"


def _build_units(work, scan):
    out = work / ("units_scan" if scan else "units")
    sources = [s for s in cl.HOST_SRC if s != "pilot_memory.c"]          # card_loader_units.c includes it
    cl._compile(["-std=c11", "-DPILOT_PORT_SYNC", *(["-DPILOT_PORT_META_SCAN"] if scan else []), "-O1", "-Wall",
                 "-Wextra", "-Werror", "-Wno-unused-parameter", *SANITIZE, "-I", str(NATIVE),
                 *[str(NATIVE / s) for s in sources], str(UNITS_SRC), "-o", str(out)])
    return out


@pytest.fixture(scope="module")
def units(tmp_path_factory):
    if not cl.CC:
        pytest.skip("no C compiler")
    work = tmp_path_factory.mktemp("units")
    return {"camera": _build_units(work, scan=False), "host": _build_units(work, scan=True)}


def _units(binary, *args):
    done = subprocess.run([str(binary), *map(str, args)], capture_output=True, text=True, timeout=600,
                          env={"PATH": "/usr/bin:/bin", **SAN_ENV})
    assert done.returncode == 0 and done.stdout.startswith("ok "), (done.stdout + done.stderr)[-4000:]
    return done.stdout


def _elf_module(ident, json_text=b"{}"):
    """A minimal ELF64 AArch64 shared object holding only a .pilot.meta section (docs/card-layout.md)."""
    import struct
    meta = struct.pack("<10sHIIII32sI", b"PILOTMETA\0", 1, 3, 1, 88, 1, ident.encode(), len(json_text)) + json_text
    names = b"\0.shstrtab\0.pilot.meta\0"
    meta_off = 0x40
    names_off = meta_off + len(meta)
    shoff = (names_off + len(names) + 7) & ~7
    header = struct.pack("<16sHHIQQQIHHHHHH", b"\x7fELF\x02\x01\x01" + bytes(9), 3, 183, 1, 0, 0, shoff, 0, 0x40, 0,
                         0, 0x40, 3, 1)
    section = lambda name, kind, off, size: struct.pack("<IIQQQQIIQQ", name, kind, 0, 0, off, size, 0, 0, 1, 0)  # noqa: E731
    body = header + meta + names
    body += bytes(shoff - len(body))
    return body + bytes(0x40) + section(1, 3, names_off, len(names)) + section(11, 1, meta_off, len(meta))


@needs_cc
def test_the_fileinfo_reader_survives_hostile_entries(units):
    _units(units["camera"], "list", 300000, 1)


@needs_cc
@pytest.mark.parametrize("build", ["camera", "host"])
def test_the_meta_reader_survives_mutated_module_files(emu, units, tmp_path, build):
    seeds = []
    for ident in ("hello", "probe"):
        seeds.append(tmp_path / f"{ident}.so")
        seeds[-1].write_bytes(_elf_module(ident, b'{"name":"x","options":[]}'))
    if cl.ZIG.is_file():                                     # the real camera modules too
        native = cl.compile_native(cl.ZIG, tmp_path / "native")
        for name, data in native.modules.items():
            seeds.append(tmp_path / f"zig_{name}")
            seeds[-1].write_bytes(data)
    for seed in seeds[:2]:                                   # the unmutated seeds pass the reader
        meta = subprocess.run([str(emu), "--meta", str(seed), seed.stem], capture_output=True, text=True).stdout
        assert meta.strip().endswith("result=ok"), meta
    out = _units(units[build], "meta", 200000, 7, *seeds)
    assert int(re.search(r"found=(\d+)", out)[1]) > 1000     # the mutations still reach the header checks


@needs_cc
@pytest.mark.parametrize("mode", ["fuse", "retry"])
def test_the_guard_file_readers_survive_mutated_files(units, mode):
    _units(units["camera"], mode, 300000, 3)


@needs_cc
def test_patch_set_is_all_or_nothing_under_every_protect_failure(units):
    _units(units["camera"], "patch-exhaustive")
    _units(units["camera"], "patch", 300000, 5)


# ---- 7: the island, run under Unicorn on the real appFw.so bytes ----------------------------------------------------

_SENTINEL = 0x7EAD0000                     # DT_INIT's caller (ld.so's call_init) returns here
_STACK_TOP = 0x7F000000
_CALLER_SAVED = {f"x{n}" for n in range(19)}


@pytest.fixture(scope="module")
def hooked(tmp_path_factory):
    unicorn = pytest.importorskip("unicorn")
    if not (cl.ZIG.is_file() and cl.APPFW.is_file()):
        pytest.skip("needs the pinned Zig and the unpacked stock appFw.so")
    native = cl.compile_native(cl.ZIG, tmp_path_factory.mktemp("island") / "build")
    stock = cl.APPFW.read_bytes()
    return unicorn, stock, cl.compose_hook(stock, native.island, cl._layout())


def _dt_init(unicorn, appfw, dlopen_result, inner_x0=0x1234):
    """Runs appFw.so's DT_INIT from its entry to its return, as ld.so calls it. Only PT_LOAD[0]'s file bytes are
    mapped (anything past p_filesz reads as unmapped), the stack above sp holds the caller's frame, and the two calls
    DT_INIT can make are stubs that clobber every caller-saved register, as AAPCS64 allows."""
    import struct
    from unicorn import arm64_const as R
    lay = cl._layout()
    filesz = struct.unpack_from("<Q", appfw, 0x40 + 0x20)[0]
    uc = unicorn.Uc(unicorn.UC_ARCH_ARM64, unicorn.UC_MODE_ARM)
    page = 0x1000
    uc.mem_map(0, (filesz + page - 1) & ~(page - 1), unicorn.UC_PROT_READ | unicorn.UC_PROT_EXEC)
    uc.mem_write(0, appfw[:filesz])
    uc.mem_map(_STACK_TOP - 0x100000, 0x100000)
    caller_frame = bytes((i * 37 + 11) & 0xFF for i in range(0x400))
    sp = _STACK_TOP - 0x400
    uc.mem_write(sp, caller_frame)
    uc.mem_map(_SENTINEL, page, unicorn.UC_PROT_READ | unicorn.UC_PROT_EXEC)
    regs = {f"x{n}": 0x1000_0000_0000 + n for n in range(29)}
    regs.update(x0=1, x1=_STACK_TOP - 0x200, x2=_STACK_TOP - 0x100)          # argc, argv, envp
    for name, value in regs.items():
        uc.reg_write(getattr(R, f"UC_ARM64_REG_{name.upper()}"), value)
    uc.reg_write(R.UC_ARM64_REG_X29, 0x7E00_0000)
    uc.reg_write(R.UC_ARM64_REG_X30, _SENTINEL)
    uc.reg_write(R.UC_ARM64_REG_SP, sp)
    dlopen_stub = int(lay["appfw"]["dlopen_stub_va"], 0)
    inner = 0x1836878                       # DT_INIT's own call (bl at 0x1714d50)
    calls = []

    def stub(uc, address, size, _):
        if address not in (dlopen_stub, inner):
            return
        sp_now = uc.reg_read(R.UC_ARM64_REG_SP)
        x0, x1 = uc.reg_read(R.UC_ARM64_REG_X0), uc.reg_read(R.UC_ARM64_REG_X1)
        call = {"at": address, "sp": sp_now, "x1": x1, "ret": uc.reg_read(R.UC_ARM64_REG_X30)}
        if address == dlopen_stub:
            call["path"] = bytes(uc.mem_read(x0, 32)).split(b"\0", 1)[0]
        calls.append(call)
        uc.mem_write(sp_now - 0x200, b"\xcc" * 0x200)                         # the callee's own stack use
        for n in range(19):
            uc.reg_write(getattr(R, f"UC_ARM64_REG_X{n}"), 0xBAD0_0000 + n)
        uc.reg_write(R.UC_ARM64_REG_X0, dlopen_result if address == dlopen_stub else inner_x0)
        uc.reg_write(R.UC_ARM64_REG_PC, call["ret"])

    uc.hook_add(unicorn.UC_HOOK_CODE, stub)
    dt_init = int(lay["appfw"]["dt_init_va"], 0)
    uc.emu_start(dt_init, _SENTINEL, count=10_000)
    out = {name: uc.reg_read(getattr(R, f"UC_ARM64_REG_{name.upper()}")) for name in regs}
    out.update(x29=uc.reg_read(R.UC_ARM64_REG_X29), x30=uc.reg_read(R.UC_ARM64_REG_X30),
               sp=uc.reg_read(R.UC_ARM64_REG_SP), pc=uc.reg_read(R.UC_ARM64_REG_PC))
    out["caller_frame"] = bytes(uc.mem_read(sp, len(caller_frame))) == caller_frame
    return out, calls


@pytest.mark.parametrize("dlopen_result", [0x5555_0000, 0], ids=["loaded", "missing_or_failed"])
def test_the_island_returns_to_ld_so_exactly_as_stock_dt_init_does(hooked, dlopen_result):
    unicorn, stock, patched = hooked
    want, stock_calls = _dt_init(unicorn, stock, dlopen_result)
    got, calls = _dt_init(unicorn, patched, dlopen_result)
    assert [c["at"] for c in stock_calls] == [0x1836878]
    assert [c["at"] for c in calls] == [0x1836878, int(cl._layout()["appfw"]["dlopen_stub_va"], 0)]
    dl = calls[1]
    assert dl["path"] == b"/usr/lib/pilot.so" and dl["x1"] == 0x102                   # RTLD_NOW | RTLD_GLOBAL
    assert dl["sp"] % 16 == 0 and dl["sp"] == stock_calls[0]["sp"]                   # aligned, inside DT_INIT's frame
    island = int(cl._layout()["appfw"]["island"]["va"], 0)
    assert island <= dl["ret"] < island + 64                                          # returns into the island
    assert got["pc"] == want["pc"] == _SENTINEL and got["caller_frame"] and want["caller_frame"]
    for name in ["sp", "x29", "x30", *(f"x{n}" for n in range(19, 29))]:             # all a caller may rely on
        assert got[name] == want[name], name
    # x0..x18 are caller-saved; ld.so ignores DT_INIT's result.
    assert {name for name in want if name.startswith("x") and got[name] != want[name]} <= _CALLER_SAVED


def test_the_island_sits_inside_the_executable_segment_it_extends(hooked):
    import io
    from elftools.elf.elffile import ELFFile
    _, stock, patched = hooked
    lay = cl._layout()
    segs = [s for s in ELFFile(io.BytesIO(patched)).iter_segments() if s["p_type"] == "PT_LOAD"]
    first, second = segs[0], segs[1]
    island = int(lay["appfw"]["island"]["va"], 0)
    assert first["p_flags"] == 5 and first["p_vaddr"] == 0                           # R+X
    assert island + lay["island"]["bytes"] == first["p_filesz"] == first["p_memsz"]
    assert first["p_filesz"] <= second["p_offset"] and first["p_memsz"] <= second["p_vaddr"]
    assert stock[island:island + lay["island"]["bytes"]] == bytes(lay["island"]["bytes"])  # was zero padding


# ---- 7: the built AArch64 loader against the stock 6.02 libraries ----------------------------------------------------

STOCK_ROOTFS = cl.WORKSPACE / "unpacked/BODYDATA-6.02/firmware.tar_unpacked/0700_part_image/dev/nflasha7_unpacked/lib"
STOCK_GLIBC = ("libc-2.25.so", "libdl-2.25.so", "libpthread-2.25.so")


def _elf(data):
    import io
    from elftools.elf.elffile import ELFFile
    return ELFFile(io.BytesIO(data))


def _versioned_symbols(elf, defined):
    """{(name, version)} of the dynamic symbols an ELF defines (exports) or needs (imports)."""
    names = {}
    for section_name in (".gnu.version_d", ".gnu.version_r"):
        section = elf.get_section_by_name(section_name)
        if not section:
            continue
        for entry, aux in section.iter_versions():
            for item in aux:
                index = entry["vd_ndx"] if section_name == ".gnu.version_d" else item["vna_other"]
                names.setdefault(index, item.name)
    versym = elf.get_section_by_name(".gnu.version")
    out = set()
    for i, sym in enumerate(elf.get_section_by_name(".dynsym").iter_symbols()):
        if not sym.name or (sym["st_shndx"] == "SHN_UNDEF") == defined or sym["st_info"]["bind"] == "STB_LOCAL":
            continue
        index = versym.get_symbol(i).entry["ndx"] if versym else 0
        index = index & 0x7FFF if isinstance(index, int) else 1
        out.add((sym.name, names.get(index)))
    return out


@pytest.fixture(scope="module")
def built_native(tmp_path_factory):
    if not cl.ZIG.is_file():
        pytest.skip("pinned Zig not available")
    return cl.compile_native(cl.ZIG, tmp_path_factory.mktemp("native7") / "build")


def test_every_import_of_the_loader_and_modules_exists_in_stock_6_02_glibc(built_native):
    if not all((STOCK_ROOTFS / lib).is_file() for lib in STOCK_GLIBC):
        pytest.skip(f"stock 6.02 rootfs libraries not at {STOCK_ROOTFS}")
    exported = set()
    for lib in STOCK_GLIBC:
        exported |= _versioned_symbols(_elf((STOCK_ROOTFS / lib).read_bytes()), defined=True)
    for name, data in [("pilot.so", built_native.loader), *built_native.modules.items()]:
        missing = {imp for imp in _versioned_symbols(_elf(data), defined=False) if imp not in exported}
        assert not missing, (name, sorted(missing))


def test_the_loader_and_modules_have_no_executable_stack_tls_textrel_or_extra_constructors(built_native):
    allowed_relocs = {1027, 1026, 1025, 257}          # RELATIVE, JUMP_SLOT, GLOB_DAT, ABS64
    for name, data in [("pilot.so", built_native.loader), *built_native.modules.items()]:
        elf = _elf(data)
        segments = {s["p_type"]: s for s in elf.iter_segments()}
        assert "PT_GNU_STACK" in segments and not segments["PT_GNU_STACK"]["p_flags"] & 1, name   # no PF_X
        assert "PT_TLS" not in segments and "PT_INTERP" not in segments, name
        assert not any(s["p_flags"] & 1 and s["p_flags"] & 2 for s in elf.iter_segments()
                       if s["p_type"] == "PT_LOAD"), name                                     # no W+X segment
        tags = {t.entry.d_tag: t.entry.d_val for t in elf.get_section_by_name(".dynamic").iter_tags()}
        assert not {"DT_TEXTREL", "DT_RPATH", "DT_RUNPATH", "DT_INIT", "DT_FINI"} & set(tags), (name, tags)
        assert tags.get("DT_FLAGS", 0) & 0x8 and tags.get("DT_FLAGS_1", 0) & 0x1, name     # BIND_NOW: no lazy PLT
        constructors = tags.get("DT_INIT_ARRAYSZ", 0) // 8
        assert constructors == (1 if name == "pilot.so" else 0), (name, constructors)        # pilot_constructor only
        from elftools.elf.relocation import RelocationSection
        kinds = {r["r_info_type"] for s in elf.iter_sections() if isinstance(s, RelocationSection)
                 for r in s.iter_relocations()}
        assert kinds <= allowed_relocs, (name, kinds)


def test_stock_appfw_already_loads_every_library_the_loader_needs(built_native):
    if not cl.APPFW.is_file():
        pytest.skip("unpacked stock appFw.so not available")
    appfw = {t.needed for t in _elf(cl.APPFW.read_bytes()).get_section_by_name(".dynamic").iter_tags()
             if t.entry.d_tag == "DT_NEEDED"}
    loader = {t.needed for t in _elf(built_native.loader).get_section_by_name(".dynamic").iter_tags()
              if t.entry.d_tag == "DT_NEEDED"}
    assert loader <= appfw, loader - appfw         # no libpthread or libdl arrives late through dlopen



@pytest.mark.xfail(strict=True, reason="defect: Zig 0.15.2's __clear_cache has no dsb ish between ic ivau and isb")
def test_the_loader_publishes_patched_code_with_the_full_cache_barrier_sequence(built_native):
    """ARM ARM's sequence for new code: dc cvau, dsb ish, ic ivau, dsb ish, isb. Without the second dsb the isb can
    run before the invalidate completes, and another core (or this one) may still fetch the old instruction."""
    capstone = pytest.importorskip("capstone")
    text = _elf(built_native.loader).get_section_by_name(".text")
    disasm = capstone.Cs(capstone.CS_ARCH_ARM64, capstone.CS_MODE_ARM)
    barriers = [f"{i.mnemonic} {i.op_str.split(',')[0]}".strip()
                for i in disasm.disasm(text.data(), text["sh_addr"]) if i.mnemonic in ("dc", "ic", "dsb", "isb")]
    assert barriers == ["dc cvau", "dsb ish", "ic ivau", "dsb ish", "isb"], barriers

# ---- 6: the constructor the island's dlopen runs ---------------------------------------------------------------------

_CTOR_DRIVER = r'''
#include <dlfcn.h>
#include <errno.h>
#include <stdint.h>
#include <stdio.h>
#include <time.h>
#include "pilot_internal.h"
/* pilot_target.c is camera-only; the loader dylib finds these in this executable. */
PilotStatus pilot_target_locate(PilotTarget t, uint64_t va, size_t n, uintptr_t *a, struct pilot_segment *s)
{ (void)t; (void)va; (void)n; (void)a; (void)s; return PILOT_STATUS_NOT_FOUND; }
int pilot_target_protect(uintptr_t p, size_t n, int prot) { (void)p; (void)n; (void)prot; return -1; }
int main(int argc, char **argv) {
    struct timespec a, b;
    clock_gettime(CLOCK_MONOTONIC, &a);
    errno = 4242;
    void *handle = dlopen(argv[1], RTLD_NOW | RTLD_GLOBAL);
    int saved = errno;
    clock_gettime(CLOCK_MONOTONIC, &b);
    long us = (b.tv_sec - a.tv_sec) * 1000000l + (b.tv_nsec - a.tv_nsec) / 1000;
    printf("handle=%d errno=%d us=%ld\n", handle != 0, saved, us);
    if (!handle) printf("error=%s\n", dlerror());
    return 0;
}
'''


@needs_cc
@pytest.mark.parametrize("stage", ["writable", "missing"])
def test_the_constructor_returns_at_once_and_preserves_errno(tmp_path, stage):
    stage_root = tmp_path / "stage" if stage == "writable" else tmp_path / "no/such/dir"
    if stage == "writable":
        stage_root.mkdir()
        (stage_root / "pilot-runtime.log").write_text("")
    loader = tmp_path / "pilot.dylib"
    sources = [s for s in cl.HOST_SRC]                                  # without -DPILOT_PORT_SYNC: the camera entry
    cl._compile(["-std=c11", "-shared", "-fPIC", "-O1", "-Wall", "-Wextra", "-Werror", "-Wno-unused-parameter",
                 "-fvisibility=hidden", f'-DPILOT_PORT_STAGE_ROOT="{stage_root}"', "-Wl,-undefined,dynamic_lookup",
                 "-I", str(NATIVE), *[str(NATIVE / s) for s in sources], "-o", str(loader)])
    driver_src = tmp_path / "driver.c"
    driver_src.write_text(_CTOR_DRIVER)
    driver = tmp_path / "driver"
    cl._compile(["-std=c11", "-O1", "-I", str(NATIVE), str(driver_src), "-o", str(driver)])
    # macOS verifies a freshly built dylib on its first load (~150 ms whatever it holds): time the second run.
    subprocess.run([str(driver), str(loader)], capture_output=True, timeout=30)
    out = subprocess.run([str(driver), str(loader)], capture_output=True, text=True, timeout=30).stdout
    fields = dict(item.split("=", 1) for item in out.split())
    assert fields["handle"] == "1", out
    assert fields["errno"] == "4242", out                     # DT_INIT's caller sees the errno it had
    assert int(fields["us"]) < 100_000, out                   # the worker thread does the waiting, not the hook
    if stage == "writable":
        assert "pilot.so constructor entered" in (stage_root / "pilot-runtime.log").read_text()


# ---- 5: patch_set across modules, and libmpr.so arriving late ---------------------------------------------------------

_SAME_BYTES = r'''
static unsigned char stock(uint64_t va) { return (unsigned char)((va * 7u + 3u) & 0xffu); }
PilotStatus pilot_module_init(const PilotApi *a) {
    unsigned char expected[4], mine[4] = {MARK, MARK, MARK, MARK}, now[4];
    for (int i = 0; i < 4; ++i) expected[i] = stock(0x40 + i);
    PilotPatch p = {PILOT_TARGET_APPFW, 0x40, expected, mine, 4};
    PilotStatus status = a->memory->patch_set(a->memory, &p, 1);
    a->memory->read(a->memory, PILOT_TARGET_APPFW, 0x40, now, 4);
    char line[64];
    snprintf(line, sizeof line, "status=%d now=%02x%02x%02x%02x", (int)status, now[0], now[1], now[2], now[3]);
    return a->mlog->print(a->mlog, line);
}
'''

_LATE_LIBMPR = r'''
static const PilotApi *api;
static unsigned char expected[4], mine[4] = {0x5a, 0x5a, 0x5a, 0x5a};
static PilotStatus patch(void *context) {
    PilotPatch p = {PILOT_TARGET_LIBMPR, 0x30, expected, mine, 4};
    PilotStatus status = api->memory->patch_set(api->memory, &p, 1);
    char line[48];
    snprintf(line, sizeof line, "%s status=%d", (const char *)context, (int)status);
    api->mlog->print(api->mlog, line);
    return status;
}
static void *later(void *unused) {
    (void)unused;
    for (int i = 0; i < 50 && api->guard->run(api->guard, patch, "later") == PILOT_STATUS_NOT_FOUND; ++i)
        usleep(20000);
    return 0;
}
PilotStatus pilot_module_init(const PilotApi *a) {
    api = a;
    for (int i = 0; i < 4; ++i) expected[i] = (unsigned char)(((0x30 + i) * 7u + 3u) & 0xffu);
    if (patch("init") == PILOT_STATUS_NOT_FOUND) {      /* libmpr.so isn't loaded yet: try again later */
        pthread_t thread;
        if (pthread_create(&thread, 0, later, 0) != 0) return PILOT_STATUS_SYSTEM;
        pthread_detach(thread);
    }
    return PILOT_STATUS_OK;
}
'''


@needs_cc
def test_two_modules_patching_the_same_bytes_the_second_gets_a_conflict(emu, tmp_path):
    card = cl._card(tmp_path)
    for ident, mark in (("a_first", "0xa1"), ("b_second", "0xb2")):
        cl._module(tmp_path, card, f"{ident}.so", f"#define MARK {mark}\n" + _SAME_BYTES,
                   meta=cl._meta(ident, "PILOT_FEATURE_MEMORY_APPFW"))
    assert _run(emu, {"B": card}).returncode == 0
    log = lambda ident: (card / f"pilot/modules/{ident}/module.log").read_text().splitlines()[-1]  # noqa: E731
    assert log("a_first").endswith("status=0 now=a1a1a1a1")
    assert log("b_second").endswith("status=-4 now=a1a1a1a1")        # CONFLICT; the first module's bytes stay


@needs_cc
def test_a_module_can_patch_libmpr_once_it_arrives(emu, tmp_path):
    card = cl._card(tmp_path)
    cl._module(tmp_path, card, "late.so", _LATE_LIBMPR, meta=cl._meta("late", "PILOT_FEATURE_MEMORY_LIBMPR"))
    assert _run(emu, {"B": card}, EMU_LIBMPR_AFTER=3, EMU_LINGER_MS=1500).returncode == 0
    lines = [line.split(" ", 1)[1] for line in (card / "pilot/modules/late/module.log").read_text().splitlines()]
    assert lines[0] == "init status=-8"                               # NOT_FOUND, nothing written
    assert lines[-1] == "later status=0" and lines[1:-1] == ["later status=-8"] * (len(lines) - 2)
    # init's window, then one ARMED/COMPLETE window per guarded retry from the module thread
    assert cl._states(card, "late") == ["ARMED", "COMPLETE"] * len(lines)


def test_the_loader_needs_little_of_its_thread_s_stack(tmp_path):
    """The worker runs the loader and every module's init on one default-size pthread stack (glibc: RLIMIT_STACK, at
    least its 2 MiB-class default). The loader has no recursion, so the sum of all its AArch64 frames bounds its own
    use; module init and libc calls get the rest."""
    import io
    from capstone import CS_ARCH_ARM64, CS_MODE_ARM, Cs
    from elftools.elf.elffile import ELFFile
    from a7m4 import card_loader as L
    if not cl.ZIG.is_file():
        pytest.skip("pinned Zig not available")
    flags = [f for f in L._LOADER_CFLAGS if f != "-s"]                   # keep .symtab to find each function
    L._run_zig(cl.ZIG, [*flags, "-I", str(NATIVE), *(str(NATIVE / s) for s in L._LOADER_SRC),
                        "-o", str(tmp_path / "pilot.so")], cwd=tmp_path)
    data = (tmp_path / "pilot.so").read_bytes()
    elf = ELFFile(io.BytesIO(data))
    text = elf.get_section_by_name(".text")
    md = Cs(CS_ARCH_ARM64, CS_MODE_ARM)
    frames = {}
    for sym in elf.get_section_by_name(".symtab").iter_symbols():
        if sym["st_info"]["type"] != "STT_FUNC" or not sym["st_size"]:
            continue
        start = sym["st_value"] - text["sh_addr"] + text["sh_offset"]
        size = 0
        for ins in md.disasm(data[start:start + min(sym["st_size"], 64)], sym["st_value"]):
            text_ = f"{ins.mnemonic} {ins.op_str}"
            if m := re.match(r"(stp|str)\s.*\[sp, #-(0x[0-9a-f]+|\d+)\]!", text_):
                size += int(m[2], 0)
            elif m := re.match(r"sub\s+sp, sp, #(0x[0-9a-f]+|\d+)(, lsl #12)?", text_):
                size += int(m[1], 0) << (12 if m[2] else 0)
        frames[sym.name] = size
    assert len(frames) > 40 and frames.get("memory_patch_set", 0) > 0
    assert max(frames.values()) <= 4096, max(frames.items(), key=lambda kv: kv[1])
    assert sum(frames.values()) <= 16 * 1024, sum(frames.values())


# ---- round 2: a retry token clears exactly one crash ---------------------------------------------------------------

# Crashes in init only when the boot runs with EMU_CRASH=1, so one binary can be healthy or crashing.
_MAYBE_CRASH = ('PilotStatus pilot_module_init(const PilotApi *a) {\n'
                '    const char *crash = getenv("EMU_CRASH");\n'
                '    if (crash && crash[0] == \'1\') _exit(7);\n'
                '    return a->mlog->print(a->mlog, "ran");\n}\n')
TOKEN, TOKEN2 = "0123456789abcdef", "fedcba9876543210"


def _flaky_card(tmp_path, name="card"):
    card = cl._card(tmp_path, name)
    _module(tmp_path, card, "flaky.so", _MAYBE_CRASH)
    return card


def _boot(emu, card, crash, **env):
    return _run(emu, {"B": card}, EMU_CRASH=1 if crash else 0, **env).returncode


@needs_cc
@pytest.mark.parametrize("mode", ["before", "torn", "after"])
def test_a_used_retry_token_never_buys_another_crash_whatever_the_power_cut(emu, tmp_path, mode):
    template = _flaky_card(tmp_path, "template")
    assert _boot(emu, template, True) == 7                              # crash 1: ARMED
    assert _boot(emu, template, True) == 0                              # TRIPPED, quarantined
    (template / "pilot/state/flaky/retry").write_text(TOKEN)
    assert _boot(emu, template, True) == 7                              # the retry's one run: RETRY T, ARMED T, crash
    events = _stats(_run(emu, {"B": shutil.copytree(template, tmp_path / "count")}, EMU_CRASH=1))["events"]
    assert events >= 2
    for n in range(1, events + 1):
        card = shutil.copytree(template, tmp_path / f"cut{n}")
        assert _run(emu, {"B": card}, EMU_CRASH=1, EMU_CUT_EVENT=n, EMU_CUT_MODE=mode).returncode == CUT
        for _ in range(2):                                              # T is spent: the module never runs again
            assert _boot(emu, card, True) == 0, (n, (card / "pilot/state/flaky/fuse.log").read_text())
            assert cl._results(card)["flaky"][1].startswith("reason=quarantined")
    card = shutil.copytree(template, tmp_path / "fresh")                # a fresh token still buys exactly one run
    assert _boot(emu, card, True) == 0
    (card / "pilot/state/flaky/retry").write_text(TOKEN2)
    assert [_boot(emu, card, True) for _ in range(3)] == [7, 0, 0]


@needs_cc
@pytest.mark.parametrize("history", ["complete", "no_fuse_log"])
def test_a_retry_token_written_while_healthy_does_not_buy_a_second_crash(emu, tmp_path, history):
    card = _flaky_card(tmp_path)
    assert _boot(emu, card, False) == 0                                 # healthy: ARMED, COMPLETE
    if history == "no_fuse_log":
        (card / "pilot/state/flaky/fuse.log").unlink()                  # fuse.log deleted, retry left behind
    (card / "pilot/state/flaky/retry").write_text(TOKEN)                # retry pressed on a healthy module
    assert _boot(emu, card, False) == 0
    assert cl._results(card)["flaky"][0] == "loaded"
    assert [_boot(emu, card, True) for _ in range(3)] == [7, 0, 0]      # one crash, then quarantined
    assert cl._results(card)["flaky"][1].startswith("reason=quarantined")
