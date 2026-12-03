"""Card loader (plans/card-loader.md, milestone M1): ext_add, repack, the start-up hook, the loader on the host, and the
stock 6.02 package end to end.

The package tests need Sony's official 6.02 DAT and Erlla's v0.1.3 DAT (not in the repo), the pinned Zig and
e2fsprogs. Set CL_FIRMWARE (directory holding BODYDATA-6.02.DAT and BODYDATA-custom-v0.1.3.DAT), CL_ZIG and CL_DEBUGFS,
or keep the workspace layout (../firmware, ../tools/zig-aarch64-macos-0.15.2/zig, Homebrew's e2fsprogs).
"""
import argparse
import json
import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

from a7m4.common import ToolError, digest, sha256
from a7m4.card_loader import Native, _check_shared_elf, _check_sources, _layout, build, compile_native, compose_hook
from a7m4.firmware import OFFICIAL_SHA256, PLAIN_SHA256, ext_add, repack

ROOT = Path(__file__).resolve().parents[1]
WORKSPACE = ROOT.parent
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

needs_e2fsprogs = pytest.mark.skipif(not DEBUGFS.is_file(), reason="e2fsprogs (debugfs, mke2fs) not installed")
needs_official = pytest.mark.skipif(not OFFICIAL.is_file(), reason=f"Sony's official 6.02 DAT is not at {OFFICIAL}")
needs_zig = pytest.mark.skipif(not ZIG.is_file(), reason=f"pinned Zig is not at {ZIG}")
needs_appfw = pytest.mark.skipif(not APPFW.is_file(), reason=f"unpacked stock appFw.so is not at {APPFW}")
needs_build = pytest.mark.skipif(
    not (OFFICIAL.is_file() and UPDATER_FROM.is_file() and ZIG.is_file() and DEBUGFS.is_file()),
    reason="end-to-end build needs both DATs, the pinned Zig and e2fsprogs")


@pytest.fixture
def small_ext2(tmp_path):
    """A 1 MiB ext2 image (1 KiB blocks, like the camera's /usr) holding lib/a.so, lib/b.txt and bin/tool."""
    tree = tmp_path / "tree"
    (tree / "lib").mkdir(parents=True)
    (tree / "bin").mkdir()
    (tree / "lib/a.so").write_bytes(b"\x7fELF" + bytes(3000))
    (tree / "lib/b.txt").write_text("stock\n")
    (tree / "bin/tool").write_bytes(b"#!/bin/sh\n")
    image = tmp_path / "small.ext2"
    env = {"PATH": "/usr/bin:/bin", "E2FSPROGS_FAKE_TIME": "1700000000", "SOURCE_DATE_EPOCH": "1700000000"}
    subprocess.run([str(DEBUGFS.with_name("mke2fs")), "-q", "-t", "ext2", "-b", "1024", "-N", "64",
                    "-E", "root_owner=0:0", "-U", "00000000-0000-0000-0000-000000000001", "-d", str(tree),
                    str(image), "1024"], check=True, env=env, capture_output=True)
    return image.read_bytes()


def _read(image, path):
    import io
    from dissect.extfs import ExtFS
    node = ExtFS(io.BytesIO(image)).get(path)
    return node.inode, node.open().read()


@needs_e2fsprogs
def test_ext_add_writes_a_root_owned_executable_and_keeps_every_other_file(small_ext2, tmp_path):
    payload = os.urandom(5000)
    out = ext_add(small_ext2, "lib/new.so", payload, debugfs=DEBUGFS)
    assert len(out) == len(small_ext2)
    inode, data = _read(out, "lib/new.so")
    assert data == payload
    assert (stat.S_IFMT(inode.i_mode), stat.S_IMODE(inode.i_mode), inode.i_uid, inode.i_gid) == (stat.S_IFREG, 0o755, 0, 0)
    for path in ("lib/a.so", "lib/b.txt", "bin/tool"):
        assert _read(out, path)[1] == _read(small_ext2, path)[1]
    (tmp_path / "out.ext2").write_bytes(out)
    e2fsck = subprocess.run([str(DEBUGFS.with_name("e2fsck")), "-fn", str(tmp_path / "out.ext2")], capture_output=True)
    assert e2fsck.returncode == 0, e2fsck.stdout


@needs_e2fsprogs
def test_ext_add_is_reproducible(small_ext2):
    payload = b"loader" * 1000
    assert ext_add(small_ext2, "lib/new.so", payload, debugfs=DEBUGFS) == ext_add(small_ext2, "lib/new.so", payload,
                                                                                   debugfs=DEBUGFS)


@needs_e2fsprogs
@pytest.mark.parametrize("path, code", [("lib/a.so", "EXISTS"), ("nope/new.so", "EXTFS"), ("lib/../x.so", "EXTFS"),
                                        ("new.so", "EXTFS"), ("lib/b.txt/x", "EXTFS")])
