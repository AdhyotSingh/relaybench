#define _GNU_SOURCE
/* Command-line parsing and benchmark configuration. */
#include "benchmark.h"
#include "crc32.h"
#include "fault.h"
#include "proc.h"
#include <errno.h>
#include <getopt.h>
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define CPU_LIMIT 65536u     /* far above CPU_SETSIZE; avoids overflow */

static const char usage_text[] =
    "usage: ipcbench [OPTIONS] TRANSPORT WORKLOAD SAMPLES WARMUPS OUTPUT.csv\n"
    "\n"
    "  TRANSPORT   pipe | shm | socket\n"
    "  WORKLOAD    handoff | copy | crc   (\"transfer\" = legacy alias for handoff)\n"
    "  SAMPLES     timed round trips per message size, 1..1000000\n"
    "  WARMUPS     untimed round trips per message size, 0..1000000\n"
    "  OUTPUT.csv  raw per-sample latencies\n"
    "\n"
    "options (SIZE = bytes, optionally suffixed K, KiB, M or MiB; binary units):\n"
    "  --slot-size SIZE  shared-memory slot capacity, 1..16MiB (default 256KiB; shm only)\n"
    "  --min-size SIZE   first sweep size (default 1)\n"
    "  --max-size SIZE   last sweep size, at most 16MiB (default 1MiB)\n"
    "                    the sweep doubles from --min-size and ends with --max-size\n"
    "  --sizes LIST      explicit comma-separated sizes instead of a sweep\n"
    "  --seed N          payload seed, 0..2^64-1 (default 20261128)\n"
    "  --client-cpu N    pin the client (and its supervisor thread) to allowed CPU N\n"
    "  --service-cpu N   pin the service to allowed CPU N (default: unpinned)\n"
    "  -h, --help        show this help\n";

static _Noreturn void usage_error(const char *fmt, const char *arg) {
    fputs("ipcbench: ", stderr);
    fprintf(stderr, fmt, arg);
    fputs("\n\n", stderr);
    fputs(usage_text, stderr);
    exit(2);
}

/* Decimal digits only: no sign, whitespace or base prefix. */
static int parse_u64(const char *s, const char **end, uint64_t *out) {
    uint64_t v = 0;
    const char *p = s;
    if (*p < '0' || *p > '9') return -1;
    for (; *p >= '0' && *p <= '9'; p++) {
        unsigned d = (unsigned)(*p - '0');
        if (v > (UINT64_MAX - d) / 10) return -1;
        v = v * 10 + d;
    }
    *end = p;
    *out = v;
    return 0;
}

static unsigned parse_count(const char *s, unsigned min, unsigned max, const char *what) {
    uint64_t v;
    const char *end;
    if (parse_u64(s, &end, &v) || *end || v < min || v > max)
        usage_error(what, s);
    return (unsigned)v;
}

static uint64_t parse_size_until(const char *s, const char *stop, uint64_t min,
                                 uint64_t max, const char *what) {
    uint64_t v, mul = 1;
    const char *end;
    if (parse_u64(s, &end, &v)) usage_error(what, s);
    size_t rest = (size_t)(stop - end);
    if (rest == 0) mul = 1;
    else if ((rest == 1 && !strncmp(end, "K", 1)) || (rest == 3 && !strncmp(end, "KiB", 3)))
        mul = 1024;
    else if ((rest == 1 && !strncmp(end, "M", 1)) || (rest == 3 && !strncmp(end, "MiB", 3)))
        mul = 1024 * 1024;
    else usage_error(what, s);
    if (v > UINT64_MAX / mul) usage_error(what, s);
    v *= mul;
    if (v < min || v > max) usage_error(what, s);
    return v;
}

static uint64_t parse_size(const char *s, uint64_t min, uint64_t max, const char *what) {
    return parse_size_until(s, s + strlen(s), min, max, what);
}

static void parse_list(const char *s, bench_config *c) {
    const char *p = s;
    c->nsizes = 0;
    for (;;) {
        const char *comma = strchr(p, ',');
        const char *stop = comma ? comma : p + strlen(p);
        if (stop == p) usage_error("empty entry in --sizes: '%s'", s);
        if (c->nsizes == RB_MAX_SIZES) usage_error("too many --sizes (max 4096): '%s'", s);
        char item[64];
        size_t len = (size_t)(stop - p);
        if (len >= sizeof item) usage_error("invalid size in --sizes: '%s'", s);
        memcpy(item, p, len);
        item[len] = '\0';
        c->sizes[c->nsizes++] = (uint32_t)parse_size_until(
            item, item + len, 1, RB_MAX_MESSAGE, "invalid size in --sizes: '%s'");
        if (!comma) break;
        p = comma + 1;
    }
}

