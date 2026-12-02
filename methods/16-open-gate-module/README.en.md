# Method 16: open gate as a card module (milestone M2, in progress)

Part of the card-loader plan (`sony-a7iv-workspace/plans/card-loader.md`). Built on method 15: the stock 6.02 package
with the start-up hook and `/usr/lib/pilot.so`. **Nothing here is built yet.** This note fixes the scope the milestone
starts from; it gets its own planning round (scope, then interfaces) before any code.

## Goal

The open gate modes beta-0.2 ships (4K 3:2 3840x2560 and 5.7K 3:2 5760x3840, NTSC and PAL), as a module on the card
(`/pilot/open_gate.so`) on stock 6.02, instead of the fixed-address code compiled into v0.1.3's `appFw.so`.

## What exists today

- `native/open-gate/` and `a7m4/open_gate.py`: the beta implementation. It is linked at fixed addresses into a new
  section of **v0.1.3's** `appFw.so`, hooks 18 call sites, and takes over Erlla's Custom Shutter Sound page for its menu.
  None of those addresses or pages exist on stock 6.02.
- ArcaneLantern's `a7iv-open-gate-test` kit applies open gate to **stock 6.02** in RAM over USB (its README targets
  firmware 6.02). Its designs (`windows/tools/modding/designs/*.json`) list the sites and old values; the files don't
  record a firmware version, so they must be checked against stock 6.02's `appFw.so` before reuse.
- The loader gives a module `memory_read` and `memory_patch` (compare-and-swap on `appFw.so`'s mapped pages) through
  `PilotApi`, and `dlopen` relocates the module, so it holds no fixed addresses of its own.

## Verified on the Mac (2026-12-02)

- Stock 6.02's `CPAPP-B.BIN`, `av-cam.bin` and `libmpr.so` are not v0.1.3's files (different SHA-256; only
  `DMMCFG.BIN` is the same). Still, every file-backed site of beta's four presets (4K and 5.7K 3:2, NTSC and PAL) holds
  its old bytes in stock 6.02's files: `tests/test_open_gate_module.py`. The stored-record runs and the few CP runs past
  the loaded `CPAPP-B.BIN` image exist only in RAM; the module checks them before writing.
- Step 1 (`dmmwb4688_v1`) was a build-time `DMMCFG.BIN` edit in beta. The M1 package keeps `nflasha8` stock, so the
  module writes the kit's own CP RAM addresses for the same four words (`0x1f786a0`..`0x1f7871c`), as the kit does on
  stock 6.02. Their old values are in 6.02's `DMMCFG.BIN` at the design's file offsets.
- Beta's dial getter (`native_mode`, appFw `0x28ecdf8`) and `dlsym` (`0x17166a0`) have no name in stock 6.02's
  `.dynsym`. The module calls libdl's `dlsym` directly; the dial getter is an open decision.

## Questions for its planning round

- Which modes and frame rates the first version carries, and whether the movie-mode apply (alpha-movie-0.1) is in.
- How the mode is chosen before M3's menu page exists: a setting file on the card, or a fixed mode per module build.
- Whether the module applies the kit's 6.02 designs as they are, or re-derives the sites.
- What the module does when a site doesn't hold its expected old bytes (refuse and log is the default).

## Checks to prove (draft)

- On the Mac: every patch site and old value matches stock 6.02's `appFw.so`; the module builds within the camera's
  limits (as method 15's `compile_native` checks).
- On the camera: 4K and 5.7K 3:2 record with the module on the card, and stock 16:9 without it.
