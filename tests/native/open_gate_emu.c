/*
 * Host simulation of the open-gate card module (plans/card-loader.md, M2, Check 3). GPL-3.0-only.
 *
 * Includes native/card-loader/modules/open_gate/open_gate.c with OGM_EMU, so beta's og_mem.c and og_reconcile.c run
 * unchanged against fake camera memory: 32 MB of CP RAM holding CPAPP-B.BIN at 0x108000 (0x5a elsewhere), av-cam.bin
 * behind /dev/mem, libmpr.so behind /proc/self/mem, a stored-record pointer chain, and an appFw.so whose native_mode
 * reads back as the words the test sets. Commands on stdin, then "run":
 *
 *   cp|avcam|mpr <path>         load that memory from a file
 *   seed <cp-addr> <hex>        CP RAM bytes (runtime-only sites)
 *   record <0|1> <offset> <hex> bytes of the NTSC (0) or PAL (1) stored record
 *   mode <text>                 mode.txt's content (no "mode" line: mode.txt is absent)
 *   dial <n>                    native_mode() reads movie for its first n calls, then stills
 *   heal <n>                    the last seed's bytes go back to what they were at native_mode call n (from try n on)
 *   fuse <text>                 the module's fuse file holds <text> at start (no "fuse" line: absent)
 *   ddx <text>                  ddx_fix's content (no "ddx" line: ddx_fix is absent)
 *   corrupt <cp-addr>           the next CP DMA write over that byte lands with it inverted, so its read-back fails
 *   guard <hex>                 what memory_read returns at native_mode (default: stock 6.02's words)
 *   run                         pilot_module_init, wait for the "result=" line, then report
 *
 * Report: "log <line>" per module log line, "w cp <line-addr> <bytes>" per CP DMA write and "w mpr <addr> <bytes>"
 * per libmpr write as they happen, "fuse <state>" per fuse write, then "calls <n>" (native_mode calls),
 * "d <cp|avcam|mpr> <addr> <byte>" per byte that differs from before the run, and "end".
 */
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <time.h>

/* og_sys.h, faked: og_mem.c's system calls land here. */
#define OG_SYS_H
#define OG_O_RDONLY 0
#define OG_O_RDWR 2
#define OG_O_SYNC 0x1000
#define OG_O_CLOEXEC 0
enum { FD_SYNC = 10, FD_MEM = 11, FD_MAPS = 12, FD_SELF = 13 };
#define CP_BYTES 0x2000000u
#define MPR_BASE 0x7f00000000ull
static uint8_t *cp, *avcam, *mpr, *dmabuf;
static uint64_t corrupt_at;   /* 0: none */
static uint64_t lose_at;      /* 0: none; once the fixed commit byte (0x37) lands there, every DMA over it fails */
static int lost;
static uint32_t avcam_bytes, mpr_bytes;
static char maps_text[128];
static unsigned maps_at;

static long og_openat(const char *path, long flags, long mode)
{
    (void)mode;
    if (!strcmp(path, "/proc/self/maps")) { maps_at = 0; return FD_MAPS; }
    if (!strcmp(path, "/proc/self/mem")) return FD_SELF;
    if (!strcmp(path, "/dev/mem")) return flags & OG_O_SYNC ? FD_SYNC : FD_MEM;
    return -1;
}
static long og_close(long fd) { (void)fd; return 0; }
static long og_read(long fd, void *dst, unsigned long n)
{
    if (fd != FD_MAPS) return -1;
    unsigned long left = strlen(maps_text) - maps_at, k = left < n ? left : n;
    memcpy(dst, maps_text + maps_at, k);
    maps_at += (unsigned)k;
    return (long)k;
}
static uint8_t *fd_at(long fd, uint64_t at, unsigned long n);
static long og_pread(long fd, void *dst, unsigned long n, uint64_t at)
{
    uint8_t *src = fd_at(fd, at, n);
    if (!src) return -1;
    memcpy(dst, src, n);
    return (long)n;
}
static long og_pwrite(long fd, const void *src, unsigned long n, uint64_t at)
{
    uint8_t *dst = fd_at(fd, at, n);
    if (fd != FD_SELF || !dst) return -1;
    printf("w mpr %#llx %lu\n", (unsigned long long)(at - MPR_BASE), n);
    memcpy(dst, src, n);
    return (long)n;
}
static void *og_mmap(unsigned long len, long fd, uint64_t offset);
static void og_munmap(void *at, unsigned long len) { (void)at; (void)len; }

