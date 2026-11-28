#include "transport.h"
#include "fault.h"
#include "io.h"
#include "proc.h"
#include <stdio.h>
#include <string.h>
#include <unistd.h>

/* The control value and every mismatch reply (1 + offset) must lie outside
 * the range of data lengths. */
_Static_assert(RB_MAX_MESSAGE < RB_VERIFY_COPY - 1, "control value collides with sizes");

int transport_parse(const char *name, transport_kind *out) {
    if (!strcmp(name, "pipe")) *out = TR_PIPE;
    else if (!strcmp(name, "shm")) *out = TR_SHM;
    else if (!strcmp(name, "socket")) *out = TR_SOCKET;
    else return -1;
    return 0;
}

const char *transport_name(transport_kind kind) {
    switch (kind) {
    case TR_PIPE: return "pipe";
    case TR_SHM: return "shm";
    case TR_SOCKET: return "socket";
    }
    return "?";
}

void transport_start(transport *t, transport_kind kind, size_t slot,
                     size_t max_message, workload_kind wl, uint64_t seed) {
    memset(t, 0, sizeof *t);
    t->kind = kind;
    t->max_message = max_message;
    t->slot = slot;
    t->request_fd = t->reply_fd = t->service_in = t->service_out = -1;
    if (kind == TR_SHM) shm_init(t);
    else fd_init(t);

    /* Captured before fork() so the service can detect a parent that died
     * before PR_SET_PDEATHSIG took effect. */
    pid_t parent = getpid();
#ifdef RELAYBENCH_FAULTS
    int race[2] = {-1, -1};
    if (fault_armed("cli-race", 1) && pipe(race) < 0) die("pipe");
#endif
    proc_apply_client_affinity();      /* before fork; the service resets */
    t->child = fork();
    if (t->child < 0) die("fork");
    if (!t->child) {
#ifdef RELAYBENCH_FAULTS
        if (race[0] >= 0) {
            /* Hold off until the client is certainly dead (EOF: its write
             * end closed), so the race below is taken deterministically. */
            char c;
            close(race[1]);
            while (read(race[0], &c, 1) != 0) {}
            close(race[0]);
        }
#endif
        proc_protect_service(parent);
        proc_apply_service_affinity();
        proc_report_affinity("service");
        fault_point("svc-start", 1);
        workload w;
        if (kind != TR_SHM) fd_after_fork(t, 1);
        /* Service buffers are allocated here, before any exchange. */
        workload_init(&w, wl, max_message, seed);
        if (kind == TR_SHM) shm_serve(t, &w);
        else fd_serve(t, &w);
        workload_destroy(&w);
        if (kind == TR_SHM) shm_cleanup(t, 1);
        else fd_cleanup(t);
        _exit(0);
    }
#ifdef RELAYBENCH_FAULTS
    if (race[0] >= 0) { close(race[0]); fault_kill_self("cli-race", 1); }
#endif
    fault_point("cli-start", 1);
    proc_report_affinity("client");
    proc_supervise(t->child);
    if (kind != TR_SHM) fd_after_fork(t, 0);
}

uint32_t transport_exchange(transport *t, const unsigned char *data, uint32_t length) {
    if (length && length != RB_VERIFY_COPY) t->sent++;
    uint32_t reply = t->kind == TR_SHM ? shm_exchange(t, data, length)
                                       : fd_exchange(t, data, length);
#ifdef RELAYBENCH_FAULTS
    if (length && length != RB_VERIFY_COPY && fault_armed("cli-kill-service", t->sent)) {
        fault_mark("cli-kill-service", t->sent);
        proc_kill_service();
    }
#endif
    return reply;
}

void transport_stop(transport *t) {
    /* One deadline covers the whole shutdown: delivering the request and
     * the service's exit. Announce the exit first, so the supervisor does
     * not mistake the service's orderly exit for a failure.
     *  - shm: the request needs the shared mutex, taken with a deadline
     *    (a live service that stalls while holding it cannot block us).
     *  - streams: the 4-byte request cannot block. The protocol is
     *    synchronous and every earlier request was consumed and answered,
     *    so the kernel buffer is empty and far larger than 4 bytes. A dead
     *    peer gives EPIPE (fatal; the exit hook kills and reaps). */
    struct timespec deadline = proc_deadline(RB_SHUTDOWN_TIMEOUT_MS);
    proc_expect_exit();
    if (t->kind == TR_SHM) {
        if (shm_request_shutdown(t, &deadline))
            fprintf(stderr, "shutdown request not delivered by the deadline\n");
    } else {
        transport_exchange(t, NULL, 0);
    }
    int failed = proc_wait_exit_until(&deadline);
    /* After an abnormal exit the synchronization objects may be abandoned
     * mid-operation: unmap them without destroying them. */
    if (t->kind == TR_SHM) shm_cleanup(t, !failed);
    else fd_cleanup(t);
    if (failed) fail("service failed; benchmark results discarded");
}
