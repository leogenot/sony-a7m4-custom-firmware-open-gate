# Card loader: upstream notice

`pilot.h` is [Himpq/Pilot](https://github.com/Himpq/Pilot)'s `patch/pilot.h` at commit
`6324db2` (last changed in `3735808`), copied byte for byte. Pilot is licensed under the GNU GPLv3; this project is
GPL-3.0-only. The loader sources ported from Pilot's `patch/` directory in milestone M1 keep Pilot's notices and list
their changes here.

Module ABI: version 2, entry point `pilot_module_init(const PilotApi *)`. On the A7 IV, `cp_mem` points to stubs that
return `PILOT_STATUS_UNSUPPORTED` and `PILOT_FEATURE_CP_MEMORY` is clear.
