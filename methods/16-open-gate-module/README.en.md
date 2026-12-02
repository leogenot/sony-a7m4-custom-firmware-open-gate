# Method 16: open gate as a card module (milestone M2, not started)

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

## Questions for its planning round

- Which modes and frame rates the first version carries, and whether the movie-mode apply (alpha-movie-0.1) is in.
- How the mode is chosen before M3's menu page exists: a setting file on the card, or a fixed mode per module build.
- Whether the module applies the kit's 6.02 designs as they are, or re-derives the sites.
- What the module does when a site doesn't hold its expected old bytes (refuse and log is the default).

## Checks to prove (draft)

- On the Mac: every patch site and old value matches stock 6.02's `appFw.so`; the module builds within the camera's
  limits (as method 15's `compile_native` checks).
- On the camera: 4K and 5.7K 3:2 record with the module on the card, and stock 16:9 without it.
