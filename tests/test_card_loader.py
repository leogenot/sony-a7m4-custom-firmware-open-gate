"""Card loader (plans/card-erlla.md, milestone M1; module ABI 3, docs/card-layout.md): the native build, the start-up
hook, the stock 6.02 package end to end, and the loader's card rules on the host.

The package tests need Sony's official 6.02 DAT and Erlla's v0.1.3 DAT (not in the repo), the pinned Zig and
e2fsprogs. Set CL_FIRMWARE (directory holding BODYDATA-6.02.DAT and BODYDATA-custom-v0.1.3.DAT), CL_ZIG and CL_DEBUGFS,
or keep the workspace layout (../sony-a7iv-workspace/firmware, ../sony-a7iv-workspace/tools/zig-aarch64-macos-0.15.2/zig,
Homebrew's e2fsprogs). The host simulation needs only a C compiler.
"""
import argparse
import json
import os
import re
import shutil
import struct
import subprocess
from pathlib import Path

import pytest

from a7m4.common import ToolError, digest, sha256
from a7m4.card_loader import Native, _layout, build, compile_native, compose_hook

ROOT = Path(__file__).resolve().parents[1]
WORKSPACE = Path(os.environ.get("CL_WORKSPACE", ROOT.parent / "sony-a7iv-workspace"))
DEBUGFS = Path(os.environ.get("CL_DEBUGFS", "/opt/homebrew/opt/e2fsprogs/sbin/debugfs"))
FIRMWARE = Path(os.environ.get("CL_FIRMWARE", WORKSPACE / "firmware"))
OFFICIAL = FIRMWARE / "BODYDATA-6.02.DAT"
UPDATER_FROM = FIRMWARE / "BODYDATA-custom-v0.1.3.DAT"
KEYS = ROOT / "keys/published"
PRIVATE, PUBLIC = KEYS / "A7M4_updater_private.pem", KEYS / "A7M4_updater_public.pem"
WARM_BOOT, PART_SUM = "0700_part_image/dev/nflasha5", "0701_part_image_sum/part_image.sum"
AP15 = "0700_part_image/dev/nflasha15"
APPFW = WORKSPACE / "unpacked/BODYDATA-6.02/firmware.tar_unpacked/0700_part_image/dev/nflasha15_unpacked/lib/appFw.so"
STOCK_NFLASHA15 = WORKSPACE / "unpacked/BODYDATA-6.02/firmware.tar_unpacked/0700_part_image/dev/nflasha15"
ZIG = Path(os.environ.get("CL_ZIG", WORKSPACE / "tools/zig-aarch64-macos-0.15.2/zig"))

needs_zig = pytest.mark.skipif(not ZIG.is_file(), reason=f"pinned Zig is not at {ZIG}")
needs_appfw = pytest.mark.skipif(not APPFW.is_file(), reason=f"unpacked stock appFw.so is not at {APPFW}")
needs_build = pytest.mark.skipif(
    not (OFFICIAL.is_file() and UPDATER_FROM.is_file() and ZIG.is_file() and DEBUGFS.is_file()),
    reason="end-to-end build needs both DATs, the pinned Zig and e2fsprogs")


@pytest.fixture(scope="module")
def native(tmp_path_factory):
    if not ZIG.is_file():
        pytest.skip("pinned Zig not available")
    return compile_native(ZIG, tmp_path_factory.mktemp("native") / "build")


@needs_zig
def test_compile_native_matches_its_pins_and_stays_within_the_camera_limits(native):
    lay = _layout()
    assert isinstance(native, Native)
    assert digest(native.island) == lay["island"]["sha256"]
    assert digest(native.loader) == lay["loader"]["sha256"]
    assert set(native.modules) == set(lay["modules"]) == {"hello.so", "probe.so"}
    for name, data in native.modules.items():
        assert digest(data) == lay["modules"][name]["sha256"]


@needs_zig
def test_compile_native_island_is_the_five_instructions_and_the_path(native):
    # adr x0, path ; mov x1, #0x102 ; bl <dlopen stub> ; ldp x29,x30,[sp],#0x10 ; ret ; "/usr/lib/pilot.so"
    assert native.island[12:16] == bytes.fromhex("fd7bc1a8")      # the displaced epilogue, re-emitted (LE bytes)
    assert native.island[16:20] == bytes.fromhex("c0035fd6")      # ret
    assert native.island.endswith(b"/usr/lib/pilot.so" + bytes([0]))
    assert len(native.island) <= _layout()["appfw"]["island"]["budget_bytes"]


@needs_zig
def test_compile_native_is_reproducible(tmp_path):
    a = compile_native(ZIG, tmp_path / "a")
    b = compile_native(ZIG, tmp_path / "b")
    assert a == b


@needs_zig
def test_compile_native_refuses_a_wrong_zig_and_an_existing_workdir(tmp_path):
    fake = tmp_path / "zig"
    fake.write_bytes(b"not zig")
    with pytest.raises(ToolError) as error:
        compile_native(fake, tmp_path / "w1")
    assert error.value.code == "CL_COMPILER"
    (tmp_path / "w2").mkdir()
    with pytest.raises(ToolError):
        compile_native(ZIG, tmp_path / "w2")


_UNRESOLVED_MODULE = """
extern int not_on_the_camera(int);
extern int not_on_the_camera_either;
volatile int sink;
/* A constructor stays linked even with hidden visibility and --gc-sections, as pilot.so's does. */
__attribute__((constructor)) static void start(void) { sink = UNRESOLVED; }
int pilot_module_init(void *api) { (void)api; return UNRESOLVED; }
"""


