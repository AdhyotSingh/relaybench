#define _GNU_SOURCE
/* Single-slot shared-memory transport.
 *
 * One anonymous MAP_SHARED mapping holds a process-shared mutex and condition
 * variable, the protocol state and one data slot whose capacity is chosen at
 * run time and fixed before fork(). Each request is one header handoff, then
 * ceil(length / capacity) slot handoffs, then one reply. The client never
 * overwrites a full slot. Every wait is a predicate loop around
 * pthread_cond_wait(), with no spinning or sleeping. Messages larger than the
 * slot are sent as consecutive slot-sized chunks (the last may be shorter).
 *
 * Known limitation (deferred to M4): if either process dies while the other
 * waits, the survivor blocks indefinitely. */
#include "io.h"
#include "proc.h"
#include "transport.h"
#include <inttypes.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <pthread.h>
#include <string.h>
#include <sys/mman.h>

struct shm_region {
    pthread_mutex_t mutex;
    pthread_cond_t changed;
    int header, full, replied;
    uint32_t length, used, reply;
    size_t capacity;            /* informational copy; never trusted */
    unsigned char data[];       /* `capacity` bytes */
};

void shm_init(transport *t) {
    if (!t->slot || t->slot > RB_MAX_SLOT) fail("invalid shared-memory slot capacity");
    size_t header = offsetof(struct shm_region, data);
    if (t->slot > SIZE_MAX - header) fail("shared-memory size overflow");
    t->region_bytes = header + t->slot;
    struct shm_region *s = mmap(NULL, t->region_bytes, PROT_READ | PROT_WRITE,
                                MAP_SHARED | MAP_ANONYMOUS, -1, 0);
    if (s == MAP_FAILED) die("mmap");
    memset(s, 0, t->region_bytes);   /* also pre-faults the whole slot */
    s->capacity = t->slot;
    pthread_mutexattr_t ma;
    pthread_condattr_t ca;
    check(pthread_mutexattr_init(&ma), "pthread_mutexattr_init");
    check(pthread_condattr_init(&ca), "pthread_condattr_init");
    check(pthread_mutexattr_setpshared(&ma, PTHREAD_PROCESS_SHARED), "mutex pshared");
    check(pthread_condattr_setpshared(&ca, PTHREAD_PROCESS_SHARED), "cond pshared");
    check(pthread_mutex_init(&s->mutex, &ma), "pthread_mutex_init");
    check(pthread_cond_init(&s->changed, &ca), "pthread_cond_init");
    check(pthread_mutexattr_destroy(&ma), "pthread_mutexattr_destroy");
    check(pthread_condattr_destroy(&ca), "pthread_condattr_destroy");
    t->region = s;
    fprintf(stderr, "shm_slot_bytes=%zu shm_mapping_bytes=%zu\n", t->slot, t->region_bytes);
}

static void wait_changed(struct shm_region *s) {
    check(pthread_cond_wait(&s->changed, &s->mutex), "pthread_cond_wait");
}

static void signal_changed(struct shm_region *s) {
    check(pthread_cond_signal(&s->changed), "pthread_cond_signal");
}

void shm_serve(transport *t, workload *w) {
    struct shm_region *s = t->region;
    const size_t capacity = t->slot;    /* private copy, fixed before fork */
    check(pthread_mutex_lock(&s->mutex), "pthread_mutex_lock");
    for (;;) {
        while (!s->header) wait_changed(s);
        uint32_t length = s->length;
        s->header = 0;
        if (!length) break;
        if (length == RB_VERIFY_COPY) {
            s->reply = workload_verify_copy(w);
        } else {
            workload_begin(w, length);
            while (w->received < length) {
                while (!s->full) wait_changed(s);
                uint32_t used = s->used;
                if (!used || used > capacity || used > length - w->received)
                    fail("service: invalid shared chunk %" PRIu32, used);
                workload_chunk(w, s->data, used);
                s->full = 0;
                signal_changed(s);
            }
            s->reply = workload_reply(w);
        }
        s->replied = 1;
        signal_changed(s);
    }
    check(pthread_mutex_unlock(&s->mutex), "pthread_mutex_unlock");
}

uint32_t shm_exchange(transport *t, const unsigned char *data, uint32_t length) {
    struct shm_region *s = t->region;
    const size_t capacity = t->slot;
    uint32_t reply = 0;
    check(pthread_mutex_lock(&s->mutex), "pthread_mutex_lock");
    s->length = length;
    s->header = 1;
    s->replied = 0;
    signal_changed(s);
    if (length != RB_VERIFY_COPY) {
        for (uint32_t sent = 0; sent < length;) {
            while (s->full) wait_changed(s);
            uint32_t n = length - sent;
            if (n > capacity) n = (uint32_t)capacity;
            memcpy(s->data, data + sent, n);
            s->used = n;
            s->full = 1;
            sent += n;
            signal_changed(s);
        }
    }
    if (length) {
        while (!s->replied) wait_changed(s);
        reply = s->reply;
    }
    check(pthread_mutex_unlock(&s->mutex), "pthread_mutex_unlock");
    return reply;
}

/* Service: unmap only. Client (after reaping the service): destroy the
 * synchronization objects, then unmap. */
void shm_cleanup(transport *t) {
    if (!t->region) return;
    if (t->child > 0) {
        check(pthread_cond_destroy(&t->region->changed), "pthread_cond_destroy");
        check(pthread_mutex_destroy(&t->region->mutex), "pthread_mutex_destroy");
    }
    if (munmap(t->region, t->region_bytes)) die("munmap");
    t->region = NULL;
}
