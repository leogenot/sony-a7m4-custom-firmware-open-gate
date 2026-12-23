# Card layout and module contract

The rules the card loader (`/usr/lib/pilot.so`), the card modules and the desktop feature picker share. The C side is
[`native/card-loader/pilot.h`](../native/card-loader/pilot.h) (module ABI 3). The Python side is
[`a7m4/card.py`](../a7m4/card.py) and [`a7m4/module_meta.py`](../a7m4/module_meta.py). Each rule below has one owner,
and everything else asks that owner.

## Card tree

```text
<card root>/
├─ BODYDATA.DAT                staged loader update (picker). The camera's Version menu reads it from the slot 1 card.
└─ pilot/                      makes a card a module card. Only the picker or the user creates it.
   ├─ <id>.so                  module, on. The loader loads every one.
   ├─ off/<id>.so              module, off. The loader never reads off/.
   ├─ disable                  optional, any content: the loader loads nothing from this card.
   ├─ log.txt                  loader log: card choice, then one line per module per boot.
   ├─ loader.txt               loader, rewritten each boot: what ran (see below).
   ├─ update.txt               picker: what BODYDATA.DAT is, when it staged one.
   ├─ state/<id>/fuse.log      loader only: that module's crash guard records.
   ├─ state/<id>/retry         picker only: a retry token.
   └─ modules/<id>/            the module's data folder (PilotApi.file, get_module_dir).
      ├─ config.txt            options: the picker writes, the module reads.
      ├─ module.log            the module's log (PilotApi.mlog).
      └─ …                     anything else the module keeps.
```

The staged module copies and the loader's pre-card log stay on the camera's scratch filesystem,
`/tmp_wbshd/pilot/`. A staged copy is never used when the card file is gone.

**Ids.** A module id matches `[a-z0-9_-]{1,31}`. The file is `<id>.so`, and the id in its `.pilot.meta` must equal
the file stem. FAT may report names in upper case: the loader lowercases before it matches.

## Who writes what

| Path | Writer | Readers |
| --- | --- | --- |
| `pilot/<id>.so`, `pilot/off/<id>.so` | picker (moves between the two), or the user | loader (`pilot/` only), picker |
| `pilot/disable` | the user | loader, picker |
| `pilot/log.txt`, `pilot/loader.txt` | loader | picker |
| `pilot/state/<id>/fuse.log` | loader | picker |
| `pilot/state/<id>/retry` | picker | loader |
| `pilot/modules/<id>/config.txt` | picker; a module may rewrite its own (an in-camera menu) | that module, and modules that read a sibling's options |
| `pilot/modules/<id>/module.log` | that module | picker |
| `pilot/update.txt`, `BODYDATA.DAT` | picker | picker, the camera's Version menu |

Turning a module off moves only `<id>.so`. Its `modules/<id>/` and `state/<id>/` stay, so turning it back on keeps
its options and any quarantine.

## Card selection (loader)

1. Each poll round, list the mounted drives with `Fsys_GetMountDrives`. If it can't be resolved, try the letters in
   `PILOT_PORT_DRIVE_LETTERS`.
2. Claim only a drive where `X:/pilot` exists. A card with only `DCIM` is never claimed and never written, so a
   plain card in one slot can't hide the module card in the other. The loader never creates `X:/pilot`.
3. If two cards hold `pilot/`, take the slot 1 card when the slot of each drive is known, otherwise the lowest
   letter. Log both drives.
4. A claimed card's `disable` stops loading. The loader doesn't fall back to the other card, and never mixes
   modules from two cards.
5. Polling stops once a card is claimed, or after the poll window (about 60 s).

## Discovery (loader)

1. List `X:/pilot/*` with `Fsys_FindFirst`/`Fsys_FindNext`. Keep regular files named `<id>.so`. Ignore folders
   (including `off/`), dot-files such as macOS `._x.so`, and every other name.
2. Sort by id in ASCII order and load in that order. Modules must not depend on load order: one that needs a
   sibling's options reads that sibling's `config.txt`.
