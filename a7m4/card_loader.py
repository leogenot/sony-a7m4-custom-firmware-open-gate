"""Stock 6.02 package with the Pilot-style card loader (plans/card-loader.md, milestone M1).

The official 6.02 DAT gains a start-up hook in /usr/lib/appFw.so, the resident loader /usr/lib/pilot.so (a port of
Himpq/Pilot's core, module ABI 2), v0.1.3's unlocked updater and the WBI3 warm-boot marker. Feature modules live on the
card under /pilot/. No camera I/O.
"""
from __future__ import annotations

import argparse
import io
import json
import struct
import subprocess
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from .common import ToolError, digest, require, sha256

_ROOT = Path(__file__).resolve().parents[1]
_NATIVE = _ROOT / "native/card-loader"

_ISLAND_SRC = "hook.S"
_LOADER_SRC = ("pilot_entry.c", "pilot_fsys.c", "pilot_time.c", "pilot_api.c", "pilot_memory.c", "pilot_cp_mem.c",
               "pilot_module_dir.c", "pilot_module_files.c", "pilot_modules.c")
_HEADERS = ("pilot.h", "pilot_internal.h", "pilot_port.h")

# Freestanding island: no libc, no PIE, fixed VA from the linker script; matches open_gate's module style.
_ISLAND_CFLAGS = ("-target", "aarch64-freestanding-none", "-mcpu=generic-neon-fp_armv8", "-mgeneral-regs-only",
                  "-mstrict-align", "-mbranch-protection=none", "-nostdlib", "-static", "-fno-builtin",
                  "-fno-stack-protector", "-ffreestanding", "-Wall", "-Wextra", "-Werror", "-Wl,-no-pie",
                  "-Wl,--build-id=none")
# Shared objects for the camera's glibc: old enough to run on the A7 IV, stripped and build-id-free for reproducibility.
_SHARED_CFLAGS = ("-target", "aarch64-linux-gnu.2.25", "-shared", "-fPIC", "-O2", "-Wall", "-Wextra", "-Werror", "-s",
                  "-Wl,--build-id=none")
# The loader exports only pilot_a6700_get_api (explicit default visibility); hide the rest.
_LOADER_CFLAGS = _SHARED_CFLAGS + ("-fvisibility=hidden",)
# Modules must export pilot_module_init, so they keep default visibility.
_MODULE_CFLAGS = _SHARED_CFLAGS

_ALLOWED_NEEDED = {"libc.so.6", "libdl.so.2", "libpthread.so.0"}
_MAX_GLIBC = (2, 25)


@dataclass(frozen=True)
class Native:
    island: bytes                   # native/card-loader/hook.S, linked at layout.json's island VA
    loader: bytes                   # /usr/lib/pilot.so
    modules: Mapping[str, bytes]    # card modules ("hello.so", "probe.so"), in modules.json order


def _layout() -> dict:
    return json.loads((_NATIVE / "layout.json").read_text("utf-8"))


def _int(value: str | int) -> int:
    return value if isinstance(value, int) else int(value, 0)


def _check_sources(lay: dict) -> dict:
    pins = lay["sources"]
    module_sources = {spec["source"] for spec in lay["modules"].values()}
    expected = {_ISLAND_SRC, *_LOADER_SRC, *_HEADERS, *module_sources}
    require(set(pins) == expected, "CL_SOURCE", "layout.json pins a different source set")
    for name, value in pins.items():
        actual = sha256(_NATIVE / name)
        require(actual == value, "CL_SOURCE", f"native/card-loader/{name}: SHA-256 {actual} is not the pinned {value}")
    return dict(pins)


def _run_zig(zig: Path, args, *, cwd: Path) -> None:
    done = subprocess.run([str(zig), "cc", *args], cwd=str(cwd), capture_output=True)
    require(done.returncode == 0, "CL_COMPILE",
            "zig cc failed:\n" + (done.stdout + done.stderr).decode("utf-8", "replace")[-4000:])