@needs_zig
@pytest.mark.parametrize("flags", ["module", "loader"])
@pytest.mark.parametrize("reference", ["not_on_the_camera(1)", "not_on_the_camera_either"])
def test_shared_objects_with_an_unresolved_symbol_fail_to_build(tmp_path, flags, reference):
    """The camera dlopens with RTLD_NOW and logs nothing if a symbol is missing, so the build must refuse it."""
    from a7m4.card_loader import _LOADER_CFLAGS, _MODULE_CFLAGS, _run_zig
    cflags = {"module": _MODULE_CFLAGS, "loader": _LOADER_CFLAGS}[flags]
    source = tmp_path / "mod.c"
    source.write_text(_UNRESOLVED_MODULE, "utf-8")
    # The same source with the reference replaced builds, so only the missing symbol makes it fail.
    _run_zig(ZIG, [*cflags, "-DUNRESOLVED=0", str(source), "-o", str(tmp_path / "ok.so")], cwd=tmp_path)
    with pytest.raises(ToolError) as error:
        _run_zig(ZIG, [*cflags, f"-DUNRESOLVED={reference}", str(source), "-o", str(tmp_path / "bad.so")],
                 cwd=tmp_path)
    assert error.value.code == "CL_COMPILE"
    assert "not_on_the_camera" in str(error.value)


def _changed_offsets(a, b):
    return [i for i in range(len(a)) if a[i] != b[i]]


@needs_zig
@needs_appfw
def test_compose_hook_changes_only_the_branch_the_island_and_the_segment_sizes(native):
    lay = _layout()
    appfw = APPFW.read_bytes()
    out = compose_hook(appfw, native.island, lay)
    assert len(out) == len(appfw)
    hook = int(lay["appfw"]["hook"]["va"], 0)
    island_off = int(lay["appfw"]["island"]["file_offset"], 0)
    phoff = 0x40 + 0x20                       # PT_LOAD[0] phdr + p_filesz; p_memsz follows at +8
    expected = set(range(hook, hook + 4)) | set(range(island_off, island_off + len(native.island)))
    expected |= set(range(phoff, phoff + 16))
    assert set(_changed_offsets(appfw, out)) <= expected
    # The branch word and the two size fields really changed (the island area was zero -> island bytes).
    assert out[hook:hook + 4] != appfw[hook:hook + 4]
    assert out[island_off:island_off + len(native.island)] == native.island
    import struct
    assert struct.unpack_from("<Q", out, 0x40 + 0x20)[0] == island_off + len(native.island)   # p_filesz
    assert struct.unpack_from("<Q", out, 0x40 + 0x28)[0] == island_off + len(native.island)   # p_memsz


@needs_zig
@needs_appfw
def test_compose_hook_reopens_and_the_branch_targets_the_island(native):
    from elftools.elf.elffile import ELFFile
    import io, struct
    lay = _layout()
    out = compose_hook(APPFW.read_bytes(), native.island, lay)
    elf = ELFFile(io.BytesIO(out))
    seg = next(s for s in elf.iter_segments() if s["p_type"] == "PT_LOAD" and s["p_vaddr"] == 0)
    assert seg["p_filesz"] == seg["p_memsz"] == int(lay["appfw"]["island"]["file_offset"], 0) + len(native.island)
    hook = int(lay["appfw"]["hook"]["va"], 0)
    word = struct.unpack_from("<I", out, hook)[0]
    assert word & 0xFC000000 == 0x14000000                         # B (unconditional)
    delta = (word & 0x03FFFFFF)
    delta = (delta ^ 0x02000000) - 0x02000000
    assert hook + delta * 4 == int(lay["appfw"]["island"]["va"], 0)


@needs_zig
@needs_appfw
def test_compose_hook_refuses_a_non_stock_appfw(native):
    bad = bytearray(APPFW.read_bytes())
    bad[int(_layout()["appfw"]["hook"]["va"], 0)] ^= 0xFF
    with pytest.raises(ToolError) as error:
        compose_hook(bytes(bad), native.island, _layout())
    assert error.value.code in ("CL_HOOK",)


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    if not (OFFICIAL.is_file() and UPDATER_FROM.is_file() and ZIG.is_file() and DEBUGFS.is_file()):
        pytest.skip("end-to-end build inputs not available")
    out = tmp_path_factory.mktemp("build") / "out"
    args = argparse.Namespace(official=OFFICIAL, updater_from=UPDATER_FROM, zig=ZIG, debugfs=DEBUGFS,
                              private_key=PRIVATE, public_key=PUBLIC, output=out)
    report = build(args)
    return out, report


@needs_build
def test_build_outputs_a_package_that_verifies_with_the_published_key(built):
    out, report = built
    assert (out / "BODYDATA.DAT").is_file()
    assert report["verify_sd_package"]["passed"] and report["verify_sd_package"]["rsa_signature_verified"]
    assert report["warm_boot_marker"] == "WBI3"
    assert report["camera_io"] is False and report["camera_tested"] is False
    data = json.loads((out / "verification.json").read_text())
    assert data["output_sha256"] == sha256(out / "BODYDATA.DAT")


@needs_build
def test_build_changes_exactly_the_three_members_and_their_two_manifests(built):
    out, report = built
    assert set(report["changed_members"]) == {
        AP15, "0400_updater/dev/nflasha1", WARM_BOOT, PART_SUM, "0401_updater_sum/updater.sum",
    }
    assert _layout()["appfw"]["member"] == AP15


