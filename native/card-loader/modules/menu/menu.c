/*
 * The menu card module (plans/card-loader.md, milestone M3). GPL-3.0-only.
 *
 * Turns Sony's hidden De-Squeeze Display item (MENU > Display Option) into an "Open Gate" row with the options Off,
 * 4K 3:2 and 5.7K 3:2. Choosing one writes open gate's mode.txt (X:/pilot/modules/open_gate/mode.txt: "off", "4k" or
 * "5.7k"), which open_gate.so applies at the next start. Everything is in RAM: a cold start without the card is stock.
 *
 *   - pilot_module_init checks, before writing anything: the module's own fuse is not armed; libObj.so's text maker
 *     (ux::resmgr::ResourceManager::sys_getInstance at its stock 6.02 address, its seven instructions and the text
 *     maker's first eight, menu_module.h); the Fsys functions open gate's file needs; and every site's bytes in both
 *     batches below. One mismatch writes nothing and logs result=refused.
 *   - Then, with the fuse armed, the init batch (menu_init_sites, memory_patch, each compare-and-swap): the item and
 *     its three rows are shown and the item's getter, setter and commit point here. A failed write puts back the
 *     sites already written. The fuse is cleared after the last write; the module log's last init line starts with
 *     "result=".
 *   - The getter makes the English texts lazily, on the menu's own thread, as the kit's dsqmenu_v7 does: the first
 *     time it runs with the ResourceManager up, it makes the five texts and, fuse armed, swaps the title, help and
 *     row texts (menu_label_sites). Until then the item shows Sony's texts.
 *   - getter: the browsed value while one is staged, else the mode read from mode.txt at start (or committed since);
 *     setter: stages only (Sony's setter would write setting 0x815); commit(row id): writes mode.txt and logs.
 *
 * Writing another module's file: PilotApi.file is scoped to this module, so menu.so resolves Fsys_* with
 * dlsym(RTLD_DEFAULT), as the loader does (pilot_fsys.c), and writes get_module_dir("open_gate") + "mode.txt" with
 * the loader's create-write-flush-close sequence (pilot_fsys_write_new_file).
 *
 * Host seam: tests/native/menu_emu.c defines MENU_EMU and the four menu_* functions below, then includes this file,
 * so the same code runs against stock 6.02 bytes in fake memory.
 */
#define _GNU_SOURCE
#include <dlfcn.h>
#ifndef MENU_EMU
#include <link.h>
#endif
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#include "pilot.h"

#pragma GCC visibility push(hidden)

#include "menu_module.h"

#define FSYS_OPEN_READ 1
#define FSYS_OPEN_CREATE 0xE
#define MODE_TEXT_MAX 15u   /* open_gate.c reads mode.txt into 16 bytes; longer is off */

typedef int (*fsys_open_fn)(const char *path, void **handle_out, int flags);
typedef int (*fsys_io_fn)(void *handle, void *buffer, size_t length);
typedef int (*fsys_write_fn)(void *handle, const void *buffer, size_t length);
typedef int (*fsys_handle_fn)(void *handle);
typedef int (*fsys_error_fn)(void);

#ifdef MENU_EMU
uintptr_t menu_appfw_base(void);
void *menu_resolve(const char *name);
uintptr_t menu_libobj_offset(const void *at);
uint32_t menu_call_make_text(uintptr_t at, void *obj, const char *label, void *out);
#else
static int appfw_callback(struct dl_phdr_info *info, size_t size, void *base)
{
    (void)size;
    if (!info->dlpi_name || !strstr(info->dlpi_name, "appFw.so")) return 0;
    *(uintptr_t *)base = (uintptr_t)info->dlpi_addr;
    return 1;
}

static uintptr_t menu_appfw_base(void)
{
    uintptr_t base = 0;
    (void)dl_iterate_phdr(appfw_callback, &base);
    return base;
}

static void *menu_resolve(const char *name) { return dlsym(RTLD_DEFAULT, name); }