def _check_shared_elf(data: bytes, *, label: str) -> dict:
    """Require an AArch64 shared object whose NEEDED, symbol versions and TEXTREL stay within the camera's limits."""
    from elftools.elf.elffile import ELFFile
    elf = ELFFile(io.BytesIO(data))
    require(elf["e_machine"] == "EM_AARCH64" and elf["e_type"] == "ET_DYN", "CL_LINK", f"{label}: not an AArch64 .so")
    needed, textrel = [], False
    for seg in elf.iter_segments():
        if seg["p_type"] != "PT_DYNAMIC":
            continue
        for tag in seg.iter_tags():
            if tag.entry.d_tag == "DT_NEEDED":
                needed.append(tag.needed)
            elif tag.entry.d_tag == "DT_TEXTREL" or (tag.entry.d_tag == "DT_FLAGS" and tag.entry.d_val & 0x4):
                textrel = True
    require(set(needed) <= _ALLOWED_NEEDED, "CL_LINK", f"{label}: NEEDED {sorted(needed)} outside {sorted(_ALLOWED_NEEDED)}")
    require(not textrel, "CL_LINK", f"{label}: has text relocations")
    versions = set()
    section = elf.get_section_by_name(".gnu.version_r")
    if section:
        for _, aux in section.iter_versions():
            for entry in aux:
                versions.add(entry.name)
    for name in versions:
        require(name.startswith("GLIBC_"), "CL_LINK", f"{label}: non-GLIBC symbol version {name}")
        require(tuple(int(part) for part in name[len("GLIBC_"):].split(".")) <= _MAX_GLIBC, "CL_LINK",
                f"{label}: symbol version {name} is newer than GLIBC_{'.'.join(map(str, _MAX_GLIBC))}")
    exported = {s.name for s in elf.get_section_by_name(".dynsym").iter_symbols()
                if s.name and s["st_shndx"] != "SHN_UNDEF" and s["st_info"]["bind"] != "STB_LOCAL"}
    return {"needed": sorted(set(needed)), "glibc_versions": sorted(versions), "exports": exported}


def _island_linker_script(lay: dict) -> str:
    island = lay["appfw"]["island"]
    va, end = _int(island["va"]), _int(island["va"]) + _int(island["budget_bytes"])
    return ("ENTRY(island_entry)\nSECTIONS {\n"
            f" .text {va:#x} : {{ *(.text*) *(.rodata*) }}\n"
            f" ASSERT(. <= {end:#x}, \"island exceeds its {island['budget_bytes']}-byte budget\")\n"
            " /DISCARD/ : { *(.eh_frame*) *(.comment*) *(.note*) *(.bss*) *(COMMON) *(.ARM.*) }\n}\n"
            f"dlopen_stub = {_int(lay['appfw']['dlopen_stub_va']):#x};\n")


def _compile_island(zig: Path, lay: dict, workdir: Path) -> bytes:
    """Link hook.S at the island VA and return its .text; require the entry at the VA, no relocations, no undefined
    symbols, and the code within budget."""
    from elftools.elf.elffile import ELFFile
    script = workdir / "island.ld"
    script.write_text(_island_linker_script(lay), "utf-8")
    elf_path = workdir / "island.elf"
    _run_zig(zig, [*_ISLAND_CFLAGS, "-Wl,-e,island_entry", "-Wl,-T," + str(script), "-I", str(_NATIVE),
                   str(_NATIVE / _ISLAND_SRC), "-o", str(elf_path)], cwd=workdir)
    elf = ELFFile(io.BytesIO(elf_path.read_bytes()))
    require(elf["e_machine"] == "EM_AARCH64", "CL_LINK", "island: not AArch64")
    text = elf.get_section_by_name(".text")
    island = text.data()
    va = _int(lay["appfw"]["island"]["va"])
    require(text["sh_addr"] == va, "CL_LINK", f"island .text at {text['sh_addr']:#x}, not {va:#x}")
    symtab = elf.get_section_by_name(".symtab")
    entry = next((s["st_value"] for s in symtab.iter_symbols() if s.name == "island_entry"), None)
    require(entry == va, "CL_LINK", "island_entry is not at the island VA")
    require(not [s.name for s in symtab.iter_symbols() if s.name and s["st_shndx"] == "SHN_UNDEF"], "CL_LINK",
            "island has undefined symbols")
    require(not [s for s in elf.iter_sections() if s["sh_type"] in ("SHT_REL", "SHT_RELA") and s["sh_size"]],
            "CL_LINK", "island needs relocations")
    require(len(island) <= _int(lay["appfw"]["island"]["budget_bytes"]), "CL_LINK", "island exceeds its budget")
    return island