@needs_build
def test_build_appfw_differs_from_stock_only_at_the_branch_island_and_sizes(built):
    out, report = built
    lay = _layout()
    assert report["appfw"]["input_sha256"] == lay["appfw"]["input_sha256"]
    offsets = {int(r["offset"], 16) for r in report["appfw"]["changed_regions"]}
    hook = int(lay["appfw"]["hook"]["va"], 0)
    island_off = int(lay["appfw"]["island"]["file_offset"], 0)
    assert hook in offsets and island_off in offsets and 0x40 + 0x20 in offsets
    assert len(report["appfw"]["changed_regions"]) == 3


@needs_build
def test_build_card_holds_only_module_files(built):
    out, report = built
    assert report["card_layout"] == ["card/pilot/hello.so", "card/pilot/probe.so"]
    assert sorted(p.name for p in (out / "card/pilot").iterdir()) == ["hello.so", "probe.so"]


@needs_build
def test_build_usr_reopens_with_only_appfw_changed_and_pilot_so_added(built):
    import io
    from dissect.extfs import ExtFS
    from a7m4.firmware import _ext_tree, exact, tar_index
    out, report = built
    lay = _layout()
    plain = out / "work/plain.bin"                       # repack leaves the edited plaintext here
    index = tar_index(plain)
    with plain.open("rb") as stream:
        off, size = index[AP15]
        stream.seek(off)
        p15 = exact(stream, size)
    ext = ExtFS(io.BytesIO(p15))
    loader = ext.get("lib/pilot.so").open().read()
    assert digest(loader) == lay["loader"]["sha256"]
    # every stock /usr file byte-identical except appFw.so (and the new pilot.so)
    stock = ExtFS(io.BytesIO(STOCK_NFLASHA15.read_bytes()))
    a, b = _ext_tree(stock), _ext_tree(ext)
    assert set(b) - set(a) == {"lib/pilot.so"}
    differing = {p for p in a if a[p] != b.get(p)}
    assert differing == {"lib/appFw.so"}


def _diff_ranges(a_path, b_path, chunk=1 << 24):
    """[(start, end)] of the byte runs where two equal-length files differ."""
    import numpy as np
    ranges = []
    with open(a_path, "rb") as a, open(b_path, "rb") as b:
        base = 0
        while True:
            x, y = a.read(chunk), b.read(chunk)
            assert len(x) == len(y)
            if not x:
                return ranges
            for i in np.flatnonzero(np.frombuffer(x, np.uint8) != np.frombuffer(y, np.uint8)).tolist():
                if ranges and ranges[-1][1] == base + i:
                    ranges[-1][1] += 1
                else:
                    ranges.append([base + i, base + i + 1])
            base += len(x)


@needs_build
def test_build_every_plaintext_byte_that_differs_from_stock_is_intended(built, tmp_path):
    """Item 8 of the hardening list: diff the built package's plaintext against stock 6.02's, byte by byte."""
    import zlib
    from a7m4.firmware import decode, exact, tar_index
    out, report = built
    stock_plain = tmp_path / "stock.bin"
    decode(OFFICIAL, output=stock_plain)
    plain = out / "work/plain.bin"
    index = tar_index(plain)
    assert tar_index(stock_plain) == index and stock_plain.stat().st_size == plain.stat().st_size
    ranges = _diff_ranges(stock_plain, plain)
    owner = {name: (off, off + size) for name, (off, size) in index.items()}
    touched = {}
    for start, end in ranges:                                # each run lies inside one member's data
        name = next((n for n, (lo, hi) in owner.items() if lo <= start and end <= hi), None)
        assert name, f"bytes {start:#x}..{end:#x} differ outside any member's data (TAR headers, padding)"
        touched.setdefault(name, []).append((start - owner[name][0], end - owner[name][0]))
    assert set(touched) == set(report["changed_members"])

    def member(path, name):
        off, size = index[name]
        with open(path, "rb") as stream:
            stream.seek(off)
            return exact(stream, size)

    assert touched[WARM_BOOT] == [(3, 4)] and member(plain, WARM_BOOT)[:4] == b"WBI3"   # WBI2 -> WBI3, nothing else
    lay = _layout()
    assert digest(member(plain, "0400_updater/dev/nflasha1")) == lay["updater_package"]["nflasha1_member_sha256"]
    for manifest, prefix in (("0701_part_image_sum/part_image.sum", "0700_part_image/"),
                             ("0401_updater_sum/updater.sum", "0400_updater/")):
        old, new = member(stock_plain, manifest).decode().splitlines(), member(plain, manifest).decode().splitlines()
        assert len(old) == len(new)
        for before, after in zip(old, new):
            if before == after:
                continue
            fields, was = after.split(","), before.split(",")
            name = prefix + fields[10]
            assert name in report["changed_members"], name               # only rows of members that changed
            assert fields[:1] + fields[2:] == was[:1] + was[2:]           # only the CRC field moved
            assert int(fields[1], 16) == zlib.crc32(member(plain, name))  # and it is the new member's CRC


@needs_build
def test_build_is_reproducible(tmp_path):
    def run(name):
        args = argparse.Namespace(official=OFFICIAL, updater_from=UPDATER_FROM, zig=ZIG, debugfs=DEBUGFS,
                                  private_key=PRIVATE, public_key=PUBLIC, output=tmp_path / name)
        build(args)
        return (tmp_path / name / "BODYDATA.DAT").read_bytes()
    assert run("a") == run("b")




