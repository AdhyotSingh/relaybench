#include "transport.h"
#include "io.h"
#include "proc.h"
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

    t->child = fork();
    if (t->child < 0) die("fork");
    if (!t->child) {
        workload w;
        if (kind != TR_SHM) fd_after_fork(t, 1);
        /* Service buffers are allocated here, before any exchange. */
        workload_init(&w, wl, max_message, seed);
        if (kind == TR_SHM) shm_serve(t, &w);
        else fd_serve(t, &w);
        workload_destroy(&w);
        if (kind == TR_SHM) shm_cleanup(t);
        else fd_cleanup(t);
        _exit(0);
    }
    proc_register_child(t->child);
    if (kind != TR_SHM) fd_after_fork(t, 0);
}

uint32_t transport_exchange(transport *t, const unsigned char *data, uint32_t length) {
    return t->kind == TR_SHM ? shm_exchange(t, data, length)
                             : fd_exchange(t, data, length);
}

void transport_stop(transport *t) {
    transport_exchange(t, NULL, 0);
    int failed = proc_wait_child();
    if (t->kind == TR_SHM) shm_cleanup(t);
    else fd_cleanup(t);
    if (failed) fail("service failed");
}
