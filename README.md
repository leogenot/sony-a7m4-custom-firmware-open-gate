# Sony A7 IV card modules on stock firmware 6.02

> [!IMPORTANT]
> **This project has stopped.** Use [Erlla's firmware](https://github.com/Erlla/sony-a7m4-custom-firmware) instead. I now
> contribute there directly, for example
> [Shutter Angle with exact exposure](https://github.com/Erlla/sony-a7m4-custom-firmware/pull/130), [BIG6 Menu](https://github.com/Erlla/sony-a7m4-custom-firmware/pull/132) and
> [Waveform Position, Size and Smoothing](https://github.com/Erlla/sony-a7m4-custom-firmware/pull/129). Report issues and suggest
> features on [Erlla's repository](https://github.com/Erlla/sony-a7m4-custom-firmware/issues).
>
> This repository stays online for reference only and will not be updated. The card loader and feature picker were
> never tested on a camera.

Erlla's custom features for the Sony A7 IV (ILCE-7M4), rebuilt as **card modules** that run on Sony's stock firmware
6.02.

The idea comes from [Pilot](https://github.com/Himpq/Pilot): the camera gets one small start-up loader, flashed once.
Every feature is a module file in a single folder on the SD card. Add a file to turn a feature on; delete it to turn
the feature off. The [feature picker](#feature-picker) does this for you.

This repository is a fork of [Erlla/sony-a7m4-custom-firmware](https://github.com/Erlla/sony-a7m4-custom-firmware).
All of Erlla's methods, tools and documentation are here unchanged; this page, [FEATURES.md](FEATURES.md) and
[ROADMAP.md](ROADMAP.md) are the only additions.

> [!CAUTION]
> **Stopped before any camera test. Nothing on this layout has been tested on a camera.** There is no download.
> Don't flash anything from this repository unless you can recover the camera over USB (see [Safety](#safety)).

[Features](FEATURES.md) · [Roadmap](ROADMAP.md) · [Feature picker](#feature-picker) · [Safety](#safety) · [Credits and licences](#credits-and-licences) ·
[Older flashed builds](#older-flashed-builds) · [Disclaimer](#disclaimer-and-limitation-of-liability)

## Status

- **Loader:** written and tested on a computer (build, signature, file layout, crash fuse), not yet on a camera. The
  code is in [`native/card-loader`](native/card-loader), and its [method page](methods/15-card-loader/README.en.md)
  says how to build the package ([ROADMAP.md](ROADMAP.md), M1).
- **Modules:** none ready. [FEATURES.md](FEATURES.md) lists each of Erlla's features and whether it can become a card
  module.

## Feature picker

A small desktop app, for macOS (Apple silicon) and Windows, that sets up the SD card. It reads and writes only the
card and never talks to the camera. The card layout it follows is in [docs/card-layout.md](docs/card-layout.md).

- **Choose card…** picks the SD card.
- Each feature under **Ready** has a switch, and a menu when it has options. Off moves the module to `pilot/off/` on
  the card, so you can switch it back on later. Options go in the module's own `pilot/modules/<id>/config.txt`, never
  in the camera's settings.
- **Save to card** writes your changes. They take effect the next time the camera starts from cold.
- **Put loader update on card** copies the loader's `BODYDATA.DAT` to the card. Put the card in slot 1 and install it
  from the camera's **Menu → Setup → Version**.

No modules or loader update ship with it yet, so for now it lists the planned features only.

**Download.** Each run of the [Picker workflow](https://github.com/leogenot/sony-a7m4-custom-firmware-open-gate/actions/workflows/picker.yml)
keeps `A7IV-Card-Features.dmg` and `A7IV-Card-Features.exe` as artifacts, and a release tag also attaches them to the
release.

**First open.** Both files are unsigned, so the system warns you the first time:

- **macOS:** open the `.dmg` and drag the app to Applications, then open it. When macOS says it can't verify the app,
  click **Done**, open **System Settings → Privacy & Security**, scroll down and click **Open Anyway** next to
  A7IV-Card-Features, then confirm. macOS remembers the choice.
- **Windows:** when SmartScreen shows "Windows protected your PC", click **More info**, then **Run anyway**.

**From a checkout:** `python -m pip install ".[picker]"`, then `python -m picker.app`. Add `--card <folder>` to open
a card folder directly, or `--modules <folder>` to offer module files you built. `python picker/build.py` (with the
`picker-build` extra) builds the `.dmg` or `.exe` for the system it runs on.

## Safety

**What gets flashed.** The loader package starts from Sony's official 6.02 `BODYDATA.DAT` and changes only three
things ([method](methods/15-card-loader/README.en.md)):

- **A resident loader.** `appFw.so` gains a ~40-byte start-up hook that loads `/usr/lib/pilot.so`; `pilot.so` then
  reads the module files from the card.
- **An unlocked updater.** The updater is replaced with Erlla's v0.1.3 updater, which accepts packages signed with
  the [published key](keys/published/README.md). Stock 6.02's updater accepts only Sony-signed packages.
- **A warm-boot marker.** The marker goes from `WBI2` to `WBI3`, so the camera can't resume from a stock RAM snapshot
  that skips the hook.

Everything else in the package is stock 6.02, apart from the checksum lists that cover these changes.

**Turning it off.** Take the card out, take the battery out, put the battery back and switch on. With no card the
loader loads nothing, so the camera behaves as stock 6.02. The flashed loader and updater stay installed; only a
full reflash of stock 6.02 removes them.

**Later flashed pieces.** Steps M1b and M1c will add two more small, generic flashed pieces: a CP (image-processor)
helper and an encoder helper. Each is installed as its own step, with a restore package ready first, and does nothing
until a card module asks it to, so a cold start without the card is still stock ([ROADMAP.md](ROADMAP.md)).

**Before you flash, have a working USB recovery path.** The loader sits in the camera's read-only system image and
can't remove itself. If it breaks start-up, the way back is Erlla's Fastboot route: a Multi-port flashing cable with
an RP2040-Zero boot bridge, then [SD update recovery](methods/00-sd-recovery/README.en.md) (see
[wiring](docs/wiring.en.md) and [setup](docs/setup.en.md)). Check that it works on your camera, with a full backup,
before you install anything.

## Credits and licences

- **[Erlla/sony-a7m4-custom-firmware](https://github.com/Erlla/sony-a7m4-custom-firmware)** (GPLv3): the base of this
  repository and the source of every feature. Erlla's own README is here as [README.en.md](README.en.md) (English) and
  [upstream in Chinese](https://github.com/Erlla/sony-a7m4-custom-firmware/blob/d6d8d1c4f067d039a69ec7a38395cd999bfba93d/README.md).
- **[xcsilent/a7iv-video-extensions](https://github.com/xcsilent/a7iv-video-extensions)** (Apache-2.0): the 3D LUT
  and 5.8K PAL 50p work that Erlla ported, credited in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
- **[ArcaneLantern/a7iv-open-gate-test](https://github.com/ArcaneLantern/a7iv-open-gate-test)**: open-gate ideas used
  by the earlier flashed builds.
- **[Himpq/Pilot](https://github.com/Himpq/Pilot)** (GPLv3): the design of the card loader, the source of its
  resident core, and the image-processor (CP) helper planned for M1b ([ROADMAP.md](ROADMAP.md)).
- **[Himpq/FireHydrant](https://github.com/Himpq/FireHydrant)** (MIT): Pilot's A6700 firmware research, the
  reference for the CP helper and for the encoder research behind M1c.

Erlla's work builds on research from these projects, credited in Erlla's
[acknowledgements](README.en.md#acknowledgements):

| Project | What it contributed |
|---|---|
| [YuuLuo/a7c2-camera-tools](https://github.com/YuuLuo/a7c2-camera-tools) | Research and approach for installing without Fastboot. |
| [DavidBuchanan314/ILCE-7M4-RE](https://github.com/DavidBuchanan314/ILCE-7M4-RE) | Serial boot, the RP2040 bridge, the Fastboot payload and eMMC access. |
| [QAQLeonard/a7c2-fl23-research](https://github.com/QAQLeonard/a7c2-fl23-research) | FL2 / FL3 parameters and installation research. |
| [Hearts-Ace/sony-a7r5-custom-firmware](https://github.com/Hearts-Ace/sony-a7r5-custom-firmware) | Native colour parameters, grid lifecycle, LUT fitting and synthetic dense-chart research, support with the training method, and the original exposure waveform V2 and histogram level overlay that Erlla ported (method 20). |
| [751K/sony-look-bridge](https://github.com/751K/sony-look-bridge) | Sony Edit RAW-development operators and the Creative Look matrix and gamma, used for the M4 computer model. |
| [Sumu559/sony-a7m4-tool-mac](https://github.com/Sumu559/sony-a7m4-tool-mac) | The Apple Silicon macOS port of the M4 camera tool. |
| [nolan2628/ZVE10-Plugin](https://github.com/nolan2628/ZVE10-Plugin) | UI layout and interaction design reference for the LCD colour calibration workbench (method 18). |
| [DavidBuchanan314/fwtool.py](https://github.com/DavidBuchanan314/fwtool.py/tree/a7iv) and [ma1co/fwtool.py](https://github.com/ma1co/fwtool.py) | Firmware container formats and extraction. |
| [ma1co/Sony-PMCA-RE](https://github.com/ma1co/Sony-PMCA-RE) | Sony camera protocols and firmware research. |
| [q19032/Sony-firmware-unpacker](https://github.com/q19032/Sony-firmware-unpacker) | Firmware decryption and key derivation research. |
| [DavidBuchanan314/Sony-ILCE-7M4-Linux](https://github.com/DavidBuchanan314/Sony-ILCE-7M4-Linux) | Platform Linux reference source. |

The full list of sources, their roles and licences is in the [reference register](REFERENCES.md) and the
[third-party notices](THIRD_PARTY_NOTICES.md).

This repository is licensed under the [GNU GPLv3](LICENSE) (GPL-3.0-only), with earlier MIT material under its
[historical licence](LICENSE-MIT-LEGACY). See Erlla's
[disclaimer and licensing](README.en.md#disclaimer-and-licensing) for the details.

## Older flashed builds

Before the move to card modules, this repository published flashed builds of Erlla's v0.1.3 with open gate added.
They stay available, but they are no longer developed:

- [Beta 0.1](https://github.com/leogenot/sony-a7m4-custom-firmware-open-gate/releases/tag/beta-0.1): open gate (4K
  3:2, 5.7K 3:2) in the firmware.
- [Beta 0.2](https://github.com/leogenot/sony-a7m4-custom-firmware-open-gate/releases/tag/beta-0.2): Beta 0.1 plus
  the Custom LUT screens in English.
- Their source, the old `main`, is on the
  [`archive/flashed-v0`](https://github.com/leogenot/sony-a7m4-custom-firmware-open-gate/tree/archive/flashed-v0)
  branch.

Never install `alpha-dci-0.4`: it bootlooped a camera. Its tag is kept for history only
([ROADMAP.md](ROADMAP.md#withdrawn-build)).

## Disclaimer and limitation of liability

This is experimental, unofficial software, provided **"as is", with no warranty of any kind**. Flashing a camera can
brick it, destroy photos, videos, settings or calibration, and void the warranty. You use everything here at your own
risk; the authors and contributors accept no liability for any damage, loss or cost. This project is not affiliated
with, authorized or endorsed by Sony. Sections 15 and 16 of the [GPLv3](LICENSE) apply.
