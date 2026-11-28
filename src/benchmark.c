#define _GNU_SOURCE
#include "benchmark.h"
#include "crc32.h"
#include "fault.h"
#include "io.h"
#include "proc.h"
#include <errno.h>
#include <fcntl.h>
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

/* Output is all-or-nothing for regular files: rows go to a private
 * temporary file next to OUTPUT, which is renamed over OUTPUT only after the
 * service has exited cleanly. Any failure path removes the temporary file
 * (exit hook, or the supervisor before it aborts). Non-regular outputs
 * (devices, FIFOs, symlinks) are written in place; for those, the nonzero
 * exit status is the only signal that output is incomplete. A client killed
 * by SIGKILL cannot clean up, and may leave OUTPUT.partial.PID behind; it
 * never creates OUTPUT. */
static char tmp_path[4096];
static int tmp_live;

static FILE *open_output(const char *path) {
    struct stat st;
    if (lstat(path, &st) == 0 ? !S_ISREG(st.st_mode) : errno != ENOENT) {
        FILE *f = fopen(path, "w");
        if (!f) die("CSV open");
        return f;
    }
    if (snprintf(tmp_path, sizeof tmp_path, "%s.partial.%ld", path, (long)getpid())
        >= (int)sizeof tmp_path) fail("output path too long");
    /* O_EXCL: never reuse or truncate an existing file of that name. */
    int fd = open(tmp_path, O_WRONLY | O_CREAT | O_EXCL | O_CLOEXEC, 0666);
    if (fd < 0) die("CSV open");
    tmp_live = 1;
    proc_set_discard_path(tmp_path);
    FILE *f = fdopen(fd, "w");
    if (!f) die("CSV fdopen");
    return f;
}

static void commit_output(FILE *f, const char *path) {
    if (fclose(f)) die("CSV close");    /* flush errors surface here */
    if (tmp_live) {
#ifdef RELAYBENCH_FAULTS
        /* Test-only: make rename() fail for real (a non-empty directory now
         * occupies the destination name). */
        if (fault_armed("rename-fail", 1)) {
            char inner[4200];
            snprintf(inner, sizeof inner, "%s/blocker", path);
            if (mkdir(path, 0777) || close(open(inner, O_WRONLY | O_CREAT, 0666)))
                die("fault rename-fail setup");
        }
#endif
        /* Failure leaves the temporary file registered, so the exit hook
         * removes it. rename() publishes atomically but is not made
         * crash-durable (no fsync). */
        if (rename(tmp_path, path)) die("CSV rename");
        tmp_live = 0;
        proc_set_discard_path(NULL);
    }
}

static uint64_t now_ns(void) {
    struct timespec t;
    if (clock_gettime(CLOCK_MONOTONIC, &t)) die("clock_gettime");
    return (uint64_t)t.tv_sec * 1000000000u + (uint64_t)t.tv_nsec;
}

static void verify(uint32_t got, uint32_t expected, uint32_t length, const char *what) {
    if (got != expected)
        fail("%s mismatch length=%" PRIu32 " got=%08" PRIx32 " expected=%08" PRIx32,
             what, length, got, expected);
}

/* Computed before the timer starts; checked after it stops. */
static uint32_t expected_reply(const bench_config *c, const unsigned char *data, uint32_t n) {
    return c->workload == WL_CRC ? crc32_update(0, data, n) : n;
}

/* Pre-flight sizes around the chunking boundaries of the chosen transport,
 * plus the largest configured size. Returns the count. */
#define MAX_PREFLIGHT 32
static size_t preflight_sizes(const bench_config *c, uint32_t largest, uint32_t *out) {
    uint64_t units[2];
    size_t nunits = 0, n = 0;
    if (c->transport == TR_SHM) units[nunits++] = c->slot;
    else { units[nunits++] = 65536; units[nunits++] = RB_SCRATCH_BYTES; }
    uint64_t cand[MAX_PREFLIGHT];
    size_t k = 0;
    cand[k++] = 1;
    for (size_t i = 0; i < nunits; i++) {
        uint64_t u = units[i];
        cand[k++] = u - 1; cand[k++] = u; cand[k++] = u + 1;
        cand[k++] = 2 * u - 1; cand[k++] = 2 * u + 1;
        cand[k++] = 3 * u + 7;          /* multiple refills, short tail */
    }
    cand[k++] = largest > 1 ? largest - 1 : 1;
    cand[k++] = largest;
    for (size_t i = 0; i < k; i++)
        if (cand[i] >= 1 && cand[i] <= RB_MAX_MESSAGE) out[n++] = (uint32_t)cand[i];
    return n;
}

