# Roadmap

Where this repository is going: Erlla's A7 IV features as card modules on stock firmware 6.02 (see the
[README](README.md)). Each step is tested on a camera before the next one starts. [FEATURES.md](FEATURES.md) has the
status of every feature.

## M1: the loader

Bring the card loader to `main`. It is written and tested on a computer, not yet on a camera.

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

A simple screen on the camera to turn modules on and off, so you don't need a computer to add or delete files.

## M2: main-app-only modules

The features that only touch the main app ([FEATURES.md](FEATURES.md)):

- **13:** the rest of the popup suppression (the NTSC/PAL start-up popup).
- **14:** skip the card speed-class check for movies.
- **04:** third-party batteries: show the percentage, drop the caution.

## M3: open gate module

Open gate 4K 3:2 and 5.7K 3:2 at 24p/25p as a card module, from the module on the
[`card-loader-open-gate`](https://github.com/leogenot/sony-a7m4-custom-firmware-open-gate/tree/card-loader-open-gate)
branch. The 60p modes wait for M4.

## M4: research: image processor and encoder

Most of Erlla's features change the image processor's program (CP) or the video encoder's (av-cam). Find out whether a
module loaded from the card can safely run code on them or change them in memory, and how to undo it with a cold start.

## M5: heavy modules

If M4 works, port the CP and encoder features one at a time: custom LUTs, aspect ratios, sounds, white balance, lens
AF, the other open-gate and oversampled modes, 3D LUTs and display calibration.

## Withdrawn build

**`alpha-dci-0.4` bootlooped a camera. Never install it.** Its tag is kept for history only; its release has been
removed.
