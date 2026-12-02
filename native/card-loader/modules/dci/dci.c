/*
 * The DCI card module (plans/card-loader.md, milestone M4). GPL-3.0-only.
 *
 * Shows Sony's own XAVC S-I DCI 4K row in File Format and its Rec Frame Rate item with the 30p, 25p, 24p, 29.97p and
 * 23.98p rows, by setting the A7 IV's per-product flag in each record (dci_module.h; the data alpha-dci set in
 * v0.1.3's appFw.so). Data only: no instruction or pointer changes, no call into Sony's code. Everything is in RAM: a
 * cold start without the card, or without dci.so in modules.json, is stock.
 *
 *   - pilot_module_init checks, before writing anything: the module's own fuse is not armed; open gate is off (its
 *     mode.txt, read as open_gate.c reads it, is not 4k or 5.7k: open gate rewrites the 4K presets DCI records with);
 *     and each record's first 16 bytes and each flag's old bytes. One mismatch writes nothing and logs result=refused.
 *   - Then, with the fuse armed, every flag 0 -> 1 in dci_sites' order (memory_patch, compare-and-swap). A failed write
 *     puts back the flags already written. The fuse is cleared after the last write; the module log's init line
 *     starts with "result=".
 *
 * Reading another module's file: PilotApi.file is scoped to this module, so dci.so resolves Fsys_* with
 * dlsym(RTLD_DEFAULT), as menu.so does, and reads get_module_dir("open_gate") + "mode.txt".
 *
 * Host seam: tests/native/dci_emu.c defines DCI_EMU and the two dci_* functions below, then includes this file, so
 * the same code runs against stock 6.02 bytes in fake memory.
 */
#define _GNU_SOURCE
#include <dlfcn.h>
#ifndef DCI_EMU
#include <link.h>
#endif
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#include "pilot.h"

#pragma GCC visibility push(hidden)

#include "dci_module.h"

#define FSYS_OPEN_READ 1
#define MODE_TEXT_MAX 15u   /* open_gate.c reads mode.txt into 16 bytes; longer is off */
#define SITE_COUNT (sizeof dci_sites / sizeof dci_sites[0])

typedef int (*fsys_open_fn)(const char *path, void **handle_out, int flags);
typedef int (*fsys_io_fn)(void *handle, void *buffer, size_t length);
typedef int (*fsys_handle_fn)(void *handle);
typedef int (*fsys_error_fn)(void);

#ifdef DCI_EMU
uintptr_t dci_appfw_base(void);
void *dci_resolve(const char *name);
#else
static int appfw_callback(struct dl_phdr_info *info, size_t size, void *base)
{
    (void)size;
    if (!info->dlpi_name || !strstr(info->dlpi_name, "appFw.so")) return 0;
    *(uintptr_t *)base = (uintptr_t)info->dlpi_addr;
    return 1;
}

static uintptr_t dci_appfw_base(void)
{
    uintptr_t base = 0;
    (void)dl_iterate_phdr(appfw_callback, &base);
    return base;
}

static void *dci_resolve(const char *name) { return dlsym(RTLD_DEFAULT, name); }
#endif

static const PilotApi *dci_api;
static uintptr_t appfw_base;
static struct {
    fsys_open_fn open;
    fsys_io_fn read;
    fsys_handle_fn close;
    fsys_error_fn errnum, inerrnum;
} fsys;
static char why_text[160];

static void say(const char *format, ...)
{
    char line[256];
    va_list args;
    va_start(args, format);
    int n = vsnprintf(line, sizeof line, format, args);
    va_end(args);
    if (n > 0 && dci_api && dci_api->mlog && dci_api->mlog->print) (void)dci_api->mlog->print(dci_api->mlog, line);
}

/* The module's own fuse (pilot/modules/dci/fuse), as menu.c's: armed only while camera memory is written. Still armed
 * at the next start means a write crashed the camera; init then writes nothing until it is deleted. */
static int fuse_set(const char *state)
{
    const PilotFileApi *file = dci_api->file;
    return file && file->write && file->write(file, "fuse", state) == PILOT_STATUS_OK;
}

static int fuse_armed(void)
{
    const PilotFileApi *file = dci_api->file;
    char text[16] = {0};
    return file && file->read && file->read(file, "fuse", text, sizeof text) == PILOT_STATUS_OK &&
           !strncmp(text, "armed", 5);
}

/* Each record's head and each flag hold their stock 6.02 bytes; otherwise 0 and why (nothing written). */
static int sites_stock(const char **why)
{
    for (size_t i = 0; i < SITE_COUNT; i++) {
        const dci_site *site = &dci_sites[i];
        uint8_t head[DCI_HEAD], flag[2];
        if (dci_api->memory_read(appfw_base + site->record, head, sizeof head) != PILOT_STATUS_OK ||
            dci_api->memory_read(appfw_base + site->va, flag, sizeof flag) != PILOT_STATUS_OK) {
            snprintf(why_text, sizeof why_text, "memory_read failed at appFw.so %#x", (unsigned)site->record);
            *why = why_text;
            return 0;
        }
        uint32_t at = memcmp(head, site->head, sizeof head) ? site->record
                    : memcmp(flag, site->old, sizeof flag) ? site->va : 0;
        if (at) {
            snprintf(why_text, sizeof why_text, "appFw.so %#x does not hold its stock 6.02 bytes (appFw.so %.12s...)",
                     (unsigned)at, DCI_APPFW_SHA256);
            *why = why_text;
            return 0;
        }
    }
    return 1;
}

/* Every flag 0 -> 1 in order with memory_patch (compare-and-swap). A failed write puts back the flags already written,
 * in reverse, and returns 0 with why. */
