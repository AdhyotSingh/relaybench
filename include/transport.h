#ifndef RELAYBENCH_TRANSPORT_H
#define RELAYBENCH_TRANSPORT_H
/* Common transport lifecycle:
 *
 *   transport_start()     init resources, fork the service, close the other
 *                         side's descriptors in each process
 *   transport_exchange()  one synchronous request/response (client side)
 *   transport_stop()      zero-length shutdown, reap the service, clean up
 *
 * The service process runs the transport's serve loop with a workload and
 * then _exit()s; it never returns into the client's code. */
#include "workload.h"
#include <stddef.h>
#include <stdint.h>
#include <sys/types.h>

typedef enum { TR_PIPE, TR_SHM, TR_SOCKET } transport_kind;

#define RB_DEFAULT_SLOT (256u * 1024u)
#define RB_MAX_SLOT (16u * 1024u * 1024u)
#define RB_MAX_MESSAGE (16u * 1024u * 1024u)

struct shm_region;

typedef struct {
    transport_kind kind;
    size_t max_message;         /* largest data message; immutable */
    size_t slot;                /* shm slot capacity; immutable after init */
    pid_t child;
    unsigned long sent;         /* client: data messages sent (fault sites) */
    /* Stream transports, client side (the same descriptor for a socket). */
    int request_fd, reply_fd;
    /* Stream transports, service side. */
    int service_in, service_out;
    /* Shared memory. */
    struct shm_region *region;
    size_t region_bytes;
} transport;

int transport_parse(const char *name, transport_kind *out);
const char *transport_name(transport_kind kind);

/* `slot` is used only by shm. Prints transport facts to stderr. */
void transport_start(transport *t, transport_kind kind, size_t slot,
                     size_t max_message, workload_kind wl, uint64_t seed);
/* length 1..max_message sends data; RB_VERIFY_COPY sends the control request.
 * Returns the service's reply. */
uint32_t transport_exchange(transport *t, const unsigned char *data, uint32_t length);
void transport_stop(transport *t);

/* Back ends (transport_fd.c, transport_shm.c). */
void fd_init(transport *t);
void fd_after_fork(transport *t, int is_child);
void fd_serve(transport *t, workload *w);
uint32_t fd_exchange(transport *t, const unsigned char *data, uint32_t length);
void fd_cleanup(transport *t);

void shm_init(transport *t);
void shm_serve(transport *t, workload *w);
uint32_t shm_exchange(transport *t, const unsigned char *data, uint32_t length);
/* Deliver the shutdown request, taking the mutex with an absolute
 * CLOCK_MONOTONIC deadline. Returns 0 if delivered, -1 on timeout. */
struct timespec;
int shm_request_shutdown(transport *t, const struct timespec *deadline);
/* peer_ok: the peer exited normally, so the mutex and condition variable
 * can be destroyed; otherwise they are only unmapped. */
void shm_cleanup(transport *t, int peer_ok);

#endif
