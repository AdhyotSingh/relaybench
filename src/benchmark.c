#define _GNU_SOURCE
#include "benchmark.h"
#include "crc32.h"
#include "io.h"
#include "proc.h"
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <time.h>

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
    FILE *csv = fopen(c->output, "w");
    if (!csv) die("CSV open");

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
    if (fclose(csv)) die("CSV close");
    free(expected);
    free(times);
    free(data);
    fprintf(stderr, "%s/%s: verified %zu sizes, %u samples + %u warmups each, "
            "%u pre-flight checks%s; seed=%" PRIu64 "; service exited cleanly\n",
            tr, wl, c->nsizes, c->samples, c->warmups, checks,
            c->workload == WL_COPY ? " (private copy verified)" : "", c->seed);
}
