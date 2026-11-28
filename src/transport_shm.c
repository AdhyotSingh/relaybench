#define _GNU_SOURCE
/* Single-slot shared-memory transport.
 *
 * One anonymous MAP_SHARED mapping holds a process-shared, robust mutex and a
 * process-shared condition variable, the protocol state and one data slot
 * whose capacity is chosen at run time and fixed before fork(). Each request
 * is one header handoff, then ceil(length / capacity) slot handoffs, then one
 * reply. The client never overwrites a full slot. Every wait is a predicate
 * loop around pthread_cond_wait(), with no spinning or sleeping.
 *
 * Failure handling is fail-stop:
 *  - Robust mutex: if the peer died holding the mutex, the next lock (or the
 *    re-lock inside pthread_cond_wait) returns EOWNERDEAD. The shared state
 *    may then be half-updated, so we never call pthread_mutex_consistent()
 *    and never continue: the process reports the failure and exits. The
 *    mutex is not unlocked (ownership is released by process exit, and the
 *    robust-futex list marks it owner-dead again for anyone else).
 *    ENOTRECOVERABLE is reported the same way; no lock was obtained, so
 *    nothing is unlocked.
 *  - Condition variables are not robust: a waiter whose peer died without
 *    holding the mutex is never woken. Bounded detection therefore does not
 *    depend on this file: the client's supervisor thread (proc.c) sees the
 *    service exit through waitid(), and the service is killed on client death
 *    by PR_SET_PDEATHSIG. */
#include "fault.h"
#include "io.h"
#include "proc.h"
#include "transport.h"
#include <errno.h>
#include <inttypes.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <pthread.h>
#include <string.h>
#include <sys/mman.h>
#include <time.h>

struct shm_region {
    pthread_mutex_t mutex;
    pthread_cond_t changed;
    int header, full, replied;
    uint32_t length, used, reply;
    size_t capacity;            /* informational copy; never trusted */
    unsigned char data[];       /* `capacity` bytes */
};

/* Fatal: the peer or the synchronization state cannot be trusted. */
static _Noreturn void sync_failure(const char *op, int rc) {
    if (rc == EOWNERDEAD)
        fail("shm: peer died holding the shared mutex (%s: EOWNERDEAD); shared state "
             "is untrusted, benchmark aborted (fail-stop)", op);
    if (rc == ENOTRECOVERABLE)
        fail("shm: shared mutex is not recoverable (%s: ENOTRECOVERABLE); benchmark "
             "aborted (fail-stop)", op);
    errno = rc;
    die(op);
}

static void lock(struct shm_region *s) {
    int rc = pthread_mutex_lock(&s->mutex);
    if (rc) sync_failure("pthread_mutex_lock", rc);
}

static void unlock(struct shm_region *s) {
    int rc = pthread_mutex_unlock(&s->mutex);
    if (rc) sync_failure("pthread_mutex_unlock", rc);
}

/* Returns only with the mutex held and owned consistently. */
static void wait_changed(struct shm_region *s) {
    int rc = pthread_cond_wait(&s->changed, &s->mutex);
    if (rc) sync_failure("pthread_cond_wait", rc);
}

static void signal_changed(struct shm_region *s) {
    int rc = pthread_cond_signal(&s->changed);
    if (rc) sync_failure("pthread_cond_signal", rc);
}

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
    int rc, stage = 0;
    const char *what = "pthread_mutexattr_init";
    if ((rc = pthread_mutexattr_init(&ma))) goto fail;
    stage = 1; what = "pthread_condattr_init";
    if ((rc = pthread_condattr_init(&ca))) goto fail;
    stage = 2; what = "mutex attributes (pshared, robust)";
    if ((rc = pthread_mutexattr_setpshared(&ma, PTHREAD_PROCESS_SHARED)) ||
        (rc = pthread_mutexattr_setrobust(&ma, PTHREAD_MUTEX_ROBUST)) ||
        (rc = pthread_condattr_setpshared(&ca, PTHREAD_PROCESS_SHARED))) goto fail;
    what = "pthread_mutex_init";
    if ((rc = pthread_mutex_init(&s->mutex, &ma))) goto fail;
    stage = 3; what = "pthread_cond_init";
    if ((rc = pthread_cond_init(&s->changed, &ca))) goto fail;
    pthread_mutexattr_destroy(&ma);
    pthread_condattr_destroy(&ca);
    t->region = s;
    fprintf(stderr, "shm_slot_bytes=%zu shm_mapping_bytes=%zu\n", t->slot, t->region_bytes);
    return;
fail:
    /* Partial initialization, before fork(): undo what succeeded. */
    if (stage >= 3) pthread_mutex_destroy(&s->mutex);
    if (stage >= 2) pthread_condattr_destroy(&ca);
    if (stage >= 1) pthread_mutexattr_destroy(&ma);
    munmap(s, t->region_bytes);
    errno = rc;
    die(what);
}

void shm_serve(transport *t, workload *w) {
    struct shm_region *s = t->region;
    const size_t capacity = t->slot;    /* private copy, fixed before fork */
    lock(s);
    for (;;) {
        while (!s->header) wait_changed(s);
        uint32_t length = s->length;
        s->header = 0;
        if (!length) { fault_stall("svc-stall-shutdown", 1); break; }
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
                fault_point("svc-chunk-signaled", w->messages);
            }
            s->reply = workload_reply(w);
        }
        s->replied = 1;
        signal_changed(s);
    }
    unlock(s);
}

uint32_t shm_exchange(transport *t, const unsigned char *data, uint32_t length) {
    struct shm_region *s = t->region;
    const size_t capacity = t->slot;
    uint32_t reply = 0;
    lock(s);
    fault_point("cli-locked", t->sent);
    s->length = length;
    s->header = 1;
    s->replied = 0;
    signal_changed(s);
    fault_point("cli-header-signaled", t->sent);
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
            if (sent < length) fault_point("cli-chunk", t->sent);
        }
    }
    if (length) {
        while (!s->replied) wait_changed(s);
        reply = s->reply;
    }
    unlock(s);
    return reply;
}

int shm_request_shutdown(transport *t, const struct timespec *deadline) {
    struct shm_region *s = t->region;
    int rc = pthread_mutex_clocklock(&s->mutex, CLOCK_MONOTONIC, deadline);
    if (rc == ETIMEDOUT) return -1;
    if (rc) sync_failure("pthread_mutex_clocklock", rc);
    s->length = 0;
    s->header = 1;
    signal_changed(s);
    unlock(s);
    return 0;
}

/* Service: unmap only. Client after a normal service exit: destroy the
 * synchronization objects, then unmap. After an abnormal exit the objects may
 * have been abandoned mid-operation, and destroying them is not safe (it may
 * fail or block), so the client only unmaps. */
void shm_cleanup(transport *t, int peer_ok) {
    if (!t->region) return;
    if (t->child > 0 && peer_ok) {
        check(pthread_cond_destroy(&t->region->changed), "pthread_cond_destroy");
        check(pthread_mutex_destroy(&t->region->mutex), "pthread_mutex_destroy");
    }
    if (munmap(t->region, t->region_bytes)) die("munmap");
    t->region = NULL;
}