def test_ext_add_refuses_existing_or_bad_paths(small_ext2, path, code):
    with pytest.raises(ToolError) as error:
        ext_add(small_ext2, path, b"x", debugfs=DEBUGFS)
    assert error.value.code == code


@needs_e2fsprogs
def test_ext_add_refuses_a_file_that_does_not_fit(small_ext2):
    with pytest.raises(ToolError) as error:
        ext_add(small_ext2, "lib/big.so", os.urandom(2 << 20), debugfs=DEBUGFS)   # zeros would become holes
    assert error.value.code == "DEBUGFS"


def _wbi3(read):
    old = read(WARM_BOOT)
    return {WARM_BOOT: b"WBI3" + old[4:]}


def _repack(tmp_path, edit, **overrides):
    args = dict(expect=(OFFICIAL_SHA256, PLAIN_SHA256), private_key=PRIVATE, public_key=PUBLIC, edit=edit)
    return repack(overrides.pop("source", OFFICIAL), tmp_path / "out", **(args | overrides))


@needs_official
def test_repack_changes_only_the_edited_members_and_their_manifest(tmp_path):
    report = _repack(tmp_path, _wbi3)
    assert set(report["changed_members"]) == {WARM_BOOT, PART_SUM}
    assert report["warm_boot_marker"] == "WBI3" and report["camera_io"] is False
    assert report["verify_sd_package"]["passed"] and report["verify_sd_package"]["rsa_signature_verified"]
    assert report["output_sha256"] == sha256(tmp_path / "out/BODYDATA.DAT")
    assert not (tmp_path / "out/work/original.bin").exists()


def test_repack_refuses_another_source_and_an_existing_output(tmp_path):
    fake = tmp_path / "fake.DAT"
    fake.write_bytes(b"not a package")
    with pytest.raises(ToolError) as error:
        _repack(tmp_path, _wbi3, source=fake)
    assert error.value.code == "BASELINE"
    (tmp_path / "out").mkdir()
    with pytest.raises(ToolError) as error:
        _repack(tmp_path, _wbi3)
    assert error.value.code == "EXISTS"


@needs_official
def test_repack_refuses_a_public_key_that_is_not_the_signing_key(tmp_path):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    other = tmp_path / "other.pem"
    other.write_bytes(rsa.generate_private_key(public_exponent=65537, key_size=2048).public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo))
    with pytest.raises(ToolError) as error:
        _repack(tmp_path, _wbi3, public_key=other)
    assert error.value.code == "KEY" and not (tmp_path / "out").exists()


@needs_official
@pytest.mark.parametrize("edit, code", [
    (lambda read: {WARM_BOOT: read(WARM_BOOT) + b"x"}, "SIZE"),
    (lambda read: {WARM_BOOT: read(WARM_BOOT)}, "DIFF"),
    (lambda read: {PART_SUM: read(PART_SUM)}, "TAR"),
    (lambda read: {"0110_backup/no-such-member": b""}, "TAR"),
    (lambda read: {"0111_backup_sum/backup.sum": bytes(len(read("0111_backup_sum/backup.sum")))}, "MANIFEST"),
], ids=["resized", "unchanged", "manifest", "missing", "unmanaged"])
def test_repack_refuses_edits_it_cannot_carry(tmp_path, edit, code):
    with pytest.raises(ToolError) as error:
        _repack(tmp_path, edit)
    assert error.value.code == code
    assert not (tmp_path / "out/BODYDATA.DAT").exists()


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
    assert set(native.modules) == set(lay["modules"]) == {"hello.so", "probe.so", "open_gate.so", "menu.so", "dci.so",
                                                         "cine_ei_probe.so", "cine_ei.so", "hd_probe.so"}
    assert list(native.modules) == list(lay["modules"])          # modules.json order
    for name, data in native.modules.items():
        assert digest(data) == lay["modules"][name]["sha256"]


@needs_zig
def test_open_gate_module_exports_only_its_init_and_needs_only_libc_libdl_libpthread(native):
    elf = _check_shared_elf(native.modules["open_gate.so"], label="open_gate.so")
    assert elf["exports"] == {"pilot_module_init"}          # beta's og_* code stays hidden inside the module
    assert elf["needed"] == ["libc.so.6", "libdl.so.2", "libpthread.so.0"]
    assert elf["glibc_versions"] == ["GLIBC_2.17"]


