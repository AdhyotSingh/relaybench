#define _GNU_SOURCE
#include "workload.h"
#include "crc32.h"
#include "io.h"
#include "proc.h"
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

/* Copy workload: keep the compiler from treating stores into the private
 * buffer as dead. The buffer is heap memory reachable from `w`, and `w` is
 * read later by workload_verify_copy(), so the stores are already observable
 * across translation units. The empty asm with a "memory" clobber also makes
 * that explicit for whole-program/LTO builds: the compiler must assume the
 * asm reads all memory reachable from p. It emits no instructions. */
static inline void keep_stores(const void *p) {
    __asm__ __volatile__("" : : "r"(p) : "memory");
}

#ifdef RELAYBENCH_FAULTS
/* Test-only fault hooks, compiled into `ipcbench-fault` but never into the
 * benchmark binary. RELAYBENCH_FAULT=KIND:N acts on the Nth data message:
 *   reply:N  reply value is corrupted (bit 0 flipped)
 *   copy:N   one byte of the private copy is corrupted after receipt
 *   exit:N   the service exits abruptly instead of receiving the message */
static char fault_kind[16];
static unsigned long fault_at;
static void fault_load(void) {
    const char *spec = getenv("RELAYBENCH_FAULT");
    if (!spec) return;
    if (sscanf(spec, "%15[a-z]:%lu", fault_kind, &fault_at) != 2 || !fault_at)
        fail("bad RELAYBENCH_FAULT: %s", spec);
}
static int fault_now(const workload *w, const char *kind) {
    return fault_at && w->messages == fault_at && !strcmp(fault_kind, kind);
}
#endif

int workload_parse(const char *name, workload_kind *out) {
    if (!strcmp(name, "handoff") || !strcmp(name, "transfer")) *out = WL_HANDOFF;
    else if (!strcmp(name, "copy")) *out = WL_COPY;
    else if (!strcmp(name, "crc")) *out = WL_CRC;
    else return -1;
    return 0;
}

const char *workload_name(workload_kind kind) {
    switch (kind) {
    case WL_HANDOFF: return "handoff";
    case WL_COPY: return "copy";
    case WL_CRC: return "crc";
    }
    return "?";
}

#define POISON 0xA5

void workload_init(workload *w, workload_kind kind, size_t max_message, uint64_t seed) {
    memset(w, 0, sizeof *w);
    w->kind = kind;
    w->seed = seed;
    w->max_message = max_message;
    if (kind == WL_COPY) {
        w->dest = malloc(max_message);
        if (!w->dest) die("malloc private copy");
        /* Touch every page now, so first-use page faults are not timed. */
        memset(w->dest, POISON, max_message);
    } else {
        w->scratch = malloc(RB_SCRATCH_BYTES);
        if (!w->scratch) die("malloc scratch");
    }
#ifdef RELAYBENCH_FAULTS
    fault_load();
#endif
}

void workload_destroy(workload *w) {
    free(w->dest);
    free(w->scratch);
    w->dest = w->scratch = NULL;
}

void workload_begin(workload *w, uint32_t length) {
    if (!length || length > w->max_message)
        fail("service: invalid message length %" PRIu32, length);
    w->messages++;
#ifdef RELAYBENCH_FAULTS
    if (fault_now(w, "exit")) _exit(3);
#endif
    w->length = length;
    w->received = 0;
    w->crc = 0;
}

unsigned char *workload_stream_target(workload *w, size_t *max) {
    size_t remaining = w->length - w->received;
    if (w->kind == WL_COPY) {
        *max = remaining;
        return w->dest + w->received;
    }
    *max = remaining < RB_SCRATCH_BYTES ? remaining : RB_SCRATCH_BYTES;
    return w->scratch;
}

void workload_stream_commit(workload *w, const unsigned char *p, size_t k) {
    if (w->kind == WL_CRC) w->crc = crc32_update(w->crc, p, k);
    else if (w->kind == WL_COPY) keep_stores(p);
    w->received += (uint32_t)k;
}

void workload_chunk(workload *w, const unsigned char *chunk, size_t n) {
    switch (w->kind) {
    case WL_HANDOFF:
        break;                          /* metadata only; payload untouched */
    case WL_COPY:
        memcpy(w->dest + w->received, chunk, n);
        keep_stores(w->dest + w->received);
        break;
    case WL_CRC:
        w->crc = crc32_update(w->crc, chunk, n);
        break;
    }
    w->received += (uint32_t)n;
}

uint32_t workload_reply(workload *w) {
    uint32_t reply = w->kind == WL_CRC ? w->crc : w->received;
    w->last_length = w->length;
#ifdef RELAYBENCH_FAULTS
    if (fault_now(w, "reply")) reply ^= 1u;
    if (fault_now(w, "copy") && w->dest) w->dest[w->length / 2] ^= 0x01;
#endif
    return reply;
}

uint32_t workload_verify_copy(workload *w) {
    /* Only a copy workload with a completed, not yet verified message can be
     * verified; anything else (no message yet, a repeated request, another
     * workload) is rejected rather than reported as a vacuous success. */
    if (w->kind != WL_COPY || !w->last_length) return RB_VERIFY_REJECTED;
    uint32_t result = 0;
    for (uint32_t i = 0; i < w->last_length; i++) {
        if (w->dest[i] != payload_byte(w->seed, i)) {
            result = i + 1;     /* <= RB_MAX_MESSAGE, never RB_VERIFY_REJECTED */
            break;
        }
    }
    /* A later verified message must overwrite every byte it claims to. */
    memset(w->dest, POISON, w->last_length);
    w->last_length = 0;
    return result;
}

/* splitmix64 finalizer over a per-word counter. */
static uint64_t payload_word(uint64_t seed, uint64_t word) {
    uint64_t z = seed + (word + 1) * UINT64_C(0x9E3779B97F4A7C15);
    z = (z ^ (z >> 30)) * UINT64_C(0xBF58476D1CE4E5B9);
    z = (z ^ (z >> 27)) * UINT64_C(0x94D049BB133111EB);
    return z ^ (z >> 31);
}

unsigned char payload_byte(uint64_t seed, size_t index) {
    return (unsigned char)(payload_word(seed, index / 8) >> (8 * (index % 8)));
}

void payload_fill(unsigned char *buf, size_t n, uint64_t seed) {
    for (size_t i = 0; i < n; i++) buf[i] = payload_byte(seed, i);
}
