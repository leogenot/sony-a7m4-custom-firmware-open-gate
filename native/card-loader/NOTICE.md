# Card loader: upstream notice

`pilot.h` is [Himpq/Pilot](https://github.com/Himpq/Pilot)'s `patch/pilot.h` at commit
`6324db2` (last changed in `3735808`), copied byte for byte. Pilot is licensed under the GNU GPLv3; this project is
GPL-3.0-only. The loader sources ported from Pilot's `patch/` directory in milestone M1 keep Pilot's notices and list
their changes here.

Module ABI: version 2, entry point `pilot_module_init(const PilotApi *)`. On the A7 IV, `cp_mem` points to stubs that
return `PILOT_STATUS_UNSUPPORTED` and `PILOT_FEATURE_CP_MEMORY` is clear.

## Ported files (Pilot `patch/` at `6324db2`)

Each carries an SPDX `GPL-3.0-only` header naming its Pilot origin. `pilot.h` is unchanged; the rest are copied and
then changed as listed. Files dropped entirely: `pilot_cp_mem.c` (original), `pilot_cp_flash*`, `pilot_ap_flash*`,
`build_pilot*.sh` and the on-camera Python — none is on M1's path.

| File | Origin | Changes from Pilot |
| --- | --- | --- |
| `pilot.h` | `patch/pilot.h` | None (byte for byte, kept unchanged). |
| `pilot_internal.h` | `patch/pilot_internal.h` | Added the SPDX header and `#include "pilot_port.h"`. |
| `pilot_port.h` | new | A7 IV constants (staging root, runtime log, drive letters `BXACDE`, poll rounds/interval, retry/initial delays), each overridable with `-D`. Not from Pilot. |
| `pilot_entry.c` | `patch/pilot_entry.c` | Dropped the A6700 Fsys mount callback `pilot_a6700_v1_on_mount`, its `pilot_card_log_worker`/`pilot_card_log_job`, the `pilot_a6700_v1_marker` symbol, the now-unused `is_drive_letter`, and the A6700 `_Static_assert` on the mount-argument layout. Hardcoded `/tmp_wbshd/pilot` paths, the `"BXACDE"` list, the 240-round/250 ms poll window and the retry/initial delays now come from `pilot_port.h`. The `__attribute__((constructor))` worker thread is the camera build; under `-DPILOT_PORT_SYNC` it is replaced by an exported `pilot_port_run()` that runs the poll loop inline for the host simulation. |
| `pilot_fsys.c` | `patch/pilot_fsys.c` | SPDX header only. |
| `pilot_api.c` | `patch/pilot_api.c` | `version_string` is `PILOT_PORT_VERSION_STRING` (names the port); `api_base_features()` no longer sets `PILOT_FEATURE_CP_MEMORY`. `pilot_a6700_get_api` keeps its name (declared in `pilot.h`, used by modules). |
| `pilot_cp_mem.c` | replaces `patch/pilot_cp_mem.c` | Rewritten as stubs: every entry returns `PILOT_STATUS_UNSUPPORTED`; the async entries never invoke their callback. |
| `pilot_memory.c` | `patch/pilot_memory.c` | SPDX header only. (Host simulation skips this file — it needs `<link.h>` — and supplies its functions.) |
| `pilot_module_dir.c` | `patch/pilot_module_dir.c` | SPDX header only. |
| `pilot_module_files.c` | `patch/pilot_module_files.c` | SPDX header only. |
| `pilot_modules.c` | `patch/pilot_modules.c` | SPDX header only, plus the staging directory now derives from `pilot_port.h` (`PILOT_PORT_STAGE_ROOT`/`PILOT_PORT_STAGE_MODULES_DIR`). |
| `pilot_time.c` | `patch/pilot_time.c` | SPDX header only. |
