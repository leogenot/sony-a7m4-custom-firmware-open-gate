# Roadmap

> [!IMPORTANT]
> **Closed.** This project has stopped and none of the steps below will be built. Use
> [Erlla's firmware](https://github.com/Erlla/sony-a7m4-custom-firmware) instead (see the [README](README.md)).

Where this repository is going: Erlla's A7 IV features as card modules on stock firmware 6.02 (see the
[README](README.md)). Each step is tested on a camera before the next one starts. [FEATURES.md](FEATURES.md) has the
status of every feature.

| Step | What | Flashes anything? |
|---|---|---|
| [M1](#m1-the-loader) | The card loader | Yes: the loader (once) |
| [First module and picker](#pilot-style-first-module) | 4:2:2 popup module, feature picker | No |
| [M1b](#m1b-cp-helper) | Image-processor (CP) helper | Yes: the CP helper (once) |
| [M1c](#m1c-encoder-helper) | Encoder (av-cam) helper | Yes: the encoder helper (once) |
| [M2](#m2-main-app-only-modules) | Main-app-only modules | No |
| [M3](#m3-open-gate-module) | Open gate module | No |
| [M5](#m5-helper-based-modules) | Modules that use the helpers | No |

## M1: the loader

Bring the card loader to `main`. It is written and tested on a computer, not yet on a camera.

- First the module contract: the module ABI, the card layout and the picker API
  ([draft #22](https://github.com/leogenot/sony-a7m4-custom-firmware-open-gate/pull/22)). Then the loader PR.
- Port the loader from the
  [`card-loader`](https://github.com/leogenot/sony-a7m4-custom-firmware-open-gate/tree/card-loader) branch: the
  start-up hook in `appFw.so`, the resident `pilot.so`, the unlocked updater and the warm-boot marker.
- The loader finds the module files in the card folder by itself, so turning a feature on or off is adding or deleting
  one file. No list file to edit.
- Card-slot fix: read the card from the drive the A7 IV actually uses. The loader still polls the A6700's drive order,
  which is a guess for this camera.
- On the camera: the loader starts on every power-on, and with no card the camera behaves as stock.

## Pilot-style first module

A small module in the style of Pilot's own: hide the "XAVC HS 4:2:2 10bit needs an appropriate environment" playback
popup (from method 13). It is the first real module, and it proves a main-app module works end to end.

## Feature picker

A simple app for your computer (`.dmg` for macOS, `.exe` for Windows) that shows the modules and copies the ones you
pick to the card folder, so you don't have to manage the files by hand.

## M1b: CP helper

Port [Pilot](https://github.com/Himpq/Pilot)'s image-processor helper (`targets/a6700/cp/uipc_v4/`, GPLv3) to the
A7 IV 6.02 CP program (`CPAPP-B.BIN`). It is a small, generic handler flashed once into free space in the CP
program. On request from a card module it writes patch bytes into the CP's code and makes the CP run the new code;
by itself it changes nothing. It starts only after the loader has passed its camera test.

- Research found that the A7 IV CP has everything Pilot's helper needs: the same message route and send functions,
  free space for the handler, and a compatible memory setup. It installs with the normal signed update, with no
  extra step.
- Before the first install: a package that restores the stock CP program, and a `cp-check` read-back that confirms
  the installed helper is what we built.
- The risk that remains: a bad CP program is recoverable through the Fastboot backup, which includes it, unless it
  stops the camera from starting far enough to reach the updater.

With the CP helper, these become card modules (M5): methods 08, 16 and 17, and the CP parts of 05, 07 and 10.
Method 18 too, as its CP side is CP code only, once card modules can also patch `libObj.so`; method 06 (sounds), whose
sound store moves to the card; and method 20 (exposure waveform).

## M1c: encoder helper

The same idea for the video encoder (`av-cam.bin`): a small, generic helper flashed once that patches the encoder's
code on request. Pilot has no encoder helper, so this is new work. It starts after M1b has passed its camera test.

- Research found no blocker: the encoder has a message channel the helper can hook and free space for it. Two things
  must be proven on the camera: the way the helper makes the encoder run new code (the encoder is a 64-bit core, and
  the CP helper's method doesn't apply), and a safe way back.
- Before the first install: a package that restores the stock encoder program, a read-back of its flash partition
  (`nflasha3`), and a confirmed way to recover a camera whose encoder hangs at start-up. Erlla's
  [Fastboot backup](methods/00-sd-recovery/README.en.md) does not include that partition.

The encoder helper is needed for method 12 (uncropped 4K 60p), the open gate 60p modes (11), and one part of method
15 (3.5K oversampled HD). Method 12 also needs card modules to be able to patch `libInfraAvbbc.so`.

## What flashed helpers mean for "stock"

The loader, the CP helper and the encoder helper are the only flashed pieces. Each is small and generic, and stays
the same however many modules you use: features live on the card, not in flash.

**Card out, battery out, cold start = stock** still holds: with no card, no module runs, so the helpers stay
installed but do nothing, and the camera behaves as stock 6.02. A helper's stock restore package, or a full reflash
of stock 6.02, removes it.

The helpers use the same free space in the CP and encoder programs as Erlla's flashed features, so our card build and
Erlla's flashed build can't be installed on the same camera.

## M2: main-app-only modules

The features that only touch the main app ([FEATURES.md](FEATURES.md)):

- **13:** the rest of the popup suppression (the NTSC/PAL start-up popup).
- **14:** skip the card speed-class check for movies.
- **04:** third-party batteries: show the percentage, drop the caution.

## M3: open gate module

Open gate 4K 3:2 and 5.7K 3:2 at 24p/25p as a card module, from the module on the
[`card-loader-open-gate`](https://github.com/leogenot/sony-a7m4-custom-firmware-open-gate/tree/card-loader-open-gate)
branch. The 60p modes need the encoder helper (M1c) and come with M5.

## M5: helper-based modules

Port the CP and encoder features one at a time, each tested on the camera:

- **With the CP helper (M1b):** custom LUTs (08), native 3D LUTs (16), 5.8K oversampled PAL 50p (17), display
  calibration (18), custom sounds (06), the exposure waveform (20), and the CP parts of lens AF (05), aspect ratios (07)
  and white balance (10).
- **With the encoder helper too (M1c):** uncropped 4K 60p (12), 3.5K oversampled HD (15), and the open gate 60p modes
  (11).

What a feature saves moves to its module's folder on the card. FL2/FL3 (03) stays flash-only unless it is rebuilt to
work from memory, because it writes colour data to the CP's separate NOR flash ([FEATURES.md](FEATURES.md)).

## Not placed yet

**USB-C SSD recording (19)** changes no CP or encoder code, but it needs a background program running from boot and
patches to two system libraries that card modules can't reach today. It needs research before it gets a step
([FEATURES.md](FEATURES.md), note on 19).

## Withdrawn build

**`alpha-dci-0.4` bootlooped a camera. Never install it.** Its tag is kept for history only; its release has been
removed.
