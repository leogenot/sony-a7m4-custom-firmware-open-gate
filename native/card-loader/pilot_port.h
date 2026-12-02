/*
 * A7 IV card-loader port of Himpq/Pilot (https://github.com/Himpq/Pilot).
 * Pilot is GPLv3; this file is GPL-3.0-only. SPDX-License-Identifier: GPL-3.0-only
 *
 * Every A7 IV-specific constant the port needs. Each is overridable with -D, which the
 * host simulation (tests/native/card_loader_emu.c) uses to point the staging root at a
 * temp directory and to shrink the poll window. The camera build takes the defaults.
 */
#ifndef PILOT_PORT_H
#define PILOT_PORT_H

/* Names this build in the PilotApi.version_string the modules read. */
#ifndef PILOT_PORT_VERSION_STRING
#define PILOT_PORT_VERSION_STRING "Pilot-port a7m4 M1 (Himpq/Pilot 6324db2)"
#endif

/* Staging root on the warm-boot scratch filesystem: staged module copies and the
 * pre-mount runtime log live here; the fuse and per-module logs stay on the card. */
#ifndef PILOT_PORT_STAGE_ROOT
#define PILOT_PORT_STAGE_ROOT "/tmp_wbshd/pilot"
#endif
#ifndef PILOT_PORT_STAGE_MODULES_DIR
#define PILOT_PORT_STAGE_MODULES_DIR PILOT_PORT_STAGE_ROOT "/modules"
#endif
#ifndef PILOT_PORT_RUNTIME_LOG
#define PILOT_PORT_RUNTIME_LOG PILOT_PORT_STAGE_ROOT "/pilot-runtime.log"
#endif

/* Drive letters to poll, in order. "BXACDE" is the A6700's set; the A7 IV probe module
 * records which one actually mounts (plans/card-loader.md D9). */
#ifndef PILOT_PORT_DRIVE_LETTERS
#define PILOT_PORT_DRIVE_LETTERS "BXACDE"
#endif

/* Poll window: PILOT_PORT_POLL_ROUNDS rounds, PILOT_PORT_POLL_INTERVAL_NS apart, after
 * an initial PILOT_PORT_INITIAL_DELAY_NS. Defaults give ~60 s (240 x 250 ms). */
#ifndef PILOT_PORT_POLL_ROUNDS
#define PILOT_PORT_POLL_ROUNDS 240u
#endif
#ifndef PILOT_PORT_POLL_INTERVAL_NS
#define PILOT_PORT_POLL_INTERVAL_NS 250000000l
#endif
#ifndef PILOT_PORT_INITIAL_DELAY_NS
#define PILOT_PORT_INITIAL_DELAY_NS 200000000l
#endif
#ifndef PILOT_PORT_MOUNT_RETRY_NS
#define PILOT_PORT_MOUNT_RETRY_NS 50000000l
#endif

#endif