def compile_native(zig: Path, workdir: Path) -> Native:
    """Build the island (aarch64-freestanding-none), the loader and the modules (aarch64-linux-gnu.2.25, -shared)
    with the pinned Zig, and check each ELF: NEEDED within libc/libdl/libpthread, symbol versions <= GLIBC_2.25,
    no TEXTREL, pinned sources; every output must match its layout.json pin."""
    lay = _layout()
    zig, workdir = Path(zig).resolve(), Path(workdir).resolve()
    actual = sha256(zig)
    require(actual == lay["compiler"]["sha256"], "CL_COMPILER", f"Zig binary SHA-256 {actual} is not the pinned one")
    _check_sources(lay)
    require(not workdir.exists(), "EXISTS", "Choose a new native build directory")
    workdir.mkdir(parents=True, exist_ok=False)

    island = _compile_island(zig, lay, workdir)
    require(digest(island) == lay["island"]["sha256"] and len(island) == lay["island"]["bytes"], "CL_LINK",
            f"Linked island {digest(island)} is not the pinned build")

    loader_path = workdir / "pilot.so"
    _run_zig(zig, [*_LOADER_CFLAGS, "-I", str(_NATIVE), *(str(_NATIVE / s) for s in _LOADER_SRC),
                   "-o", str(loader_path)], cwd=workdir)
    loader = loader_path.read_bytes()
    loader_elf = _check_shared_elf(loader, label="pilot.so")
    require("pilot_a6700_get_api" in loader_elf["exports"], "CL_LINK", "pilot.so does not export pilot_a6700_get_api")
    require(digest(loader) == lay["loader"]["sha256"] and len(loader) == lay["loader"]["bytes"], "CL_LINK",
            f"Linked loader {digest(loader)} is not the pinned build")

    modules: dict[str, bytes] = {}
    for name, spec in lay["modules"].items():
        out = workdir / name
        _run_zig(zig, [*_MODULE_CFLAGS, "-I", str(_NATIVE), str(_NATIVE / spec["source"]), "-o", str(out)],
                 cwd=workdir)
        data = out.read_bytes()
        elf = _check_shared_elf(data, label=name)
        require("pilot_module_init" in elf["exports"], "CL_LINK", f"{name} does not export pilot_module_init")
        require(digest(data) == spec["sha256"] and len(data) == spec["bytes"], "CL_LINK",
                f"Linked module {name} {digest(data)} is not the pinned build")
        modules[name] = data
    return Native(island=island, loader=loader, modules=modules)


_PHDR = struct.Struct("<IIQQQQQQ")   # Elf64_Phdr: type, flags, offset, vaddr, paddr, filesz, memsz, align


