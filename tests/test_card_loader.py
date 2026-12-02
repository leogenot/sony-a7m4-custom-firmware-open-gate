"""Card loader (plans/card-loader.md, milestone M1): ext_add, repack, the start-up hook, the loader on the host, and the
stock 6.02 package end to end.

The package tests need Sony's official 6.02 DAT and Erlla's v0.1.3 DAT (not in the repo), the pinned Zig and
e2fsprogs. Set CL_FIRMWARE (directory holding BODYDATA-6.02.DAT and BODYDATA-custom-v0.1.3.DAT), CL_ZIG and CL_DEBUGFS,
or keep the workspace layout (../firmware, ../tools/zig-aarch64-macos-0.15.2/zig, Homebrew's e2fsprogs).
"""
import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

from a7m4.common import ToolError
from a7m4.firmware import ext_add

ROOT = Path(__file__).resolve().parents[1]
WORKSPACE = ROOT.parent
DEBUGFS = Path(os.environ.get("CL_DEBUGFS", "/opt/homebrew/opt/e2fsprogs/sbin/debugfs"))

needs_e2fsprogs = pytest.mark.skipif(not DEBUGFS.is_file(), reason="e2fsprogs (debugfs, mke2fs) not installed")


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