@needs_zig
def test_modules_keep_their_pilot_meta_through_strip(native):
    from elftools.elf.elffile import ELFFile
    import io
    for name, data in native.modules.items():
        section = ELFFile(io.BytesIO(data)).get_section_by_name(".pilot.meta")
        assert section is not None, name
        raw = section.data()
        magic, fmt, abi, min_loader, api_size, needs, ident, json_length = struct.unpack_from("<10sHIIII32sI", raw)
        assert (magic, fmt, abi, min_loader, api_size) == (b"PILOTMETA\0", 1, 3, 1, 88)
        assert ident.rstrip(b"\0").decode() == name.removesuffix(".so")
        meta = json.loads(raw[64:64 + json_length])
        assert meta["firmware"] == "6.02" and meta["status"] == "untested" and meta["options"] == []
        assert meta["method"] is None                             # test modules, not an Erlla method


# --- Host simulation: the loader on macOS against Fsys shims (tests/native/card_loader_emu.c) ----------------------

NATIVE = ROOT / "native/card-loader"
EMU_SRC = ROOT / "tests/native/card_loader_emu.c"
# pilot_target.c is camera-only (it needs <link.h>); the emulator supplies its two functions.
HOST_SRC = ["pilot_entry.c", "pilot_fsys.c", "pilot_fuse.c", "pilot_meta.c", "pilot_time.c", "pilot_api.c",
            "pilot_memory.c", "pilot_cp_mem.c", "pilot_module_dir.c", "pilot_module_files.c", "pilot_modules.c"]
CC = os.environ.get("CC") or shutil.which("cc") or shutil.which("clang")
needs_cc = pytest.mark.skipif(not CC, reason="no C compiler for the host simulation")


def _compile(args):
    done = subprocess.run([CC, *args], capture_output=True)
    assert done.returncode == 0, done.stderr.decode()


@pytest.fixture(scope="module")
def emu(tmp_path_factory):
    """The loader + Fsys shims, with a fresh staging root and a short, fast poll window."""
    if not CC:
        pytest.skip("no C compiler")
    work = tmp_path_factory.mktemp("emu")
    stage = work / "stage"
    stage.mkdir()
    out = work / "emu"
    _compile(["-std=c11", "-DPILOT_PORT_SYNC", "-DPILOT_PORT_META_SCAN", f'-DPILOT_PORT_STAGE_ROOT="{stage}"',
              "-DPILOT_PORT_POLL_ROUNDS=3u", "-DPILOT_PORT_POLL_INTERVAL_NS=1000000l",
              "-DPILOT_PORT_INITIAL_DELAY_NS=0l", "-DPILOT_PORT_MOUNT_RETRY_NS=0l", "-O1", "-Wall", "-Wextra",
              "-Werror", "-Wno-unused-parameter", "-I", str(NATIVE), *[str(NATIVE / s) for s in HOST_SRC],
              str(EMU_SRC), "-o", str(out)])
    return out


def _run(emu, drives, **env):
    """Boot once with `drives` ({"B": card_dir, ...}) mounted; returns the process."""
    specs = [f"{letter}={path}" for letter, path in sorted(drives.items())]
    return subprocess.run([str(emu), *specs], capture_output=True, env={"PATH": "/usr/bin:/bin", **env}, timeout=60)


def _meta(ident, needs="PILOT_FEATURE_LOG"):
    return f'PILOT_MODULE_META("{ident}", {needs}, "{{\\"name\\":\\"{ident}\\"}}");\n'


def _raw_meta(ident, abi=3, min_loader=1, api_size=88, needs="PILOT_FEATURE_LOG"):
    """A .pilot.meta header with chosen fields, for modules the loader must refuse."""
    return ("__attribute__((used, aligned(4))) static const struct { PilotMetaHeader h; char j[3]; } raw_meta = "
            f'{{{{PILOT_META_MAGIC, PILOT_META_FORMAT, {abi}u, {min_loader}u, {api_size}u, {needs}, "{ident}", 2u}}, "{{}}"}};\n')


_LOG_INIT = ('PilotStatus pilot_module_init(const PilotApi *a) {\n'
             '    a->mlog->print(a->mlog, "ran");\n    return PILOT_STATUS_OK;\n}\n')
_CRASH_INIT = 'PilotStatus pilot_module_init(const PilotApi *a) { (void)a; _exit(7); }\n'


def _module(tmp_path, card, filename, body, meta=None, folder="pilot"):
    """Compile a host module (Mach-O) to <card>/<folder>/<filename>."""
    ident = re.sub(r"\.so$", "", filename, flags=re.I).lower()
    src = tmp_path / f"src_{ident}_{abs(hash(body)) % 10**8}.c"
    src.write_text('#include "pilot.h"\n#include <pthread.h>\n#include <stdio.h>\n#include <stdlib.h>\n'
                   '#include <string.h>\n#include <unistd.h>\n' + (_meta(ident) if meta is None else meta) + body)
    target = card / folder / filename
    target.parent.mkdir(parents=True, exist_ok=True)
    _compile(["-std=c11", "-shared", "-fPIC", "-I", str(NATIVE), str(src), "-o", str(target)])
    return target


def _card(tmp_path, name="card"):
    card = tmp_path / name
    (card / "pilot").mkdir(parents=True)
    return card