def compose_hook(appfw: bytes, island: bytes, layout: dict) -> bytes:
    """Stock 6.02 appFw.so with DT_INIT's closing `ldp x29, x30, [sp], #0x10` (0x1714d54) turned into a B to the
    island, the island placed in the zero bytes after PT_LOAD[0], and PT_LOAD[0]'s filesz/memsz grown to cover it.
    Same length as `appfw`."""
    from elftools.elf.elffile import ELFFile
    from .feature_integration import a64_branch
    ap = layout["appfw"]
    require(digest(appfw) == ap["input_sha256"] and len(appfw) == ap["input_bytes"], "CL_HOOK",
            "appFw.so is not stock 6.02's")
    hook_va = _int(ap["hook"]["va"])
    island_off = _int(ap["island"]["file_offset"])
    island_end = island_off + len(island)
    require(0 < len(island) <= _int(ap["island"]["budget_bytes"]), "CL_HOOK", "island is empty or over budget")
    require(island_end <= _int(ap["pt_load0"]["next_segment_file_offset"]), "CL_HOOK", "island runs into the next segment")
    require(appfw[hook_va:hook_va + 4] == bytes.fromhex(ap["hook"]["word"]), "CL_HOOK",
            "0x1714d54 does not hold the expected ldp epilogue")
    require(appfw[island_off:island_end] == bytes(len(island)), "CL_HOOK", "the island range is not all zero")

    elf = ELFFile(io.BytesIO(appfw))
    phoff, phentsize = elf["e_phoff"], elf["e_phentsize"]
    require(phentsize == _PHDR.size, "CL_HOOK", "unexpected program header size")
    loads = [(i, s) for i, s in enumerate(elf.iter_segments()) if s["p_type"] == "PT_LOAD"]
    index, seg = next(((i, s) for i, s in loads if s["p_vaddr"] == 0 and s["p_offset"] == 0), (None, None))
    require(seg is not None and seg["p_flags"] == 5 and seg["p_filesz"] == _int(ap["pt_load0"]["old_filesz"]),
            "CL_HOOK", "PT_LOAD[0] is not the expected R+X segment")
    # Island VA == file offset for this segment (p_vaddr == p_offset == 0), so file offset is the new size.
    new_size = island_end

    out = bytearray(appfw)
    out[hook_va:hook_va + 4] = a64_branch(hook_va, _int(ap["island"]["va"]))
    out[island_off:island_end] = island
    phdr_off = phoff + index * phentsize
    fields = list(_PHDR.unpack_from(out, phdr_off))
    fields[5] = fields[6] = new_size   # p_filesz, p_memsz
    _PHDR.pack_into(out, phdr_off, *fields)
    result = bytes(out)
    require(len(result) == len(appfw), "CL_HOOK", "appFw.so changed size")

    check = ELFFile(io.BytesIO(result))
    reread = next(s for s in check.iter_segments() if s["p_type"] == "PT_LOAD" and s["p_vaddr"] == 0)
    require(reread["p_filesz"] == reread["p_memsz"] == new_size, "CL_HOOK", "re-read PT_LOAD[0] size is wrong")
    require(result[hook_va:hook_va + 4] == a64_branch(hook_va, _int(ap["island"]["va"])), "CL_HOOK", "branch not written")
    require(result[island_off:island_end] == island, "CL_HOOK", "island not placed")
    return result


_AP15 = "0700_part_image/dev/nflasha15"
_UPDATER = "0400_updater/dev/nflasha1"
_WARM_BOOT = "0700_part_image/dev/nflasha5"


def _updater_member(updater_from: Path, scratch: Path, lay: dict) -> bytes:
    """Decode the v0.1.3 DAT and return its unlocked updater nflasha1 member, checked against its pin."""
    from .firmware import decode, exact, tar_index
    up = lay["updater_package"]
    require(sha256(updater_from) == up["sha256"], "BASELINE", "The --updater-from DAT is not A7M4-ToolKit v0.1.3's")
    plain = scratch / "updater_plain.bin"
    initial = decode(updater_from, output=plain)
    require(initial["plaintext_sha256"] == up["plaintext_sha256"], "BASELINE", "v0.1.3 plaintext identity mismatch")
    index = tar_index(plain)
    with plain.open("rb") as stream:
        offset, size = index[_UPDATER]
        stream.seek(offset)
        member = exact(stream, size)
    require(digest(member) == up["nflasha1_member_sha256"] and len(member) == up["nflasha1_bytes"], "BASELINE",
            "v0.1.3's updater member is not the pinned one")
    return member