@needs_zig
def test_menu_module_exports_only_its_init_and_needs_only_libc_libdl(native):
    elf = _check_shared_elf(native.modules["menu.so"], label="menu.so")
    assert elf["exports"] == {"pilot_module_init"}          # its callbacks are reached through the leaf, not by name
    assert set(elf["needed"]) <= {"libc.so.6", "libdl.so.2"}
    order = list(_layout()["modules"])
    assert order.index("open_gate.so") + 1 == order.index("menu.so")   # loaded after open gate


@needs_zig
def test_dci_module_exports_only_its_init_and_needs_only_libc_libdl(native):
    elf = _check_shared_elf(native.modules["dci.so"], label="dci.so")
    assert elf["exports"] == {"pilot_module_init"}
    assert set(elf["needed"]) <= {"libc.so.6", "libdl.so.2"}
    order = list(_layout()["modules"])
    assert order.index("menu.so") + 1 == order.index("dci.so")   # loaded after menu.so


@needs_zig
def test_cine_ei_modules_export_only_their_init_and_need_only_libc(native):
    """M5 route B: the probe, then cine_ei.so, after dci.so (tests/test_cine_ei_module.py runs it on the host)."""
    order = list(_layout()["modules"])
    assert order[order.index("dci.so") + 1:order.index("cine_ei.so") + 1] == ["cine_ei_probe.so", "cine_ei.so"]
    for name in order[order.index("dci.so") + 1:order.index("cine_ei.so") + 1]:
        elf = _check_shared_elf(native.modules[name], label=name)
        assert elf["exports"] == {"pilot_module_init"} and set(elf["needed"]) == {"libc.so.6"}, name


@needs_zig
def test_hd_probe_module_comes_after_the_cine_modules_and_needs_only_libc_libdl_libpthread(native):
    """M6: the read-only HD probe, after cine_ei.so (tests/test_hd_probe_module.py runs it on the host). libdl for
    libsencore's DMA functions, as open_gate.so; libpthread for its watch thread."""
    order = list(_layout()["modules"])
    assert order[order.index("cine_ei.so") + 1:] == ["hd_probe.so"]
    elf = _check_shared_elf(native.modules["hd_probe.so"], label="hd_probe.so")
    assert elf["exports"] == {"pilot_module_init"}
    assert set(elf["needed"]) <= {"libc.so.6", "libdl.so.2", "libpthread.so.0"}


def test_check_sources_pins_every_file_a_module_includes():
    lay = _layout()
    assert "../open-gate/og_mem.c" in lay["modules"]["open_gate.so"]["includes"]
    lay["sources"]["../open-gate/og_mem.c"] = "0" * 64
    with pytest.raises(ToolError) as error:
        _check_sources(lay)
    assert error.value.code == "CL_SOURCE"
    lay = _layout()
    del lay["sources"]["modules/open_gate/og_module.h"]
    with pytest.raises(ToolError):
        _check_sources(lay)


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
def test_build_writes_every_pinned_module_to_the_card_in_manifest_order(built):
    out, report = built
    lay = _layout()
    card = out / "card/pilot"
    assert json.loads((card / "modules.json").read_text()) == {
        "modules": ["hello.so", "probe.so", "open_gate.so", "menu.so", "dci.so", "cine_ei_probe.so",
                    "cine_ei.so", "hd_probe.so"]}
    assert sorted(p.name for p in card.iterdir()) == sorted(["modules.json", *lay["modules"]])
    for name, spec in lay["modules"].items():
        assert sha256(card / name) == spec["sha256"] == report["modules"][name]["sha256"]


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


@needs_build
def test_build_is_reproducible(tmp_path):
    def run(name):
        args = argparse.Namespace(official=OFFICIAL, updater_from=UPDATER_FROM, zig=ZIG, debugfs=DEBUGFS,
                                  private_key=PRIVATE, public_key=PUBLIC, output=tmp_path / name)
        build(args)
        return (tmp_path / name / "BODYDATA.DAT").read_bytes()
    assert run("a") == run("b")


# --- Host simulation (Check 4): the ported loader on macOS against the Fsys shims ------------------------------------

NATIVE = ROOT / "native/card-loader"
EMU_SRC = ROOT / "tests/native/card_loader_emu.c"
LOADER_SRC = ["pilot_entry.c", "pilot_fsys.c", "pilot_time.c", "pilot_api.c", "pilot_cp_mem.c",
              "pilot_module_dir.c", "pilot_module_files.c", "pilot_modules.c"]   # pilot_memory.c skipped: needs <link.h>
CC = os.environ.get("CC") or shutil.which("cc") or shutil.which("clang")
needs_cc = pytest.mark.skipif(not CC, reason="no C compiler for the host simulation")

_OK_MODULE = '#include "pilot.h"\nPilotStatus pilot_module_init(const PilotApi *a){\n' \
             '  if (a && a->mlog && a->mlog->print) a->mlog->print(a->mlog, "ran");\n  return PILOT_STATUS_OK;\n}\n'