def _boot_lines(card):
    """log.txt lines from the last boot, without timestamps."""
    log = card / "pilot/log.txt"
    lines = log.read_text().splitlines() if log.is_file() else []
    starts = [i for i, line in enumerate(lines) if "PILOT boot " in line]
    return [re.sub(r"^\S+Z ", "", line) for line in lines[starts[-1]:]] if starts else []


def _results(card):
    """{id: (result, rest)} from the last boot, in log order."""
    found = {}
    for line in _boot_lines(card):
        match = re.match(r"module=(\S+) result=(\S+) ?(.*)", line)
        if match:
            found[match[1]] = (match[2], match[3])
    return found


def _fuse(card, ident):
    path = card / "pilot/state" / ident / "fuse.log"
    return re.findall(r"PILOT_FUSE state=(\w+) retry=(\S+) so=[0-9a-f]{16}", path.read_text()) if path.is_file() else []


def _states(card, ident):
    return [state for state, _ in _fuse(card, ident)]


def _tree(path):
    return {str(p.relative_to(path)): (p.read_bytes() if p.is_file() else None) for p in sorted(path.rglob("*"))}


# (1) Adding a module file loads it.
@needs_cc
def test_adding_a_module_file_loads_it(emu, tmp_path):
    card = _card(tmp_path)
    _module(tmp_path, card, "mid.so", _LOG_INIT)
    assert _run(emu, {"B": card}).returncode == 0
    assert _results(card) == {"mid": ("loaded", _results(card)["mid"][1])}
    _module(tmp_path, card, "zed.so", _LOG_INIT)
    _module(tmp_path, card, "abc.so", _LOG_INIT)
    assert _run(emu, {"B": card}).returncode == 0
    results = _results(card)
    assert list(results) == ["abc", "mid", "zed"]                 # ASCII id order, found without a catalog
    assert all(result == "loaded" for result, _ in results.values())
    assert (card / "pilot/modules/zed/module.log").read_text().endswith("ran\n")
    assert not (card / "pilot/modules.json").exists()
    loader = dict(line.split("=", 1) for line in (card / "pilot/loader.txt").read_text().splitlines())
    assert loader == {"model": "a7m4", "firmware": "6.02", "abi": "3", "loader_revision": "1", "api_size": "88",
                      "features": "0x000000df", "version": "a7m4-loader-m1-abi3", "drive": "B"}


# (2) Deleting a module, or moving it to off/, skips only that module.
@needs_cc
def test_deleting_or_moving_a_module_to_off_skips_only_that_module(emu, tmp_path):
    card = _card(tmp_path)
    for ident in ("alpha", "beta", "gamma"):
        _module(tmp_path, card, f"{ident}.so", _LOG_INIT)
    (card / "pilot/beta-config").mkdir()                          # folders are ignored
    (card / "pilot/._alpha.so").write_bytes(b"\0\x05\x16\x07")    # macOS resource fork: ignored
    (card / "pilot/notes.txt").write_text("not a module")
    assert _run(emu, {"B": card}).returncode == 0
    assert list(_results(card)) == ["alpha", "beta", "gamma"]
    (card / "pilot/off").mkdir()
    (card / "pilot/beta.so").rename(card / "pilot/off/beta.so")
    (card / "pilot/gamma.so").unlink()
    assert _run(emu, {"B": card}).returncode == 0
    assert _results(card) == {"alpha": ("loaded", _results(card)["alpha"][1])}
    assert not [line for line in _boot_lines(card) if "beta" in line or "gamma" in line or "notes" in line]
    # Turning a module off keeps its data and guard folders.
    assert (card / "pilot/modules/beta").is_dir() and _states(card, "beta") == ["ARMED", "COMPLETE"]


# (3) A broken module is skipped, and fused, on its own.
@needs_cc
def test_a_crashing_module_is_fused_and_skipped_on_its_own(emu, tmp_path):
    card = _card(tmp_path)
    _module(tmp_path, card, "a_ok.so", _LOG_INIT)
    _module(tmp_path, card, "b_crash.so", _CRASH_INIT)
    _module(tmp_path, card, "c_ok.so", _LOG_INIT)
    assert _run(emu, {"B": card}).returncode == 7                 # b_crash took the camera down in init
    assert _states(card, "a_ok") == ["ARMED", "COMPLETE"]
    assert _states(card, "b_crash") == ["ARMED"]
    assert _run(emu, {"B": card}).returncode == 0
    results = _results(card)
    assert results["b_crash"] == ("skipped", "reason=quarantined fuse=tripped")
    assert results["a_ok"][0] == results["c_ok"][0] == "loaded"
    assert _states(card, "b_crash") == ["ARMED", "TRIPPED"]
    assert _states(card, "c_ok") == ["ARMED", "COMPLETE"]
    assert _run(emu, {"B": card}).returncode == 0                 # stays quarantined, no new records
    assert _results(card)["b_crash"] == ("skipped", "reason=quarantined")
    assert _states(card, "b_crash") == ["ARMED", "TRIPPED"]