3. Limits: 16 modules, 2 MiB per module, 8 MiB in total. Anything over a limit is skipped and logged.
4. **One module's failure skips only that module**: a bad name, a bad or mismatched `.pilot.meta`, a quarantine, a
   staging or dlopen error, a missing `pilot_module_init`, or a non-OK init status. Each gets one log line, then the
   loader moves on. Only `disable`, an unreadable card, or a failed card selection stops everything.
5. dlopen uses `RTLD_NOW | RTLD_LOCAL`. Modules look up only Sony's exports with `dlsym(RTLD_DEFAULT, …)`, never
   each other's. Handles stay open until power-off, including after a failed init.

## Crash guard (loader-owned, per module)

The guard is keyed by **module id**, not by the file's hash. Replacing, moving, or reconfiguring a module keeps its
quarantine. Only a retry clears it.

`pilot/state/<id>/fuse.log` is append-only. Each line is one record:

```text
PILOT_FUSE state=ARMED|COMPLETE|TRIPPED|RETRY retry=<token or -> so=<fnv64 of the staged .so, 16 hex>
```

- The loader writes **ARMED** before dlopen and **COMPLETE** after `pilot_module_init` returns.
  `PilotApi.guard->run(work, ctx)` does the same around later work (threads, callbacks).
- **At boot**, a module whose latest record is ARMED (the camera died inside a guarded window) gets a **TRIPPED**
  record and is skipped. A module whose latest record is TRIPPED, or unreadable, stays skipped.
- **Retry.** The picker writes a fresh random token to `state/<id>/retry`: exactly 16 lowercase hex digits, no
  line end. At boot, if that token
  differs from the `retry=` value in the latest record, the loader appends `RETRY retry=<token>` and loads the
  module. A token already recorded does nothing, so one retry can't bypass a later crash. A module that isn't
  quarantined carries the current token into that boot's records, so a token written while it's healthy can't clear
  its next crash. A torn last line keeps the token of the newest readable one.
- The `so=` hash is for diagnosis only.
- A crash outside any guarded window isn't attributed. A battery pull while ARMED quarantines a healthy module, and
  a retry clears it.
- COMPLETE is written as soon as `pilot_module_init` returns. A thread or callback the module started that crashes
  the camera later is outside the window, so the module loads again on the next boot. Modules guard such work with
  `guard->run`. Otherwise, `pilot/disable` or taking the card out recovers the camera.

## `.pilot.meta` (module metadata)

Each module embeds one `.pilot.meta` ELF section with `PILOT_MODULE_META(id, needs, json)`. The loader reads it from
the staged file's bytes before dlopen, and the picker reads it with pyelftools. Nobody runs module code to read it.

The section starts with a 64-byte little-endian header, `PilotMetaHeader`:

| Offset | Field | Type | Rule |
| --- | --- | --- | --- |
| 0 | `magic` | `char[10]` | `PILOTMETA\0` |
| 10 | `format` | `u16` | `1` |
| 12 | `abi` | `u32` | must equal the loader's `PILOT_ABI_VERSION` (3) |
| 16 | `min_loader` | `u32` | loader's `PILOT_LOADER_REVISION` must be ≥ this |
| 20 | `min_api_size` | `u32` | loader's `sizeof(PilotApi)` must be ≥ this |
| 24 | `needs` | `u32` | `PILOT_FEATURE_*` bits; must be a subset of the loader's `feature_flags` |
| 28 | `id` | `char[32]` | NUL-terminated id; equals the file stem |
| 60 | `json_length` | `u32` | bytes of JSON that follow at offset 64 |

The JSON is UTF-8, one object:

```json
{
  "name": "Hide popups",
  "method": 13,
  "status": "untested",
  "firmware": "6.02",
  "options": [
    {"key": "hs10bit", "title": "XAVC HS 4:2:2 playback message", "type": "bool", "default": "on"},
    {"key": "mode", "title": "Open gate", "type": "enum", "choices": ["off", "4k", "5.7k"], "default": "off"},
    {"key": "delay", "title": "Delay (s)", "type": "int", "min": 0, "max": 10, "default": "2"}
  ]
}
```