_CRASH_MODULE = '#include "pilot.h"\n#include <unistd.h>\n' \
                'PilotStatus pilot_module_init(const PilotApi *a){ (void)a; _exit(7); }\n'


def _compile(args):
    done = subprocess.run([CC, *args], capture_output=True)
    assert done.returncode == 0, done.stderr.decode()


def _host_module(tmp_path, card, name, body):
    src = tmp_path / f"{name}.c"
    src.write_text(body)
    _compile(["-std=c11", "-shared", "-fPIC", "-I", str(NATIVE), str(src), "-o", str(card / "pilot" / f"{name}.so")])


def _build_emu(tmp_path):
    """Compile the loader + emu into tmp_path/emu with a fresh staging root and a short, fast poll window."""
    stage = tmp_path / "stage"
    stage.mkdir()
    emu = tmp_path / "emu"
    _compile(["-std=c11", "-DPILOT_PORT_SYNC", f'-DPILOT_PORT_STAGE_ROOT="{stage}"', "-DPILOT_PORT_POLL_ROUNDS=3u",
              "-DPILOT_PORT_POLL_INTERVAL_NS=1000000l", "-DPILOT_PORT_INITIAL_DELAY_NS=0l",
              "-DPILOT_PORT_MOUNT_RETRY_NS=0l", "-O1", "-Wall", "-Wextra", "-Wno-unused-parameter", "-I", str(NATIVE),
              *[str(NATIVE / s) for s in LOADER_SRC], str(EMU_SRC), "-rdynamic", "-o", str(emu)])
    return emu


def _card(tmp_path, modules, *, disable=False):
    card = tmp_path / "card"
    (card / "pilot").mkdir(parents=True)
    if modules is not None:
        (card / "pilot" / "modules.json").write_text(json.dumps({"modules": modules}))
    if disable:
        (card / "pilot" / "disable").write_text("")
    return card


def _loading_order(card):
    import re
    log = (card / "pilot" / "log.txt").read_text() if (card / "pilot" / "log.txt").is_file() else ""
    return re.findall(r"name=(\S+) Pilot module loading", log)


def _last_fuse(card):
    import re
    fuse = card / "pilot" / "fuse.log"
    states = re.findall(r"PILOT_FUSE state=(\w+) package=\w+", fuse.read_text()) if fuse.is_file() else []
    return states[-1] if states else None


@needs_cc
def test_host_modules_load_in_manifest_order(tmp_path):
    emu = _build_emu(tmp_path)
    card = _card(tmp_path, ["c_mod.so", "a_mod.so", "b_mod.so"])
    for name in ("c_mod", "a_mod", "b_mod"):
        _host_module(tmp_path, card, name, _OK_MODULE)
    assert subprocess.run([str(emu), str(card)]).returncode == 0
    assert _loading_order(card) == ["c_mod.so", "a_mod.so", "b_mod.so"]
    assert _last_fuse(card) == "COMPLETE"


@needs_cc
def test_host_disable_marker_blocks_every_module(tmp_path):
    emu = _build_emu(tmp_path)
    card = _card(tmp_path, ["a_mod.so"], disable=True)
    _host_module(tmp_path, card, "a_mod", _OK_MODULE)
    assert subprocess.run([str(emu), str(card)]).returncode == 0
    assert _loading_order(card) == []
    runtime_log = (tmp_path / "stage" / "pilot-runtime.log").read_text()
    assert "PILOT_GATE=closed reason=pilot/disable" in runtime_log


@needs_cc
def test_host_crash_in_init_arms_then_trips_and_the_set_is_skipped(tmp_path):
    emu = _build_emu(tmp_path)
    card = _card(tmp_path, ["x_mod.so"])
    _host_module(tmp_path, card, "x_mod", _CRASH_MODULE)
    first = subprocess.run([str(emu), str(card)])
    assert first.returncode != 0                      # the module crashed the loader in init
    assert _last_fuse(card) == "ARMED"
    loaded_after_first = _loading_order(card)
    second = subprocess.run([str(emu), str(card)])
    assert second.returncode == 0                     # the loader survived
    assert _last_fuse(card) == "TRIPPED"              # the quarantine tripped
    assert _loading_order(card) == loaded_after_first  # the quarantined set was not loaded again
    assert "quarantined" in (card / "pilot" / "log.txt").read_text()


@needs_cc
def test_host_no_card_for_the_whole_poll_window_loads_nothing(tmp_path):
    emu = _build_emu(tmp_path)
    empty = tmp_path / "empty"                          # a drive with no /pilot and no /DCIM
    empty.mkdir()
    assert subprocess.run([str(emu), str(empty)]).returncode == 0
    assert not (empty / "pilot" / "log.txt").exists()