@needs_cc
def test_each_kind_of_broken_module_skips_only_itself(emu, tmp_path):
    card = _card(tmp_path)
    _module(tmp_path, card, "abi2.so", _LOG_INIT, meta=_raw_meta("abi2", abi=2))
    _module(tmp_path, card, "newer.so", _LOG_INIT, meta=_raw_meta("newer", min_loader=2))
    _module(tmp_path, card, "bigapi.so", _LOG_INIT, meta=_raw_meta("bigapi", api_size=96))
    _module(tmp_path, card, "cp.so", _LOG_INIT, meta=_meta("cp", "PILOT_FEATURE_CP_MEMORY"))
    _module(tmp_path, card, "wrongid.so", _LOG_INIT, meta=_meta("other"))
    _module(tmp_path, card, "nometa.so", _LOG_INIT, meta="")
    _module(tmp_path, card, "noinit.so", "int not_init(void) { return 0; }\n")
    _module(tmp_path, card, "initerr.so", "PilotStatus pilot_module_init(const PilotApi *a) { (void)a; return -2; }\n")
    _module(tmp_path, card, "UPPER.SO", _LOG_INIT)                # FAT may list names in upper case
    _module(tmp_path, card, "zz_ok.so", _LOG_INIT)
    # Valid metadata, but not a library: the loader gets as far as dlopen.
    header = struct.pack("<10sHIIII32sI", b"PILOTMETA\0", 1, 3, 1, 88, 1, b"notlib", 2)
    (card / "pilot/notlib.so").write_bytes(header + b"{}" + bytes(64))
    (card / "pilot/Bad.Name.so").write_bytes(b"x")
    assert _run(emu, {"B": card}).returncode == 0
    assert _results(card) == {
        "abi2": ("skipped", "reason=abi_mismatch"),
        "bigapi": ("skipped", "reason=api_too_small"),
        "cp": ("skipped", "reason=needs_unsupported"),
        "initerr": ("failed", "reason=init status=-2"),
        "newer": ("skipped", "reason=loader_too_old"),
        "noinit": ("failed", "reason=init_missing"),
        "nometa": ("skipped", "reason=meta_missing"),
        "notlib": ("failed", _results(card)["notlib"][1]),
        "upper": ("loaded", _results(card)["upper"][1]),
        "wrongid": ("skipped", "reason=id_mismatch"),
        "zz_ok": ("loaded", _results(card)["zz_ok"][1]),
    }
    assert _results(card)["notlib"][1].startswith("reason=dlopen error=")
    assert "file=Bad.Name.so result=skipped reason=bad_name" in _boot_lines(card)
    # Failures the loader survived are not crashes: their guard closes, nothing is quarantined.
    for ident in ("initerr", "noinit", "notlib"):
        assert _states(card, ident) == ["ARMED", "COMPLETE"]
    for ident in ("abi2", "nometa", "wrongid"):
        assert _states(card, ident) == []                         # refused before dlopen


@needs_cc
def test_a_guarded_run_on_a_module_thread_quarantines_only_that_module(emu, tmp_path):
    card = _card(tmp_path)
    _module(tmp_path, card, "later.so", '''
static const PilotApi *api;
static PilotStatus boom(void *context) { (void)context; _exit(9); }
static void *worker(void *unused) {
    (void)unused;
    usleep(300000);   /* after the loader is done */
    api->guard->run(api->guard, boom, 0);
    return 0;
}
PilotStatus pilot_module_init(const PilotApi *a) {
    pthread_t thread;
    api = a;
    if (pthread_create(&thread, 0, worker, 0) != 0) return PILOT_STATUS_SYSTEM;
    pthread_detach(thread);
    return PILOT_STATUS_OK;
}
''')
    _module(tmp_path, card, "a_nested.so", '''
static PilotStatus work(void *context) { *(int *)context = 1; return PILOT_STATUS_OK; }
PilotStatus pilot_module_init(const PilotApi *a) {
    int ran = 0;
    PilotStatus status = a->guard->run(a->guard, work, &ran);
    return status == PILOT_STATUS_OK && ran ? PILOT_STATUS_OK : PILOT_STATUS_SYSTEM;
}
''')
    assert _run(emu, {"B": card}, EMU_LINGER_MS="2000").returncode == 9
    assert _states(card, "later") == ["ARMED", "COMPLETE", "ARMED"]   # init closed; the later run died inside
    assert _states(card, "a_nested") == ["ARMED", "COMPLETE"]         # a run inside init adds no window
    assert _run(emu, {"B": card}).returncode == 0
    assert _results(card)["later"] == ("skipped", "reason=quarantined fuse=tripped")
    assert _results(card)["a_nested"][0] == "loaded"


# (4) A plain card (DCIM, no /pilot) in one slot doesn't hide the module card in the other.
@needs_cc
@pytest.mark.parametrize("plain, modules", [("B", "C"), ("C", "B")])
def test_a_plain_card_never_hides_the_module_card(emu, tmp_path, plain, modules):
    plain_card = tmp_path / "plain"
    (plain_card / "DCIM/100MSDCF").mkdir(parents=True)
    (plain_card / "DCIM/100MSDCF/DSC00001.JPG").write_bytes(b"\xff\xd8 photo")
    before = _tree(plain_card)
    card = _card(tmp_path)
    _module(tmp_path, card, "alpha.so", _LOG_INIT)
    assert _run(emu, {plain: plain_card, modules: card}).returncode == 0
    assert _results(card)["alpha"][0] == "loaded"
    assert _boot_lines(card)[0].startswith(f"PILOT boot drive={modules} cards={modules} ")
    assert _tree(plain_card) == before                            # never claimed, never written