#include "open_gate.c"

#define PHYS (OG_DMM_PHYS_MIN + 0x10000ull)
#define APPFW_BASE ((uintptr_t)0x5500000000ull)
/* The stored-record chain, in CP RAM no site touches (the test checks). */
enum { CHAIN_P = 0x1d00000, CHAIN_Q = 0x1d01000, CHAIN_LIST = 0x1d01100, CHAIN_RECORDS = 0x1d01200 };

static uint8_t *fd_at(long fd, uint64_t at, unsigned long n)
{
    if (fd == FD_MEM && at >= OG_AVCAM_PHYS && at - OG_AVCAM_PHYS + n <= avcam_bytes) return avcam + (at - OG_AVCAM_PHYS);
    if (fd == FD_SELF && at >= MPR_BASE && at - MPR_BASE + n <= mpr_bytes) return mpr + (at - MPR_BASE);
    return 0;
}

static void *og_mmap(unsigned long len, long fd, uint64_t offset)
{
    if (fd == FD_SYNC && offset == PHYS && len == 0x1000) return dmabuf;
    if (fd == FD_MEM && offset == OG_AVCAM_PHYS + OG_AVCAM_MAP_OFFSET && len == OG_AVCAM_MAP_BYTES &&
        OG_AVCAM_MAP_OFFSET + OG_AVCAM_MAP_BYTES <= avcam_bytes)
        return avcam + OG_AVCAM_MAP_OFFSET;
    return 0;
}

static uint64_t fake_alloc(uint32_t n, uint32_t *handle) { (void)n; *handle = 1; return PHYS; }
static void fake_free(uint32_t handle) { (void)handle; }
static int fake_dma(int direction, uint64_t src, uint64_t dst, uint32_t n)
{
    uint64_t cp_at = direction == 0 ? src : dst, phys = direction == 0 ? dst : src;
    if (cp_at + n > CP_BYTES || phys < PHYS || phys + n > PHYS + 0x1000) {
        printf("FAIL dma out of range: dir %d cp %#llx n %u\n", direction, (unsigned long long)cp_at, n);
        exit(1);
    }
    if (lost && lose_at >= cp_at && lose_at < cp_at + n) return -1;
    if (direction == 0) {
        memcpy(dmabuf + (phys - PHYS), cp + cp_at, n);
    } else {
        printf("w cp %#llx %u\n", (unsigned long long)cp_at, n);
        memcpy(cp + cp_at, dmabuf + (phys - PHYS), n);
        if (corrupt_at >= cp_at && corrupt_at < cp_at + n) {
            cp[corrupt_at] ^= 0xff;
            corrupt_at = 0;
        }
        if (lose_at && lose_at >= cp_at && lose_at < cp_at + n && cp[lose_at] == 0x37) lost = 1;
    }
    return 0;
}

void *ogm_dlsym(void *library, const char *name)
{
    (void)library;
    if (!strcmp(name, OG_SYM_DMM_ALLOC)) return (void *)fake_alloc;
    if (!strcmp(name, OG_SYM_DMM_FREE)) return (void *)fake_free;
    if (!strcmp(name, OG_SYM_DMA)) return (void *)fake_dma;
    return 0;
}

static unsigned movie_calls, native_calls, heal_call;
static unsigned heal_addr, heal_bytes;
static uint8_t heal_saved[2048];
static uint32_t dial_value;
static uint8_t guard[sizeof ogm_native_mode_words];

uintptr_t ogm_appfw_base(void) { return APPFW_BASE; }

const volatile uint32_t *ogm_call_native_mode(uintptr_t at)
{
    if (at != APPFW_BASE + OGM_NATIVE_MODE_VA) {
        printf("FAIL native_mode called at %#lx\n", (unsigned long)at);
        exit(1);
    }
    native_calls++;
    if (heal_call && native_calls == heal_call) memcpy(cp + heal_addr, heal_saved, heal_bytes);
    dial_value = native_calls <= movie_calls ? OG_DIAL_MOVIE : 1u;
    return &dial_value;
}

static PilotStatus memory_read(uintptr_t address, void *output, size_t length)
{
    if (address != APPFW_BASE + OGM_NATIVE_MODE_VA || length > sizeof guard) return PILOT_STATUS_RANGE;
    memcpy(output, guard, length);
    return PILOT_STATUS_OK;
}

