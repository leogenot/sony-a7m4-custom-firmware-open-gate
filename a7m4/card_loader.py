"""Stock 6.02 package with the Pilot-style card loader (plans/card-loader.md, milestone M1).

The official 6.02 DAT gains a start-up hook in /usr/lib/appFw.so, the resident loader /usr/lib/pilot.so (a port of
Himpq/Pilot's core, module ABI 2), v0.1.3's unlocked updater and the WBI3 warm-boot marker. Feature modules live on the
card under /pilot/. No camera I/O.
"""
from __future__ import annotations

import argparse
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Native:
    island: bytes                   # native/card-loader/hook.S, linked at layout.json's island VA
    loader: bytes                   # /usr/lib/pilot.so
    modules: Mapping[str, bytes]    # card modules ("hello.so", "probe.so"), in modules.json order


def compile_native(zig: Path, workdir: Path) -> Native:
    """Build the island (aarch64-freestanding-none), the loader and the modules (aarch64-linux-gnu.2.25, -shared)
    with the pinned Zig, and check each ELF: NEEDED within libc/libdl/libpthread, symbol versions <= GLIBC_2.25,
    no TEXTREL, pinned sources."""
    raise NotImplementedError("card loader M1: compile_native")


def compose_hook(appfw: bytes, island: bytes, layout: dict) -> bytes:
    """Stock 6.02 appFw.so with DT_INIT's closing `ldp x29, x30, [sp], #0x10` (0x1714d54) turned into a B to the
    island, the island placed in the zero bytes after PT_LOAD[0], and PT_LOAD[0]'s filesz/memsz grown to cover it.
    Same length as `appfw`."""
    raise NotImplementedError("card loader M1: compose_hook")


def build(args: argparse.Namespace) -> dict:
    """compile_native -> firmware.repack(official, edit) with edit = compose_hook -> ext_replace(appFw.so) ->
    ext_add(pilot.so) -> v0.1.3's nflasha1 (--updater-from, pinned) -> nflasha5 WBI2 -> WBI3. Writes BODYDATA.DAT,
    card/pilot/ (modules.json and the modules) and verification.json, and returns the report."""
    raise NotImplementedError("card loader M1: build")
