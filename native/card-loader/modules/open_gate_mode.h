/*
 * How open gate reads pilot/modules/open_gate/mode.txt (plans/card-loader.md, M2). GPL-3.0-only.
 *
 * The one copy of the rule: open_gate.so applies a mode only if this says 4k or 5.7k, and the modules that write or
 * respect the file (menu.so, dci.so) include it too, so they can't drift from what open gate does. The caller reads
 * at most 15 bytes (Pilot's file read with a 16-byte buffer); this trims blanks around them and accepts exactly "4k"
 * or "5.7k". Everything else, including a file that couldn't be read, is off.
 */
#ifndef OPEN_GATE_MODE_H
#define OPEN_GATE_MODE_H

#include <stddef.h>
#include <string.h>

enum { OPEN_GATE_MODE_OFF = 0, OPEN_GATE_MODE_4K = 1, OPEN_GATE_MODE_57K = 2 };

static inline int open_gate_mode_blank(char c) { return c == ' ' || c == '\t' || c == '\r' || c == '\n'; }

static inline int open_gate_mode_parse(const char *text)
{
    while (open_gate_mode_blank(*text)) text++;
    size_t n = strlen(text);
    while (n && open_gate_mode_blank(text[n - 1])) n--;
    if (n == 2 && !memcmp(text, "4k", 2)) return OPEN_GATE_MODE_4K;
    if (n == 4 && !memcmp(text, "5.7k", 4)) return OPEN_GATE_MODE_57K;
    return OPEN_GATE_MODE_OFF;
}

/* The most mode.txt bytes open gate reads: Pilot's file read with a 16-byte buffer (NUL included) refuses a longer
 * file, so open gate treats it as off. A module that reads the file itself reads up to OPEN_GATE_MODE_MAX_BYTES + 1
 * bytes and passes what it got here. */
enum { OPEN_GATE_MODE_MAX_BYTES = 15 };

/* `text` holds the `used` bytes read (NUL after them, so its buffer is at least used + 1); longer than open gate reads
 * is off. */
static inline int open_gate_mode_from_read(const char *text, size_t used)
{
    return used > OPEN_GATE_MODE_MAX_BYTES ? OPEN_GATE_MODE_OFF : open_gate_mode_parse(text);
}

/* Reads an open mode.txt the way open gate does: up to OPEN_GATE_MODE_MAX_BYTES + 1 bytes through `read` (an Fsys_Read
 * style function: handle, buffer, length; returns bytes read, 0 at the end, < 0 on error), so a longer file is off.
 * The caller opens and closes the file. */
static inline int open_gate_mode_read(int (*read)(void *handle, void *buffer, size_t length), void *handle)
{
    char text[OPEN_GATE_MODE_MAX_BYTES + 2] = {0};
    size_t used = 0;
    int count;
    while (used < OPEN_GATE_MODE_MAX_BYTES + 1 &&
           (count = read(handle, text + used, OPEN_GATE_MODE_MAX_BYTES + 1 - used)) > 0)
        used += (size_t)count;
    text[used] = 0;
    return open_gate_mode_from_read(text, used);
}

#endif