/* The offset of at inside libObj.so, or UINTPTR_MAX when at is not in libObj.so. */
static uintptr_t menu_libobj_offset(const void *at)
{
    Dl_info info;
    if (!dladdr(at, &info) || !info.dli_fname || !strstr(info.dli_fname, "libObj.so")) return UINTPTR_MAX;
    return (uintptr_t)at - (uintptr_t)info.dli_fbase;
}

typedef uint32_t (*make_text_fn)(void *obj, const char *label, void *out);
static uint32_t menu_call_make_text(uintptr_t at, void *obj, const char *label, void *out)
{
    return ((make_text_fn)at)(obj, label, out);
}
#endif

static const PilotApi *menu_api;
static uintptr_t appfw_base, get_instance_at, make_text_at;
static struct {
    fsys_open_fn open;
    fsys_io_fn read;
    fsys_write_fn write;
    fsys_handle_fn flush, close;
    fsys_error_fn errnum, inerrnum;
} fsys;
static char mode_path[192];
static uint32_t current;            /* 0 off, 1 4K 3:2, 2 5.7K 3:2: mode.txt at start, or the last commit */
static uint32_t staged;             /* 0: nothing staged; otherwise the browsed raw value plus 1 */
enum { LABELS_PENDING, LABELS_DONE, LABELS_FAILED, LABELS_BUSY };
static int labels = LABELS_PENDING;
static int labels_wait_logged;
static uint32_t text_ids[MENU_TEXT_COUNT];
/* The text maker keeps a 16-byte holder per text (likely a shared pointer to its record); the loader never unloads
 * modules, so these stay valid for the camera's run. */
static uint8_t text_holders[MENU_TEXT_COUNT][16] __attribute__((aligned(16)));
static char why_text[160];

static const char *const mode_names[MENU_OPTIONS] = {"off", "4k", "5.7k"};

static void say(const char *format, ...)
{
    char line[256];
    va_list args;
    va_start(args, format);
    int n = vsnprintf(line, sizeof line, format, args);
    va_end(args);
    if (n > 0 && menu_api && menu_api->mlog && menu_api->mlog->print) (void)menu_api->mlog->print(menu_api->mlog, line);
}

/* The module's own fuse (pilot/modules/menu/fuse), as open_gate.c's: armed only while camera memory is written.
 * Still armed at the next start means a write crashed the camera; init then writes nothing until it is deleted. */
static int fuse_set(const char *state)
{
    const PilotFileApi *file = menu_api->file;
    return file && file->write && file->write(file, "fuse", state) == PILOT_STATUS_OK;
}

static int fuse_armed(void)
{
    const PilotFileApi *file = menu_api->file;
    char text[16] = {0};
    return file && file->read && file->read(file, "fuse", text, sizeof text) == PILOT_STATUS_OK &&
           !strncmp(text, "armed", 5);
}

static uint32_t menu_getter(void);
static void menu_setter(uint32_t raw);
static uint32_t menu_commit(uint32_t alias);

/* The bytes a site must hold before its write, and the bytes it gets. */
static void site_old(const menu_site *site, uint8_t old[8])
{
    memcpy(old, site->old, site->length);
    if (site->kind == MENU_SITE_CALLBACK) {   /* a relocated pointer: the stock target plus the load base */
        uint64_t value;
        memcpy(&value, site->old, sizeof value);
        value += appfw_base;
        memcpy(old, &value, sizeof value);
    }
}

static void site_new(const menu_site *site, uint8_t replacement[8])
{
    if (site->kind == MENU_SITE_BYTES) {
        memcpy(replacement, site->new_bytes, site->length);
    } else if (site->kind == MENU_SITE_CALLBACK) {
        uint64_t value = site->index == 0 ? (uint64_t)(uintptr_t)menu_getter
                       : site->index == 1 ? (uint64_t)(uintptr_t)menu_setter : (uint64_t)(uintptr_t)menu_commit;
        memcpy(replacement, &value, sizeof value);
    } else {
        memcpy(replacement, &text_ids[site->index], sizeof text_ids[0]);
    }
}