int main(int argc, char **argv) {
    enum { OPT_SLOT = 256, OPT_MIN, OPT_MAX, OPT_SIZES, OPT_SEED, OPT_CCPU, OPT_SCPU };
    static const struct option options[] = {
        {"slot-size", required_argument, NULL, OPT_SLOT},
        {"min-size", required_argument, NULL, OPT_MIN},
        {"max-size", required_argument, NULL, OPT_MAX},
        {"sizes", required_argument, NULL, OPT_SIZES},
        {"seed", required_argument, NULL, OPT_SEED},
        {"client-cpu", required_argument, NULL, OPT_CCPU},
        {"service-cpu", required_argument, NULL, OPT_SCPU},
        {"help", no_argument, NULL, 'h'},
        {NULL, 0, NULL, 0},
    };
    static bench_config c;
    int seen[OPT_SCPU + 1] = {0};
    int cpu[2] = {-1, -1};
    proc_affinity_init();
    uint64_t min_size = 1, max_size = 1u << 20;
    const char *sizes_arg = NULL;
    c.slot = RB_DEFAULT_SLOT;
    c.seed = RB_DEFAULT_SEED;

    opterr = 0;
    int opt;
    /* "+" stops at the first positional, so e.g. a WARMUPS of "-1" is
     * rejected as a count instead of being mistaken for an option. */
    while ((opt = getopt_long(argc, argv, "+h", options, NULL)) != -1) {
        if (opt == 'h') { fputs(usage_text, stdout); return 0; }
        if (opt == '?') usage_error("unknown or incomplete option '%s'", argv[optind - 1]);
        if (seen[opt]++) usage_error("option given more than once (value '%s')", optarg);
        switch (opt) {
        case OPT_SLOT:
            c.slot = (size_t)parse_size(optarg, 1, RB_MAX_SLOT, "invalid --slot-size '%s'");
            break;
        case OPT_MIN:
            min_size = parse_size(optarg, 1, RB_MAX_MESSAGE, "invalid --min-size '%s'");
            break;
        case OPT_MAX:
            max_size = parse_size(optarg, 1, RB_MAX_MESSAGE, "invalid --max-size '%s'");
            break;
        case OPT_SIZES:
            sizes_arg = optarg;
            break;
        case OPT_CCPU:
        case OPT_SCPU: {
            uint64_t v;
            const char *end;
            if (parse_u64(optarg, &end, &v) || *end || v >= CPU_LIMIT || !proc_cpu_allowed((long)v))
                usage_error("CPU '%s' is not in this process's allowed CPU set", optarg);
            cpu[opt == OPT_SCPU] = (int)v;
            break;
        }
        case OPT_SEED: {
            const char *end;
            if (parse_u64(optarg, &end, &c.seed) || *end)
                usage_error("invalid --seed '%s'", optarg);
            break;
        }
        }
    }
    if (argc - optind != 5) usage_error("expected 5 positional arguments%s", "");
    char **pos = argv + optind;
    if (transport_parse(pos[0], &c.transport)) usage_error("unknown transport '%s'", pos[0]);
    if (workload_parse(pos[1], &c.workload)) usage_error("unknown workload '%s'", pos[1]);
    c.samples = parse_count(pos[2], 1, 1000000, "invalid SAMPLES '%s' (1..1000000)");
    c.warmups = parse_count(pos[3], 0, 1000000, "invalid WARMUPS '%s' (0..1000000)");
    c.output = pos[4];
    if (seen[OPT_SLOT] && c.transport != TR_SHM)
        usage_error("--slot-size applies only to the shm transport, not '%s'", pos[0]);
    if (sizes_arg && (seen[OPT_MIN] || seen[OPT_MAX]))
        usage_error("--sizes cannot be combined with --min-size/--max-size%s", "");
    if (sizes_arg) {
        parse_list(sizes_arg, &c);
    } else {
        if (min_size > max_size) usage_error("--min-size exceeds --max-size%s", "");
        uint64_t n = min_size;
        while (n <= max_size) {   /* at most 25 doublings below 16 MiB */
            c.sizes[c.nsizes++] = (uint32_t)n;
            n *= 2;
        }
        if (c.sizes[c.nsizes - 1] != max_size) c.sizes[c.nsizes++] = (uint32_t)max_size;
    }

    proc_set_affinity(cpu[0], cpu[1]);
    proc_init();
    fault_init();
    if (crc32_selftest()) fail("CRC selftest failed");
    benchmark_run(&c);
    return 0;
}
