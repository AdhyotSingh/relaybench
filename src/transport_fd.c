#define _GNU_SOURCE
/* Stream transports that share framing and exact-length I/O:
 *   pipe    two anonymous pipes (request, reply) created before fork()
 *   socket  one socketpair(AF_UNIX, SOCK_STREAM), full duplex */
#include "fault.h"
#include "io.h"
#include "proc.h"
#include "transport.h"
#include <fcntl.h>
#include <stdio.h>
#include <sys/socket.h>
#include <unistd.h>

static void close_fd(int *fd) {
    if (*fd >= 0) { close(*fd); *fd = -1; }
}

static void report_socket_buffers(int fd, const char *side) {
    int snd, rcv;
    socklen_t len = sizeof snd;
    if (getsockopt(fd, SOL_SOCKET, SO_SNDBUF, &snd, &len)) die("SO_SNDBUF");
    len = sizeof rcv;
    if (getsockopt(fd, SOL_SOCKET, SO_RCVBUF, &rcv, &len)) die("SO_RCVBUF");
    /* Kernel accounting values, including bookkeeping overhead; they are not
     * the amount of payload a write can buffer. */
    fprintf(stderr, "socket_%s_so_sndbuf=%d socket_%s_so_rcvbuf=%d\n",
            side, snd, side, rcv);
}

void fd_init(transport *t) {
    if (t->kind == TR_PIPE) {
        int req[2], rep[2];
        if (pipe(req) < 0) die("request pipe");
        if (pipe(rep) < 0) die("reply pipe");
        int capacity = fcntl(req[0], F_GETPIPE_SZ);
        if (capacity < 0) die("F_GETPIPE_SZ");
        fprintf(stderr, "request_pipe_bytes=%d\n", capacity);
        t->service_in = req[0];
        t->request_fd = req[1];
        t->reply_fd = rep[0];
        t->service_out = rep[1];
    } else {
        int sv[2];
        if (socketpair(AF_UNIX, SOCK_STREAM, 0, sv) < 0) die("socketpair");
        report_socket_buffers(sv[0], "client");
        report_socket_buffers(sv[1], "service");
        t->request_fd = t->reply_fd = sv[0];
        t->service_in = t->service_out = sv[1];
    }
}

/* Each process keeps only its own ends, so a peer's exit is seen as EOF or
 * EPIPE instead of being masked by a duplicate descriptor. */
void fd_after_fork(transport *t, int is_child) {
    if (is_child) {
        close_fd(&t->request_fd);
        if (t->kind == TR_PIPE) close_fd(&t->reply_fd);
        else t->reply_fd = -1;
    } else {
        close_fd(&t->service_in);
        if (t->kind == TR_PIPE) close_fd(&t->service_out);
        else t->service_out = -1;
    }
}

void fd_serve(transport *t, workload *w) {
    for (;;) {
#ifdef RELAYBENCH_FAULTS
        if (fault_armed("svc-header", w->messages + 1)) {
            unsigned char first;    /* die with 1 of the 4 header bytes read */
            io_read_exact(t->service_in, &first, 1, "service read header");
            fault_kill_self("svc-header", w->messages + 1);
        }
#endif
        uint32_t length = frame_recv_u32(t->service_in, "service read header");
        if (!length) { fault_stall("svc-stall-shutdown", 1); break; }
        if (length == RB_VERIFY_COPY) {
            frame_send_u32(t->service_out, workload_verify_copy(w), "service write reply");
            continue;
        }
        workload_begin(w, length);
        while (w->received < length) {
            size_t max;
            unsigned char *p = workload_stream_target(w, &max);
            /* Consume each read as it arrives, even when the kernel buffer
             * is smaller than the message. */
            size_t k = io_read_some(t->service_in, p, max, "service read");
            workload_stream_commit(w, p, k);
        }
        frame_send_u32(t->service_out, workload_reply(w), "service write reply");
    }
}

uint32_t fd_exchange(transport *t, const unsigned char *data, uint32_t length) {
    frame_send_u32(t->request_fd, length, "write header");
    if (!length) return 0;
#ifdef RELAYBENCH_FAULTS
    if (length > 1 && length != RB_VERIFY_COPY && fault_armed("cli-chunk", t->sent)) {
        io_write_exact(t->request_fd, data, length / 2, "write");
        fault_kill_self("cli-chunk", t->sent);
    }
#endif
    if (length != RB_VERIFY_COPY) io_write_exact(t->request_fd, data, length, "write");
    return frame_recv_u32(t->reply_fd, "read reply");
}

void fd_cleanup(transport *t) {
    if (t->kind == TR_SOCKET) {
        /* One full-duplex descriptor per side; close it once. */
        t->reply_fd = t->service_out = -1;
    }
    close_fd(&t->request_fd);
    close_fd(&t->reply_fd);
    close_fd(&t->service_in);
    close_fd(&t->service_out);
}