static char mode_text[64];
static int has_mode;
static atomic_int finished;

static char fuse_text[64];
static int has_fuse;

static char ddx_text[64];
static int has_ddx;

static PilotStatus file_read(const PilotFileApi *file, const char *name, char *buffer, size_t capacity)
{
    (void)file;
    const char *text = 0;
    if (!strcmp(name, "mode.txt") && has_mode) text = mode_text;
    if (!strcmp(name, "fuse") && has_fuse) text = fuse_text;
    if (!strcmp(name, "ddx_fix") && has_ddx) text = ddx_text;
    if (!text) return PILOT_STATUS_NOT_FOUND;
    if (strlen(text) >= capacity) return PILOT_STATUS_RANGE;
    memcpy(buffer, text, strlen(text) + 1);
    return PILOT_STATUS_OK;
}

static PilotStatus file_write(const PilotFileApi *file, const char *name, const char *text)
{
    (void)file;
    if (strcmp(name, "fuse") || strlen(text) >= sizeof fuse_text) return PILOT_STATUS_INVALID_ARGUMENT;
    snprintf(fuse_text, sizeof fuse_text, "%s", text);
    has_fuse = 1;
    printf("fuse %.*s\n", (int)strcspn(text, "\n"), text);
    return PILOT_STATUS_OK;
}

static PilotStatus log_print(const PilotModuleLogApi *log, const char *message)
{
    (void)log;
    printf("log %s\n", message);
    if (!strncmp(message, "result=", 7)) atomic_store(&finished, 1);
    return PILOT_STATUS_OK;
}

static const PilotFileApi file_api = {sizeof file_api, 0, file_read, file_write, 0, 0, 0, 0};
static const PilotModuleLogApi mlog_api = {0, log_print};

static uint8_t *load(const char *path, uint32_t *size, uint32_t at, uint32_t total)
{
    FILE *f = fopen(path, "rb");
    if (!f) { perror(path); exit(2); }
    fseek(f, 0, SEEK_END);
    long n = ftell(f);
    fseek(f, 0, SEEK_SET);
    if (!total) total = (uint32_t)((n + 0xfff) & ~0xfffl);
    if (at + (uint32_t)n > total) { fprintf(stderr, "%s too large\n", path); exit(2); }
    uint8_t *p = malloc(total);
    memset(p, 0x5a, total);
    if (fread(p + at, 1, (size_t)n, f) != (size_t)n) { perror(path); exit(2); }
    fclose(f);
    *size = total;
    return p;
}

static void put32(uint32_t at, uint32_t value) { memcpy(cp + at, &value, 4); }

static void hex_into(uint8_t *dst, const char *hex)
{
    for (unsigned v; sscanf(hex, "%2x", &v) == 1; hex += 2) *dst++ = (uint8_t)v;
}

static void diff(const char *name, const uint8_t *before, const uint8_t *after, uint32_t n)
{
    for (uint32_t i = 0; i < n; i++)
        if (before[i] != after[i]) printf("d %s %#x %02x\n", name, i, after[i]);
}