/* Every site holds its old bytes; otherwise 0 and why (nothing written). */
static int sites_stock(const menu_site *sites, size_t count, const char **why)
{
    for (size_t i = 0; i < count; i++) {
        uint8_t old[8], now[8];
        site_old(&sites[i], old);
        if (menu_api->memory_read(appfw_base + sites[i].va, now, sites[i].length) != PILOT_STATUS_OK) {
            snprintf(why_text, sizeof why_text, "memory_read failed at appFw.so %#x", (unsigned)sites[i].va);
            *why = why_text;
            return 0;
        }
        if (memcmp(now, old, sites[i].length)) {
            snprintf(why_text, sizeof why_text, "appFw.so %#x does not hold its stock 6.02 bytes (appFw.so %.12s...)",
                     (unsigned)sites[i].va, MENU_APPFW_SHA256);
            *why = why_text;
            return 0;
        }
    }
    return 1;
}

/* Writes every site in order with memory_patch (compare-and-swap). A failed write puts back the sites already
 * written, in reverse, and returns 0 with why. */
static int sites_apply(const menu_site *sites, size_t count, const char **why)
{
    size_t done = 0;
    for (; done < count; done++) {
        uint8_t old[8], replacement[8];
        site_old(&sites[done], old);
        site_new(&sites[done], replacement);
        if (menu_api->memory_patch(appfw_base + sites[done].va, old, replacement, sites[done].length) != PILOT_STATUS_OK)
            break;
    }
    if (done == count) return 1;
    snprintf(why_text, sizeof why_text, "the write at appFw.so %#x failed; ", (unsigned)sites[done].va);
    int restored = 1;
    while (done--) {
        uint8_t old[8], replacement[8];
        site_old(&sites[done], old);
        site_new(&sites[done], replacement);
        restored &= menu_api->memory_patch(appfw_base + sites[done].va, replacement, old, sites[done].length) ==
                    PILOT_STATUS_OK;
    }
    strncat(why_text, restored ? "the sites written are put back" : "putting them back failed; cold start needed",
            sizeof why_text - strlen(why_text) - 1);
    *why = why_text;
    return 0;
}

/* libObj.so's text maker, once its guards read back as stock 6.02's; why otherwise. */
static const char *text_maker_check(void)
{
    void *at = menu_resolve(MENU_GET_INSTANCE);
    if (!at) return "libObj.so's ResourceManager::sys_getInstance is not exported";
    if (menu_libobj_offset(at) != MENU_GET_INSTANCE_VA)
        return "sys_getInstance is not at stock 6.02 libObj.so's address";
    if (memcmp(at, menu_get_instance_words, sizeof menu_get_instance_words))
        return "sys_getInstance is not stock 6.02's (libObj.so " MENU_LIBOBJ_SHA256 ")";
    uintptr_t maker = (uintptr_t)at - MENU_MAKE_TEXT_DELTA;
    if (memcmp((const void *)maker, menu_make_text_words, sizeof menu_make_text_words))
        return "the text maker is not stock 6.02's (libObj.so " MENU_LIBOBJ_SHA256 ")";
    get_instance_at = (uintptr_t)at;
    make_text_at = maker;
    return 0;
}

static const char *fsys_resolve(void)
{
    static const char *const names[] = {"Fsys_Open", "Fsys_Read", "Fsys_Write", "Fsys_Flush", "Fsys_Close",
                                        "pf2_errnum", "pf2_inerrnum"};
    void *found[sizeof names / sizeof names[0]];
    for (size_t i = 0; i < sizeof names / sizeof names[0]; i++) {
        found[i] = menu_resolve(names[i]);
        if (!found[i]) {
            snprintf(why_text, sizeof why_text, "%s is not exported", names[i]);
            return why_text;
        }
    }
    fsys.open = (fsys_open_fn)found[0];
    fsys.read = (fsys_io_fn)found[1];
    fsys.write = (fsys_write_fn)found[2];
    fsys.flush = (fsys_handle_fn)found[3];
    fsys.close = (fsys_handle_fn)found[4];
    fsys.errnum = (fsys_error_fn)found[5];
    fsys.inerrnum = (fsys_error_fn)found[6];
    return 0;
}