- `method` is the Erlla method number, or `null`.
- `status` is `untested` or `camera-tested`.
- `firmware` is the stock firmware the patches were made for.
- `type` is `bool` (values `on`/`off`), `enum`, or `int`.
- Every `default` is written the way it would appear in `config.txt`.

The installed feature list is the set of `.so` files in `pilot/` and `pilot/off/`. There is no separate catalog to
keep in sync.

**Compatibility.** The picker compares a module's header with `loader.txt` and shows compatible, incompatible, or
unknown (no `loader.txt` yet), naming the boot it came from. It refuses to turn on a module that is known to be
incompatible. The loader makes the final call at boot.

## `config.txt` (options)

- ASCII only, at most 1 KiB, one `key=value` per line with LF line ends. CRLF is accepted on read.
- No sections, comments, quotes, or blank values.
- Keys match `[a-z0-9_]{1,31}`; values match `[A-Za-z0-9._-]{1,31}`.
- A missing file, or a missing key, means that option's default.
- A duplicate key, an unknown key, a value outside the option's schema, or an unreadable file: the module applies
  nothing and logs `result=refused` with the reason.
- The picker validates against the module's `.pilot.meta` schema. It writes the keys in schema order to a temporary
  file next to `config.txt`, then replaces `config.txt` and reads it back.
- Options take effect at the next cold start. Changing options never turns a module on and never clears a quarantine.

```text
mode=4k
hs10bit=on
```

## `loader.txt` and `update.txt`

Both use `config.txt`'s `key=value` form, except that a value may be up to 127 printable ASCII characters with no
spaces, since a sha256 or a version string doesn't fit in 31. `loader.txt` describes the loader that ran on the last boot with this card.
It doesn't prove what is flashed now.

```text
model=a7m4
firmware=6.02
abi=3
loader_revision=1
api_size=88
features=0x000000df
version=<PILOT_PORT_VERSION_STRING>
drive=B
```

`update.txt` describes only the staged package: `version`, `sha256`, `abi`, `loader_revision`.

## Preparing a card and adding modules (picker)

`CardPicker.prepare()` creates `pilot/` and `pilot/off/` on a fresh card. The loader never creates `pilot/`, so this
is how a plain card becomes a module card. Preparing a card that already has them changes nothing.

`CardPicker.add_module(source, enabled)` copies a module file to `pilot/<id>.so` (on) or `pilot/off/<id>.so` (off),
through a temporary file, a replace and a read-back. It refuses:

- a file over 2 MiB, or one without a valid `.pilot.meta`;
- a file not named `<id>.so` for the id in its metadata;
- a module known to be incompatible with `loader.txt`. Without `loader.txt` the picker can't tell, so it adds it;
- turning on a 17th module, or one that takes the modules in `pilot/` over 8 MiB in total. `set_enabled` refuses
  both too.

A module already on the card is replaced, and its copy in the other folder is removed, so the module ends up on or
off as asked. Its `modules/<id>/` and `state/<id>/` stay. Writing modules and staging the loader both need a
prepared card.

## Staging the loader update (picker)

The picker copies a release's `BODYDATA.DAT`, verified against its recorded sha256, to a temporary file in the card
root, checks the copy, then replaces `BODYDATA.DAT` and writes `update.txt`. It never replaces a different existing
`BODYDATA.DAT` without the user's confirmation, and says that the card goes in **slot 1** for the camera's
Version menu. It never talks to the camera.

## Open camera checks

These are not proven on the A7 IV yet. The first camera session records each one:

- the raw return values and FILEINFO layout of `Fsys_FindFirst`/`Fsys_FindNext` (Erlla's sounds scanner,
  `native/custom-sounds/runtime/src/ap_sd_backend.c`, uses a 3112-byte buffer with the name pointer at +0, size at
  +8, attribute at +0x26);
- the bit-to-letter mapping of `Fsys_GetMountDrives`;
- the slot of each drive;
- when `libmpr.so` is loaded relative to module init. Until it is, `memory->read(PILOT_TARGET_LIBMPR, …)` returns
  `PILOT_STATUS_NOT_FOUND`, and a libmpr module retries inside `guard->run`.
