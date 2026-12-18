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

/* Names this build in PilotApi.version_string and pilot/loader.txt, so it follows
 * config.txt's value rule: [A-Za-z0-9._-]{1,31}. */
#ifndef PILOT_PORT_VERSION_STRING
#define PILOT_PORT_VERSION_STRING "a7m4-loader-m1-abi3"
#endif
#define PILOT_PORT_MODEL "a7m4"
#define PILOT_PORT_FIRMWARE "6.02"

/* Staging root on the warm-boot scratch filesystem: staged module copies and the
 * pre-card runtime log live here; every fuse and module log stays on the card. */
#ifndef PILOT_PORT_STAGE_ROOT
#define PILOT_PORT_STAGE_ROOT "/tmp_wbshd/pilot"
#endif
#ifndef PILOT_PORT_STAGE_MODULES_DIR
#define PILOT_PORT_STAGE_MODULES_DIR PILOT_PORT_STAGE_ROOT "/modules"
#endif
#ifndef PILOT_PORT_RUNTIME_LOG
#define PILOT_PORT_RUNTIME_LOG PILOT_PORT_STAGE_ROOT "/pilot-runtime.log"
#endif

/* Drive letters to try, in order, when Fsys_GetMountDrives can't be resolved.
 * "BXACDE" is the A6700's set (docs/card-layout.md, card selection step 1). */
#ifndef PILOT_PORT_DRIVE_LETTERS
#define PILOT_PORT_DRIVE_LETTERS "BXACDE"
#endif

/* Fsys_FindFirst's attribute argument: the value appFw.so 6.02 passes in its own
 * directory-listing wrapper (0x3724718: mov w1, #-0x80). */
#define PILOT_PORT_FIND_ATTRIBUTES (-128)
/* Fsys_FindFirst/FindNext's raw status for "no more entries" (the same wrapper maps
 * it to 4). 0 means an entry was returned. */
#define PILOT_PORT_FIND_END 2
/* FILEINFO buffer: Fsys fills 3112 bytes; Erlla's sounds scanner allocates 4 KiB.
 * Name pointer at +0 (inside the buffer), size at +8, attribute byte at +0x26. */
#define PILOT_PORT_FILEINFO_BYTES 4096u
#define PILOT_PORT_FILEINFO_SIZE 8u
#define PILOT_PORT_FILEINFO_ATTRIBUTE 0x26u
#define PILOT_PORT_FILEINFO_DIRECTORY 0x10u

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