static int sites_apply(const char **why)
{
    size_t done = 0;
    for (; done < SITE_COUNT; done++) {
        const dci_site *site = &dci_sites[done];
        if (dci_api->memory_patch(appfw_base + site->va, site->old, site->new_bytes, sizeof site->old) != PILOT_STATUS_OK)
            break;
    }
    if (done == SITE_COUNT) return 1;
    snprintf(why_text, sizeof why_text, "the write at appFw.so %#x failed; ", (unsigned)dci_sites[done].va);
    int restored = 1;
    while (done--) {
        const dci_site *site = &dci_sites[done];
        restored &= dci_api->memory_patch(appfw_base + site->va, site->new_bytes, site->old, sizeof site->old) ==
                    PILOT_STATUS_OK;
    }
    strncat(why_text, restored ? "the flags written are put back" : "putting them back failed; cold start needed",
            sizeof why_text - strlen(why_text) - 1);
    *why = why_text;
    return 0;
}

static const char *fsys_resolve(void)
{
    static const char *const names[] = {"Fsys_Open", "Fsys_Read", "Fsys_Close", "pf2_errnum", "pf2_inerrnum"};
    void *found[sizeof names / sizeof names[0]];
    for (size_t i = 0; i < sizeof names / sizeof names[0]; i++) {
        found[i] = dci_resolve(names[i]);
        if (!found[i]) {
            snprintf(why_text, sizeof why_text, "%s is not exported, so open gate's mode.txt can't be read", names[i]);
            return why_text;
        }
    }
    fsys.open = (fsys_open_fn)found[0];
    fsys.read = (fsys_io_fn)found[1];
    fsys.close = (fsys_handle_fn)found[2];
    fsys.errnum = (fsys_error_fn)found[3];
    fsys.inerrnum = (fsys_error_fn)found[4];
    return 0;
}

static int blank(char c) { return c == ' ' || c == '\t' || c == '\r' || c == '\n'; }

/* Open gate's mode as open_gate.c reads it (the loader's file read into 16 bytes, then parse_mode): "4k" or "5.7k"
 * with blanks around; absent, unreadable, over 15 bytes or anything else is off (0). Returns its name, or 0 for off. */
static const char *open_gate_mode(const char *path)
{
    char text[MODE_TEXT_MAX + 2] = {0};
    void *handle = 0;
    if (fsys.open(path, &handle, FSYS_OPEN_READ) != 0 || !handle) {
        (void)fsys.errnum();   /* a failed Fsys_Open leaves a thread-local PF2 error pair; read it (pilot_fsys.c) */
        (void)fsys.inerrnum();
        return 0;
    }
    size_t used = 0;
    int count;
    while (used < MODE_TEXT_MAX + 1 && (count = fsys.read(handle, text + used, MODE_TEXT_MAX + 1 - used)) > 0)
        used += (size_t)count;
    (void)fsys.close(handle);
    if (used > MODE_TEXT_MAX) return 0;
    text[used] = 0;
    const char *start = text;
    while (blank(*start)) start++;
    size_t n = strlen(start);
    while (n && blank(start[n - 1])) n--;
    if (n == 2 && !memcmp(start, "4k", 2)) return "4k";
    if (n == 4 && !memcmp(start, "5.7k", 4)) return "5.7k";
    return 0;
}

/* Everything init checks before writing; why on the first failure. */
static const char *prepare(void)
{
    const char *why = fsys_resolve();
    if (why) return why;
    char dir[160], path[192];
    if (dci_api->get_module_dir("open_gate", dir, sizeof dir) != PILOT_STATUS_OK ||
        snprintf(path, sizeof path, "%smode.txt", dir) >= (int)sizeof path)
        return "no card directory for open_gate, so its mode.txt can't be read";
    const char *mode = open_gate_mode(path);
    if (mode) {
        snprintf(why_text, sizeof why_text, "open gate is on (open_gate/mode.txt reads %s) and rewrites the 4K presets; "
                 "DCI stays hidden", mode);
        return why_text;
    }
    appfw_base = dci_appfw_base();
    if (!appfw_base) return "appFw.so is not loaded";
    return sites_stock(&why) ? 0 : why;
}

#pragma GCC visibility pop

PilotStatus pilot_module_init(const PilotApi *api)
{
    if (!api || !api->mlog || !api->mlog->print) return PILOT_STATUS_INVALID_ARGUMENT;
    dci_api = api;
    if (!api->memory_read || !api->memory_patch || !api->get_module_dir || !api->file) {
        say("result=refused: the loader has no memory, module-directory or file API; nothing written");
        return PILOT_STATUS_OK;
    }
    if (fuse_armed()) {
        say("result=refused: the last change didn't finish (fuse armed); delete pilot/modules/dci/fuse to retry");
        return PILOT_STATUS_OK;
    }
    const char *why = prepare();
    if (why) {
        say("result=refused: %s; nothing written", why);
        return PILOT_STATUS_OK;
    }
    if (!fuse_set("armed\n")) {
        say("result=failed: can't arm the module's fuse on the card; nothing written");
        return PILOT_STATUS_OK;
    }
    int ok = sites_apply(&why);
    (void)fuse_set("clear\n");
    if (!ok) {
        say("result=failed: %s", why);
        return PILOT_STATUS_OK;
    }
    say("result=ok: XAVC S-I DCI 4K shown in File Format, with 30p, 25p, 24p (29.97p, 23.98p) in its Rec Frame Rate; "
        "Sony's own checks still decide what is available");
    return PILOT_STATUS_OK;
}
