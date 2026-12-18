# Card loader: upstream notice

The card loader's module ABI and resident loader derive from [Himpq/Pilot](https://github.com/Himpq/Pilot), licensed
under the GNU GPLv3; this project is GPL-3.0-only. Every file derived from Pilot carries an SPDX `GPL-3.0-only` header
naming its Pilot origin, and its changes are listed here. The card rules these files implement are in
[docs/card-layout.md](../../docs/card-layout.md).

| File | Origin | Changes from Pilot |
| --- | --- | --- |
| `pilot.h` | `patch/pilot.h` at `6324db2` (ABI 2) | ABI 3. Raw-address `memory_read`/`memory_patch` replaced by the `memory` table (`PilotTarget` appFw.so or libmpr.so, ELF virtual addresses, all-or-nothing `patch_set`). New module-bound `guard` table. `cp_mem` slot kept with Pilot's `PilotCpMemApi` shape (UNSUPPORTED on the A7 IV). New status `COLD_START_REQUIRED`, feature bits `MEMORY_LIBMPR` and `GUARD` (`APPFW_MEMORY` renamed `MEMORY_APPFW`). New `.pilot.meta` header and `PILOT_MODULE_META` macro. `pilot_a6700_get_api` dropped from the module-facing header (no module uses it). |