/* A failed Fsys_Open leaves a thread-local PF2 error pair; read it before the next Fsys call (pilot_fsys.c). */
static void fsys_consume_error(void)
{
    (void)fsys.errnum();
    (void)fsys.inerrnum();
}

static int blank(char c) { return c == ' ' || c == '\t' || c == '\r' || c == '\n'; }

/* open_gate.c's parse_mode: "4k" or "5.7k" with blanks around; anything else (absent, garbage, too long) is off. */
static uint32_t read_mode(void)
{
    char text[MODE_TEXT_MAX + 2] = {0};
    void *handle = 0;
    if (fsys.open(mode_path, &handle, FSYS_OPEN_READ) != 0 || !handle) {
        fsys_consume_error();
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
    if (n == 2 && !memcmp(start, "4k", 2)) return 1;
    if (n == 4 && !memcmp(start, "5.7k", 4)) return 2;
    return 0;
}

static PilotStatus write_mode(uint32_t value)
{
    /* Every value is padded to 15 bytes, the most open_gate.c reads (its buffer is 16 with the NUL) and which it trims,
     * so the new text covers any file open gate would read as on, even if Fsys_Open's create mode doesn't truncate. */
    enum { MODE_TEXT_BYTES = 15 };
    char text[MODE_TEXT_BYTES + 1];
    int length = snprintf(text, sizeof text, "%-*s\n", MODE_TEXT_BYTES - 1, mode_names[value]);
    void *handle = 0;
    if (fsys.open(mode_path, &handle, FSYS_OPEN_CREATE) != 0 || !handle) {
        fsys_consume_error();
        return PILOT_STATUS_IO;
    }
    PilotStatus result = PILOT_STATUS_OK;
    for (int done = 0; done < length;) {
        int written = fsys.write(handle, text + done, (size_t)(length - done));
        if (written <= 0 || written > length - done) {
            result = PILOT_STATUS_IO;
            break;
        }
        done += written;
    }
    if (result == PILOT_STATUS_OK && fsys.flush(handle) != 0) result = PILOT_STATUS_IO;
    if (fsys.close(handle) != 0 && result == PILOT_STATUS_OK) result = PILOT_STATUS_IO;
    return result;
}

/* The menu's thread, from the getter: make the five texts once the ResourceManager is up, then swap them in. */
static void make_labels(void)
{
    int expected = LABELS_PENDING;
    if (!__atomic_compare_exchange_n(&labels, &expected, LABELS_BUSY, 0, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) return;
    const char *why = 0;
    void *instance = *(void *const volatile *)(get_instance_at + MENU_INSTANCE_DELTA);
    void *obj = instance ? *(void *const volatile *)((uintptr_t)instance + MENU_INSTANCE_OBJ) : 0;
    if (!obj) why = "the ResourceManager is not up yet";
    for (unsigned i = 0; !why && i < MENU_TEXT_COUNT; i++) {
        if (text_ids[i]) continue;      /* made on an earlier try */
        uint32_t id = menu_call_make_text(make_text_at, obj, menu_texts[i], text_holders[i]);
        if (id >> 24 != 1) why = "the text maker returned no text id";
        else text_ids[i] = id;
    }
    if (why) {
        if (!labels_wait_logged) say("labels waiting: %s; Sony's texts until the item is shown again", why);
        labels_wait_logged = 1;
        __atomic_store_n(&labels, LABELS_PENDING, __ATOMIC_RELEASE);
        return;
    }
    int ok = sites_stock(menu_label_sites, sizeof menu_label_sites / sizeof menu_label_sites[0], &why);
    if (ok && !fuse_set("armed\n")) {
        ok = 0;
        why = "can't arm the module's fuse on the card";
    } else if (ok) {
        ok = sites_apply(menu_label_sites, sizeof menu_label_sites / sizeof menu_label_sites[0], &why);
        (void)fuse_set("clear\n");
    }
    if (ok) say("labels=ok: %s / %s / %s / %s", menu_texts[MENU_TEXT_TITLE], menu_texts[MENU_TEXT_OFF],
                menu_texts[MENU_TEXT_OFF + 1], menu_texts[MENU_TEXT_OFF + 2]);
    else say("labels=failed: %s; Sony's texts stay", why);
    __atomic_store_n(&labels, ok ? LABELS_DONE : LABELS_FAILED, __ATOMIC_RELEASE);
}

static uint32_t menu_getter(void)
{
    make_labels();
    uint32_t raw = __atomic_load_n(&staged, __ATOMIC_ACQUIRE);
    return raw ? raw - 1 : __atomic_load_n(&current, __ATOMIC_ACQUIRE);
}

static void menu_setter(uint32_t raw)
{
    if (raw < MENU_OPTIONS) __atomic_store_n(&staged, raw + 1, __ATOMIC_RELEASE);
}

static uint32_t menu_commit(uint32_t alias)
{
    uint32_t value = alias - MENU_ALIAS_BASE;
    __atomic_store_n(&staged, 0, __ATOMIC_RELEASE);
    if (value >= MENU_OPTIONS) {
        say("commit ignored: %u is not one of this item's rows", alias);
        return 0;
    }
    PilotStatus status = write_mode(value);
    if (status != PILOT_STATUS_OK) {
        say("mode=%s not written: open_gate/mode.txt failed (status %d)", mode_names[value], (int)status);
        return 0;
    }
    /* Read it back the way open gate will: the menu can't shrink a file (the loader resolves no Fsys remove or
     * truncate), so a hand-written mode.txt over 15 bytes stays too long if create doesn't truncate. */
    uint32_t seen = read_mode();
    __atomic_store_n(&current, seen, __ATOMIC_RELEASE);
    if (seen != value) {
        say("mode=%s written, but open_gate/mode.txt reads back as %s: it is over 15 bytes and wasn't shortened; "
            "delete it on a computer, then choose again", mode_names[value], mode_names[seen]);
        return 0;
    }
    say("mode=%s written to open_gate/mode.txt; applies at the next start", mode_names[value]);
    return 1;
}

/* Everything init checks before writing; why on the first failure. */
static const char *prepare(void)
{
    appfw_base = menu_appfw_base();
    if (!appfw_base) return "appFw.so is not loaded";
    const char *why = text_maker_check();
    if (why) return why;
    if (!sites_stock(menu_init_sites, sizeof menu_init_sites / sizeof menu_init_sites[0], &why) ||
        !sites_stock(menu_label_sites, sizeof menu_label_sites / sizeof menu_label_sites[0], &why))
        return why;
    if ((why = fsys_resolve())) return why;
    char dir[160];
    if (menu_api->get_module_dir("open_gate", dir, sizeof dir) != PILOT_STATUS_OK ||
        snprintf(mode_path, sizeof mode_path, "%smode.txt", dir) >= (int)sizeof mode_path)
        return "no card directory for open_gate";
    __atomic_store_n(&current, read_mode(), __ATOMIC_RELEASE);
    return 0;
}

#pragma GCC visibility pop

PilotStatus pilot_module_init(const PilotApi *api)
{
    if (!api || !api->mlog || !api->mlog->print) return PILOT_STATUS_INVALID_ARGUMENT;
    menu_api = api;
    if (!api->memory_read || !api->memory_patch || !api->get_module_dir || !api->file) {
        say("result=refused: the loader has no memory, module-directory or file API; nothing written");
        return PILOT_STATUS_OK;
    }
    if (fuse_armed()) {
        say("result=refused: the last change didn't finish (fuse armed); delete pilot/modules/menu/fuse to retry");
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
    int ok = sites_apply(menu_init_sites, sizeof menu_init_sites / sizeof menu_init_sites[0], &why);
    (void)fuse_set("clear\n");
    if (!ok) {
        say("result=failed: %s", why);
        return PILOT_STATUS_OK;
    }
    say("result=ok mode=%s: Open Gate is in MENU > Display Option; English texts when it is first shown",
        mode_names[__atomic_load_n(&current, __ATOMIC_ACQUIRE)]);
    return PILOT_STATUS_OK;
}