@needs_cc
def test_two_module_cards_load_only_the_lowest_letter(emu, tmp_path):
    first, second = _card(tmp_path, "first"), _card(tmp_path, "second")
    _module(tmp_path, first, "alpha.so", _LOG_INIT)
    _module(tmp_path, second, "beta.so", _LOG_INIT)
    before = _tree(second)
    assert _run(emu, {"B": first, "C": second}).returncode == 0
    assert _boot_lines(first)[0].startswith("PILOT boot drive=B cards=B,C ")
    assert list(_results(first)) == ["alpha"]                     # never mixes modules from two cards
    assert _tree(second) == before


@needs_cc
def test_no_module_card_writes_nothing(emu, tmp_path):
    plain = tmp_path / "plain"
    (plain / "DCIM").mkdir(parents=True)
    assert _run(emu, {"B": plain}).returncode == 0
    assert _tree(plain) == {"DCIM": None}


@needs_cc
def test_disable_blocks_every_module_on_that_card(emu, tmp_path):
    card = _card(tmp_path)
    _module(tmp_path, card, "alpha.so", _LOG_INIT)
    (card / "pilot/disable").write_text("")
    assert _run(emu, {"B": card}).returncode == 0
    assert _boot_lines(card) == [_boot_lines(card)[0]] and " gate=disable " in _boot_lines(card)[0]
    assert not (card / "pilot/state").exists() and (card / "pilot/loader.txt").is_file()


# (5) patch_set checks the old bytes first and rolls back on failure, for appFw.so and libmpr.so.
_PATCHER = '''
static unsigned char stock(uint64_t va) { return (unsigned char)((va * 7u + 3u) & 0xffu); }
static void hex(const PilotApi *a, PilotTarget target, uint64_t va, char out[16]) {
    unsigned char b[4];
    PilotStatus s = a->memory->read(a->memory, target, va, b, sizeof b);
    if (s) snprintf(out, 16, "err%d", (int)s);
    else snprintf(out, 16, "%02x%02x%02x%02x", b[0], b[1], b[2], b[3]);
}
PilotStatus pilot_module_init(const PilotApi *a) {
    const char *c = getenv("EMU_CASE");
    unsigned char e1[4], e2[4], r1[4] = {0xaa, 0xbb, 0xcc, 0xdd}, r2[4] = {0x11, 0x22, 0x33, 0x44};
    for (int i = 0; i < 4; ++i) { e1[i] = stock(0x10 + i); e2[i] = stock(0x20 + i); }
    PilotPatch p[2] = {{PILOT_TARGET_APPFW, 0x10, e1, r1, 4}, {PILOT_TARGET_LIBMPR, 0x20, e2, r2, 4}};
    if (strcmp(c, "conflict") == 0) e2[3] ^= 1;
    if (strcmp(c, "overlap") == 0) { p[1].target = PILOT_TARGET_APPFW; p[1].elf_va = 0x12; }
    if (strcmp(c, "too_long") == 0) p[1].length = PILOT_PATCH_MAX_BYTES + 1;
    if (strncmp(c, "libmpr_first", 12) == 0) { PilotPatch t = p[0]; p[0] = p[1]; p[1] = t; }
    PilotStatus status = a->memory->patch_set(a->memory, p, 2);
    char appfw[16], libmpr[16], line[160];
    hex(a, PILOT_TARGET_APPFW, 0x10, appfw);       /* memory right after the first call */
    hex(a, PILOT_TARGET_LIBMPR, 0x20, libmpr);
    PilotStatus again = a->memory->patch_set(a->memory, p, 2);
    snprintf(line, sizeof line, "case=%s status=%d again=%d appfw=%s libmpr=%s", c, (int)status, (int)again,
             appfw, libmpr);
    return a->mlog->print(a->mlog, line);
}
'''
STOCK_APPFW, STOCK_LIBMPR = (bytes((va * 7 + 3) & 0xFF for va in range(base, base + 4)).hex() for base in (0x10, 0x20))


# Each patch costs two protect calls (writable, then restored), in patch order.
@needs_cc
@pytest.mark.parametrize("case, env, status, again, appfw, libmpr", [
    ("ok", {}, 0, -4, "aabbccdd", "11223344"),
    ("conflict", {}, -4, -4, STOCK_APPFW, STOCK_LIBMPR),                       # nothing written
    ("rollback", {"EMU_PROTECT_FAIL": "3"}, -6, 0, STOCK_APPFW, STOCK_LIBMPR),  # libmpr fails; appFw put back; retry ok
    ("libmpr_first", {"EMU_PROTECT_FAIL": "3"}, -6, 0, STOCK_APPFW, STOCK_LIBMPR),  # appFw fails; libmpr put back
    ("rollback_written", {"EMU_PROTECT_FAIL": "4"}, -6, 0, STOCK_APPFW, STOCK_LIBMPR),  # written, then undone
    ("cold", {"EMU_PROTECT_FAIL": "3,4"}, -9, -9, "aabbccdd", STOCK_LIBMPR),    # the undo failed: refuse further writes
    ("libmpr_absent", {"EMU_LIBMPR": "absent"}, -8, -8, STOCK_APPFW, "err-8"),  # libmpr.so not loaded yet
    ("overlap", {}, -2, -2, STOCK_APPFW, STOCK_LIBMPR),
    ("too_long", {}, -2, -2, STOCK_APPFW, STOCK_LIBMPR),
])
def test_patch_set_is_all_or_nothing(emu, tmp_path, case, env, status, again, appfw, libmpr):
    card = _card(tmp_path)
    _module(tmp_path, card, "patcher.so", _PATCHER,
            meta=_meta("patcher", "PILOT_FEATURE_MEMORY_APPFW | PILOT_FEATURE_MEMORY_LIBMPR"))
    assert _run(emu, {"B": card}, EMU_CASE=case, **env).returncode == 0
    line = (card / "pilot/modules/patcher/module.log").read_text().splitlines()[-1]
    assert line.endswith(f"case={case} status={status} again={again} appfw={appfw} libmpr={libmpr}")


