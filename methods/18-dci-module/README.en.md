# Method 18: DCI 4K as a card module (milestone M4, not started)

Part of the card-loader plan (`sony-a7iv-workspace/plans/card-loader.md`). Built on methods 15–17. **Nothing here is
built yet.** It gets its own planning round (scope, then interfaces) before any code.

## Goal

XAVC S-I DCI 4K (4096x2160) at 24p, 25p and 30p as a switch on the module page, on stock 6.02.

## What exists today

- `alpha-dci-0.1` unhid Sony's DCI File Format item (42) and its options (141, 202–207) in the menu lookups; whether
  the pipeline then records 4096x2160 was never tested on the camera.
- `alpha-dci-0.4` boot-looped the camera: its code ran during Sony's start-up menu setup and called Sony functions
  through a table of link-time addresses that were never relocated. A module loaded by `dlopen` is relocated by the
  loader and runs only after the card mounts, which removes that class of failure.

## Questions for its planning round

- A toggle that makes S-I 4K record DCI (plus a relabel), or unhiding Sony's DCI row as alpha-dci did.
- Which frame rates and systems (NTSC, PAL) the first version carries.
- How the module refuses combinations Sony's greying used to block (for example with open gate active).

## Checks to prove (draft)

- On the camera: a DCI clip records at 4096x2160 with the expected frame rate in its metadata; with the switch off or
  the card out the camera records stock UHD.
