# Card loader: upstream notice

The card loader's module ABI and resident loader derive from [Himpq/Pilot](https://github.com/Himpq/Pilot), licensed
under the GNU GPLv3; this project is GPL-3.0-only. Every file derived from Pilot carries an SPDX `GPL-3.0-only` header
naming its Pilot origin, and its changes are listed here. The card rules these files implement are in
[docs/card-layout.md](../../docs/card-layout.md).

| File | Origin | Changes from Pilot |
| --- | --- | --- |
| `pilot.h` | `patch/pilot.h` at `6324db2` (ABI 2) | ABI 3. Raw-address `memory_read`/`memory_patch` replaced by the `memory` table (`PilotTarget` appFw.so or libmpr.so, ELF virtual addresses, all-or-nothing `patch_set`). New module-bound `guard` table. `cp_mem` slot kept with Pilot's `PilotCpMemApi` shape (UNSUPPORTED on the A7 IV). New status `COLD_START_REQUIRED`, feature bits `MEMORY_LIBMPR` and `GUARD` (`APPFW_MEMORY` renamed `MEMORY_APPFW`). New `.pilot.meta` header and `PILOT_MODULE_META` macro. `pilot_a6700_get_api` dropped from the module-facing header (no module uses it). |
| `pilot_internal.h` | `patch/pilot_internal.h` | SPDX header; includes `pilot_port.h`. Fsys table gains `Fsys_Mkdir`, `Fsys_FindFirst`/`FindNext` and optional `Fsys_GetMountDrives`. The whole-set fuse API is replaced by a per-module `struct pilot_fuse`; new declarations for `pilot_meta.c`, `pilot_target.c` and the guard window. The A6700 mount-helper fields (`mount_flags`, `write_file`, `mkdir_path`) are dropped. |
| `pilot_port.h` | new | A7 IV constants, each overridable with `-D`: staging root, runtime log, fallback drive letters `BXACDE`, poll window, the Fsys listing constants (`FindFirst` attribute `-128`, end status 2, FILEINFO offsets) read from appFw.so 6.02's own wrapper at `0x3724718`. Not from Pilot. |
| `pilot_entry.c` | `patch/pilot_entry.c` | Drops the A6700 mount callback and marker symbol. Card selection lists `Fsys_GetMountDrives` (or the fallback letters) and claims only a drive holding `X:/pilot`, lowest letter first, logging every such drive; it never creates `X:/pilot` and never falls back to a `DCIM` card. Writes `pilot/loader.txt` each boot. `-DPILOT_PORT_SYNC` runs the poll loop inline for the host simulation. |
| `pilot_fsys.c` | `patch/pilot_fsys.c` | Resolves the listing exports; adds `pilot_fsys_list` (FindFirst/FindNext over a 4 KiB FILEINFO, following Erlla's `ap_sd_backend.c`), `pilot_fsys_append` and `pilot_log_printf`. The whole-set fuse moved to `pilot_fuse.c`; the mount-helper write path is dropped. |
| `pilot_fuse.c` | `patch/pilot_fsys.c` (fuse functions) | One guard per module id in `pilot/state/<id>/fuse.log`, records `state=ARMED\|COMPLETE\|TRIPPED\|RETRY retry=<token or -> so=<fnv64>`; reads the picker's `pilot/state/<id>/retry` token; a torn last record starts the next one on a new line. |
| `pilot_meta.c` | new | Reads `.pilot.meta` from a module's bytes (ELF section; a magic scan only under `-DPILOT_PORT_META_SCAN` for Mach-O host builds) and checks it against this loader. Not from Pilot. |
| `pilot_modules.c` | `patch/pilot_modules.c` | No `modules.json`: lists `X:/pilot/<id>.so`, ASCII id order, 16 modules / 2 MiB each / 8 MiB in total. Each module is staged, guarded, checked and loaded on its own; any failure skips only that module, with one log line. `dlopen(RTLD_NOW \| RTLD_LOCAL)`. |
| `pilot_api.c` | `patch/pilot_api.c` | One ABI 3 `PilotApi` per module id with the `memory`, `guard` and `cp_mem` tables; the module-bound `guard->run`. `pilot_a6700_get_api` is dropped. |
| `pilot_memory.c` | `patch/pilot_memory.c` | ABI 3 `memory` table: reads and all-or-nothing `patch_set` on appFw.so and libmpr.so by ELF VA, with preflight, rollback and the cold-start latch. Target lookup and `mprotect` moved to `pilot_target.c`. |
| `pilot_target.c` | `patch/pilot_memory.c` (range lookup) | Camera only: finds a target by exact basename with `dl_iterate_phdr` (NOT_FOUND until it is loaded) and wraps `mprotect`. |
| `pilot_cp_mem.c` | replaces `patch/pilot_cp_mem.c` | Stubs: every entry returns `PILOT_STATUS_UNSUPPORTED`; async entries never call back. |
| `pilot_module_dir.c` | `patch/pilot_module_dir.c` | SPDX header; uses the resolved `Fsys_Mkdir`; logs only failures. |
| `pilot_module_files.c` | `patch/pilot_module_files.c` | SPDX header; the mount-helper flush path is dropped. |
| `pilot_time.c` | `patch/pilot_time.c` | SPDX header only. |

`hook.S` (the appFw.so start-up island), `modules/hello` and `modules/probe` are original work for this port.