int main(void)
{
    setvbuf(stdout, 0, _IOLBF, 0);
    cp = malloc(CP_BYTES);
    memset(cp, 0x5a, CP_BYTES);
    dmabuf = mmap(0, 0x2000, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0);
    mprotect(dmabuf + 0x1000, 0x1000, PROT_NONE);
    memcpy(guard, ogm_native_mode_words, sizeof guard);
    char line[8192], word[16], arg[8000];
    while (fgets(line, sizeof line, stdin)) {
        line[strcspn(line, "\n")] = 0;
        arg[0] = 0;
        if (sscanf(line, "%15s %7999[^\n]", word, arg) < 1) continue;
        if (!strcmp(word, "cp")) {
            uint32_t n;
            uint8_t *image = load(arg, &n, 0, 0);
            if (n > CP_BYTES - 0x108000) { fprintf(stderr, "%s too large\n", arg); return 2; }
            memcpy(cp + 0x108000, image, n);   /* CP VA = cpapp-b.bin offset + 0x108000 */
            free(image);
        } else if (!strcmp(word, "avcam")) {
            avcam = load(arg, &avcam_bytes, 0, 0);
        } else if (!strcmp(word, "mpr")) {
            mpr = load(arg, &mpr_bytes, 0, 0);
        } else if (!strcmp(word, "seed")) {
            unsigned addr;
            char hex[4096];
            if (sscanf(arg, "%x %4095s", &addr, hex) == 2 && addr < CP_BYTES) {
                heal_addr = addr;
                heal_bytes = (unsigned)(strlen(hex) / 2);
                if (heal_bytes > sizeof heal_saved || addr + heal_bytes > CP_BYTES) heal_bytes = 0;
                memcpy(heal_saved, cp + addr, heal_bytes);
                hex_into(cp + addr, hex);
            }
        } else if (!strcmp(word, "record")) {
            unsigned family, offset;
            char hex[4096];
            if (sscanf(arg, "%u %u %4095s", &family, &offset, hex) == 3 && family < 2)
                hex_into(cp + CHAIN_RECORDS + OG_RECORD_BYTES * family + offset, hex);
        } else if (!strcmp(word, "mode")) {
            has_mode = 1;
            snprintf(mode_text, sizeof mode_text, "%s", arg);
        } else if (!strcmp(word, "fuse")) {
            has_fuse = 1;
            snprintf(fuse_text, sizeof fuse_text, "%s\n", arg);
        } else if (!strcmp(word, "ddx")) {
            has_ddx = 1;
            snprintf(ddx_text, sizeof ddx_text, "%s", arg);
        } else if (!strcmp(word, "corrupt")) {
            corrupt_at = strtoull(arg, 0, 16);
        } else if (!strcmp(word, "lose")) {
            lose_at = strtoull(arg, 0, 16);
        } else if (!strcmp(word, "heal")) {
            heal_call = (unsigned)strtoul(arg, 0, 10);
        } else if (!strcmp(word, "dial")) {
            movie_calls = (unsigned)strtoul(arg, 0, 10);
        } else if (!strcmp(word, "guard")) {
            hex_into(guard, arg);
        } else if (!strcmp(word, "run")) {
            break;
        }
    }
    if (!avcam || !mpr) { fprintf(stderr, "avcam and mpr are required\n"); return 2; }
    snprintf(maps_text, sizeof maps_text, "%llx-%llx r-xp 00000000 00:00 0 /usr/lib/libmpr.so\n",
             MPR_BASE, MPR_BASE + mpr_bytes);
    /* The chain og_mem.c's locate() walks: root -> P -> Q -> {count 2, mode list, records}; NTSC's record first. */
    put32(OG_RECORD_ROOT + OG_RECORD_P_FIELD, CHAIN_P);
    put32(CHAIN_P + OG_RECORD_Q_FIELD, CHAIN_Q);
    put32(CHAIN_Q + OG_RECORD_COUNT_FIELD, 2);
    put32(CHAIN_Q + OG_RECORD_LIST_FIELD, CHAIN_LIST);
    put32(CHAIN_Q + OG_RECORD_RECORDS_FIELD, CHAIN_RECORDS);
    put32(CHAIN_LIST, OG_DRIVE_MODE_NTSC);
    put32(CHAIN_LIST + 4, OG_DRIVE_MODE_PAL);
    printf("records %#x %#x\n", (unsigned)CHAIN_RECORDS, (unsigned)(CHAIN_RECORDS + OG_RECORD_BYTES));

    uint8_t *cp0 = malloc(CP_BYTES), *avcam0 = malloc(avcam_bytes), *mpr0 = malloc(mpr_bytes);
    memcpy(cp0, cp, CP_BYTES);
    memcpy(avcam0, avcam, avcam_bytes);
    memcpy(mpr0, mpr, mpr_bytes);

    PilotApi api = {PILOT_ABI_VERSION, sizeof api, 0, 0, 0, memory_read, 0, 0, &file_api, 0, &mlog_api, 0, "emu"};
    PilotStatus status = pilot_module_init(&api);
    printf("init %d\n", (int)status);
    for (int i = 0; i < 20000 && !atomic_load(&finished); i++) {
        struct timespec pause = {0, 1000000};
        nanosleep(&pause, 0);
    }
    if (!atomic_load(&finished)) { printf("FAIL no result line\n"); return 1; }
    printf("calls %u\n", native_calls);
    diff("cp", cp0, cp, CP_BYTES);
    diff("avcam", avcam0, avcam, avcam_bytes);
    diff("mpr", mpr0, mpr, mpr_bytes);
    printf("end\n");
    return 0;
}