void benchmark_run(const bench_config *c) {
    uint32_t largest = 0;
    for (size_t i = 0; i < c->nsizes; i++)
        if (c->sizes[i] > largest) largest = c->sizes[i];
    uint32_t pre[MAX_PREFLIGHT];
    size_t npre = preflight_sizes(c, largest, pre);
    size_t buffer = largest;
    for (size_t i = 0; i < npre; i++)
        if (pre[i] > buffer) buffer = pre[i];

    /* Start the service first, so it inherits neither the client's message
     * and sample buffers nor the CSV stream. */
    transport t;
    transport_start(&t, c->transport, c->slot, buffer, c->workload, c->seed);

    unsigned char *data = malloc(buffer);
    uint64_t *times = malloc((size_t)c->samples * sizeof *times);
    uint32_t *expected = malloc(c->nsizes * sizeof *expected);
    if (!data || !times || !expected) die("malloc");
    payload_fill(data, buffer, c->seed);
    for (size_t i = 0; i < c->nsizes; i++)
        expected[i] = expected_reply(c, data, c->sizes[i]);
    FILE *csv = open_output(c->output);

    /* Correctness pre-flight (untimed). The canonical CRC vector, then each
     * boundary size; the copy workload also verifies its private copy. */
    static const unsigned char vector[] = "123456789";
    unsigned checks = 0;
    verify(transport_exchange(&t, vector, 9),
           c->workload == WL_CRC ? UINT32_C(0xCBF43926) : 9, 9, "vector");
    checks++;
    for (size_t i = 0; i < npre; i++) {
        uint32_t n = pre[i];
        verify(transport_exchange(&t, data, n), expected_reply(c, data, n), n, "pre-flight");
        checks++;
        if (c->workload == WL_COPY) {
            uint32_t r = transport_exchange(&t, NULL, RB_VERIFY_COPY);
            if (r == RB_VERIFY_REJECTED)
                fail("copy verification request rejected by service length=%" PRIu32, n);
            if (r) fail("copy verification failed length=%" PRIu32
                        " first_bad_offset=%" PRIu32, n, r - 1);
        }
    }

    const char *tr = transport_name(c->transport), *wl = workload_name(c->workload);
    char slot[32] = "";
    if (c->transport == TR_SHM) snprintf(slot, sizeof slot, "%zu", c->slot);
    if (fprintf(csv, "transport,workload,bytes,slot_bytes,sample,latency_ns\n") < 0)
        die("CSV header");
    for (size_t s = 0; s < c->nsizes; s++) {
        uint32_t n = c->sizes[s];
        for (unsigned i = 0; i < c->warmups; i++)
            verify(transport_exchange(&t, data, n), expected[s], n, "warmup");
        for (unsigned i = 0; i < c->samples; i++) {
            uint64_t begin = now_ns();
            uint32_t got = transport_exchange(&t, data, n);
            times[i] = now_ns() - begin;
            verify(got, expected[s], n, "sample");
        }
        for (unsigned i = 0; i < c->samples; i++)
            if (fprintf(csv, "%s,%s,%" PRIu32 ",%s,%u,%" PRIu64 "\n",
                        tr, wl, n, slot, i, times[i]) < 0)
                die("CSV write");
    }
    transport_stop(&t);
    commit_output(csv, c->output);
    free(expected);
    free(times);
    free(data);
    fprintf(stderr, "%s/%s: verified %zu sizes, %u samples + %u warmups each, "
            "%u pre-flight checks%s; seed=%" PRIu64 "; service exited cleanly\n",
            tr, wl, c->nsizes, c->samples, c->warmups, checks,
            c->workload == WL_COPY ? " (private copy verified)" : "", c->seed);
}