# (6) The picker's retry token clears a fuse once.
@needs_cc
def test_a_retry_token_clears_a_fuse_once(emu, tmp_path):
    card = _card(tmp_path)
    _module(tmp_path, card, "flaky.so", _CRASH_INIT)
    assert _run(emu, {"B": card}).returncode == 7
    assert _run(emu, {"B": card}).returncode == 0
    assert _results(card)["flaky"] == ("skipped", "reason=quarantined fuse=tripped")

    retry = card / "pilot/state/flaky/retry"
    retry.write_text("0123456789abcdef\n")
    assert _run(emu, {"B": card}).returncode == 7                 # loaded once more, and crashed again
    assert _fuse(card, "flaky")[-2:] == [("RETRY", "0123456789abcdef"), ("ARMED", "0123456789abcdef")]
    assert _run(emu, {"B": card}).returncode == 0                 # the same token can't clear a later crash
    assert _results(card)["flaky"] == ("skipped", "reason=quarantined fuse=tripped")

    retry.write_text("not a token")
    assert _run(emu, {"B": card}).returncode == 0
    assert _results(card)["flaky"] == ("skipped", "reason=quarantined retry=invalid")

    _module(tmp_path, card, "flaky.so", _LOG_INIT)                # fixed, then a fresh token
    retry.write_text("fedcba9876543210")
    assert _run(emu, {"B": card}).returncode == 0
    assert _results(card)["flaky"][0] == "loaded" and _results(card)["flaky"][1].endswith("fuse=retry")
    assert _fuse(card, "flaky")[-3:] == [("RETRY", "fedcba9876543210"), ("ARMED", "fedcba9876543210"),
                                         ("COMPLETE", "fedcba9876543210")]
    assert _run(emu, {"B": card}).returncode == 0                 # stays cleared on later boots
    assert _results(card)["flaky"][0] == "loaded"


@needs_cc
def test_a_torn_fuse_record_quarantines_until_a_retry(emu, tmp_path):
    card = _card(tmp_path)
    _module(tmp_path, card, "torn.so", _LOG_INIT)
    fuse = card / "pilot/state/torn/fuse.log"
    fuse.parent.mkdir(parents=True)
    fuse.write_text("PILOT_FUSE state=COMPLETE retry=- so=0000000000000000\nPILOT_FUSE state=AR")
    assert _run(emu, {"B": card}).returncode == 0
    assert _results(card)["torn"] == ("skipped", "reason=quarantined")
    (card / "pilot/state/torn/retry").write_text("00000000000000aa")
    assert _run(emu, {"B": card}).returncode == 0
    assert _results(card)["torn"][0] == "loaded"
    lines = fuse.read_text().splitlines()
    assert lines[1] == "PILOT_FUSE state=AR"                      # the torn record keeps its own line
    assert lines[2].startswith("PILOT_FUSE state=RETRY retry=00000000000000aa so=")
    assert _states(card, "torn") == ["COMPLETE", "RETRY", "ARMED", "COMPLETE"]


@needs_cc
@needs_zig
def test_the_c_reader_finds_pilot_meta_in_camera_modules(emu, native, tmp_path):
    for name, data in native.modules.items():
        path = tmp_path / name
        path.write_bytes(data)
        ident = name.removesuffix(".so")
        out = subprocess.run([str(emu), "--meta", str(path), ident], capture_output=True, text=True).stdout
        assert f"meta id={ident} abi=3 min_loader=1 min_api_size=88" in out and out.strip().endswith("result=ok")
        wrong = subprocess.run([str(emu), "--meta", str(path), "other"], capture_output=True, text=True).stdout
        assert wrong.strip().endswith("result=id_mismatch")


@needs_cc
def test_a_guard_folder_that_cant_be_made_skips_the_module_and_says_why(emu, tmp_path):
    card = _card(tmp_path)
    _module(tmp_path, card, "alpha.so", _LOG_INIT)
    (card / "pilot/state").write_text("a file where the folder goes")
    assert _run(emu, {"B": card}).returncode == 0
    assert _results(card)["alpha"] == ("skipped", "reason=fuse_write_failed")
    assert any(line.startswith("Pilot module_dir mkdir_failed path=B:/pilot/state/alpha ")
               for line in _boot_lines(card))


@needs_cc
def test_limits_skip_only_the_modules_over_them(emu, tmp_path):
    card = _card(tmp_path)
    for n in range(17):
        _module(tmp_path, card, f"m{n:02d}.so", _LOG_INIT)
    big = card / "pilot/big.so"
    big.write_bytes(bytes(2 * 1024 * 1024 + 1))                  # over 2 MiB: skipped before it is read
    assert _run(emu, {"B": card}).returncode == 0
    results = _results(card)
    assert results["big"] == ("skipped", "reason=too_big")       # "big" sorts first and still counts
    assert [ident for ident, (result, _) in results.items() if result == "loaded"] == [f"m{n:02d}" for n in range(15)]
    assert results["m15"] == results["m16"] == ("skipped", "reason=too_many")
