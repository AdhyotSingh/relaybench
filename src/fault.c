/* Test-only fault injection (see include/fault.h). Empty unless built with
 * -DRELAYBENCH_FAULTS.
 *
 * Service sites (N = service data-message count):
 *   svc-start            before the protocol, after parent-death protection
 *   svc-header           stream: after 1 byte of message N's header
 *   svc-begin            after message N's header (shm: holding the mutex)
 *   svc-chunk            after the first chunk/read of message N
 *                        (shm: holding the mutex, mid multi-chunk message)
 *   svc-chunk-signaled   shm: after releasing a chunk and signaling the
 *                        client, still holding the mutex
 *   svc-reply            payload consumed, before the reply is published
 *   svc-stall-shutdown   N=1: on receiving the shutdown request, stay alive
 *                        but stop forever (shm: holding the mutex); tests
 *                        the shutdown deadline against a live, stalled peer
 *   rename-fail          make the final output rename fail (benchmark.c)
 *   svc-kill-parent      payload consumed: SIGKILL the client (which is
 *                        waiting for the reply), then continue
 *   exit                 _exit(3) at message N (orderly exit, no reply)
 *   reply                corrupt message N's reply
 *   copy                 corrupt message N's private copy
 * Client sites (N = client data-message count):
 *   cli-start            right after fork(), before supervision starts
 *   cli-race             right after fork(); the service waits for the
 *                        client to be dead before requesting
 *                        PR_SET_PDEATHSIG (forces the fork/registration race)
 *   cli-locked           shm: holding the mutex, before publishing the header
 *   cli-header-signaled  shm: header published and signaled, holding mutex
 *   cli-chunk            after the first chunk of message N (stream: header
 *                        and part of the payload written)
 *   cli-kill-service     after message N's reply: SIGKILL the service (shm:
 *                        the service is then inside pthread_cond_wait
 *                        waiting for the next request) */
#ifdef RELAYBENCH_FAULTS
#define _GNU_SOURCE
#include "fault.h"
#include "proc.h"
#include <inttypes.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

static char site_armed[32];
static unsigned long at;
static int passive, pdeath_off;

uint64_t fault_now_ns(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (uint64_t)t.tv_sec * 1000000000u + (uint64_t)t.tv_nsec;
}

void fault_init(void) {
    const char *spec = getenv("RELAYBENCH_FAULT");
    if (spec && (sscanf(spec, "%31[a-z-]:%lu", site_armed, &at) != 2 || !at))
        fail("bad RELAYBENCH_FAULT: %s", spec);
    const char *w = getenv("RELAYBENCH_FAULT_WATCHDOG");
    passive = w && !strcmp(w, "passive");
    const char *p = getenv("RELAYBENCH_FAULT_PDEATHSIG");
    pdeath_off = p && !strcmp(p, "off");
}

int fault_armed(const char *site, unsigned long n) {
    return at && n == at && !strcmp(site, site_armed);
}

void fault_mark(const char *site, unsigned long n) {
    dprintf(2, "FAULT-INJECTED site=%s n=%lu pid=%d t_ns=%" PRIu64 "\n",
            site, n, (int)getpid(), fault_now_ns());
}

_Noreturn void fault_kill_self(const char *site, unsigned long n) {
    fault_mark(site, n);
    raise(SIGKILL);
    _exit(99);                  /* not reached */
}

void fault_point(const char *site, unsigned long n) {
    if (fault_armed(site, n)) fault_kill_self(site, n);
}

void fault_stall(const char *site, unsigned long n) {
    if (!fault_armed(site, n)) return;
    fault_mark(site, n);
    for (;;) pause();
}

int fault_watchdog_passive(void) { return passive; }
int fault_pdeathsig_off(void) { return pdeath_off; }
#else
typedef int relaybench_fault_unused;    /* ISO C forbids an empty unit */
#endif