def build(args: argparse.Namespace) -> dict:
    """compile_native -> firmware.repack(official, edit) with edit = compose_hook -> ext_replace(appFw.so) ->
    ext_add(pilot.so) -> v0.1.3's nflasha1 (--updater-from, pinned) -> nflasha5 WBI2 -> WBI3. Writes BODYDATA.DAT,
    card/pilot/ (modules.json and the modules) and verification.json, and returns the report."""
    import tempfile
    from cryptography.hazmat.primitives import serialization
    from dissect.extfs import ExtFS
    from .firmware import OFFICIAL_SHA256, PLAIN_SHA256, ext_add, ext_replace, repack
    lay = _layout()
    official, updater_from = Path(args.official), Path(args.updater_from)
    output, debugfs = Path(args.output), Path(args.debugfs)
    require(not output.exists(), "EXISTS", "Choose a new output directory")
    require(sha256(official) == OFFICIAL_SHA256, "BASELINE", "Only the exact official A7M4 6.02 DAT is supported")
    private = serialization.load_pem_private_key(Path(args.private_key).read_bytes(), None)
    public_pem = Path(args.public_key).read_bytes()
    require(private.public_key().public_numbers() == serialization.load_pem_public_key(public_pem).public_numbers(),
            "KEY", "Package key differs from updater key")

    appfw_pin = lay["appfw"]["input_sha256"]
    with tempfile.TemporaryDirectory(prefix="a7m4-card-loader-") as temp:
        scratch = Path(temp)
        native = compile_native(args.zig, scratch / "native")
        updater_member = _updater_member(updater_from, scratch, lay)
        appfw_before = appfw_after = None

        def edit(read):
            nonlocal appfw_before, appfw_after
            p15 = read(_AP15)
            appfw_before = ExtFS(io.BytesIO(p15)).get("lib/appFw.so").open().read()
            require(digest(appfw_before) == appfw_pin, "BASELINE", "nflasha15's appFw.so is not stock 6.02's")
            appfw_after = compose_hook(appfw_before, native.island, lay)
            p15 = ext_replace(p15, "lib/appFw.so", appfw_after, appfw_pin)
            p15 = ext_add(p15, "lib/pilot.so", native.loader, debugfs=debugfs)
            stock_updater = read(_UPDATER)
            require(len(updater_member) == len(stock_updater), "SIZE",
                    "v0.1.3's updater must match stock's partition size")
            warm = read(_WARM_BOOT)
            require(warm[:4] == b"WBI2", "BASELINE", "Unexpected warm-boot marker; expected WBI2")
            return {_AP15: p15, _UPDATER: updater_member, _WARM_BOOT: b"WBI3" + warm[4:]}

        report = repack(official, output, expect=(OFFICIAL_SHA256, PLAIN_SHA256), private_key=Path(args.private_key),
                        public_key=Path(args.public_key), edit=edit)

    card = output / "card/pilot"
    card.mkdir(parents=True)
    (card / "modules.json").write_text(json.dumps({"modules": list(native.modules)}, indent=2) + "\n", "utf-8")
    for name, data in native.modules.items():
        (card / name).write_bytes(data)

    report = report | {
        "island": {"bytes": len(native.island), "sha256": digest(native.island)},
        "loader": {"path": lay["loader"]["path"], "bytes": len(native.loader), "sha256": digest(native.loader)},
        "modules": {name: {"bytes": len(data), "sha256": digest(data)} for name, data in native.modules.items()},
        "appfw": {"input_sha256": digest(appfw_before), "output_sha256": digest(appfw_after),
                  "changed_regions": _appfw_changes(appfw_before, appfw_after)},
        "updater": {"member_sha256": digest(updater_member), "trust": lay["updater_package"]["trust_evidence"]},
        "card_layout": ["card/pilot/modules.json", *(f"card/pilot/{name}" for name in native.modules)],
        "camera_io": False, "camera_tested": False,
    }
    (output / "verification.json").write_text(json.dumps(report, indent=2) + "\n", "utf-8")
    return report


def _appfw_changes(before: bytes, after: bytes) -> list[dict]:
    """The contiguous regions where the hooked appFw.so differs from stock: the branch word, the island, the sizes."""
    regions, run = [], None
    for i in range(len(before)):
        if before[i] != after[i]:
            if run and i - run[1] <= 64:
                run[1] = i + 1
            else:
                run = [i, i + 1]
                regions.append(run)
    return [{"offset": hex(s), "bytes": e - s} for s, e in regions]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    package = sub.add_parser("build", help="Build and sign the stock 6.02 card-loader BODYDATA.DAT")
    for name in ("official", "updater-from", "zig", "debugfs", "private-key", "public-key", "output"):
        package.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    report = build(args)
    print(json.dumps({k: report[k] for k in ("output_sha256", "changed_members", "island", "loader", "modules",
                                             "camera_io", "camera_tested")}, indent=2))


if __name__ == "__main__":
    main()
