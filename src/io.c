#include "io.h"
#include "proc.h"
#include <errno.h>
#include <unistd.h>

size_t io_read_some(int fd, void *buf, size_t n, const char *what) {
    for (;;) {
        ssize_t k = read(fd, buf, n);
        if (k > 0) return (size_t)k;
        if (k < 0 && errno == EINTR) continue;
        if (!k) errno = EPIPE;          /* EOF inside a message */
        die(what);
    }
}

void io_read_exact(int fd, void *buf, size_t n, const char *what) {
    unsigned char *p = buf;
    while (n) {
        size_t k = io_read_some(fd, p, n, what);
        p += k;
        n -= k;
    }
}

void io_write_exact(int fd, const void *buf, size_t n, const char *what) {
    const unsigned char *p = buf;
    while (n) {
        ssize_t k = write(fd, p, n);
        if (k < 0 && errno == EINTR) continue;
        if (k <= 0) { if (!k) errno = EPIPE; die(what); }
        p += k;
        n -= (size_t)k;
    }
}

void frame_send_u32(int fd, uint32_t value, const char *what) {
    io_write_exact(fd, &value, sizeof value, what);
}

uint32_t frame_recv_u32(int fd, const char *what) {
    uint32_t value;
    io_read_exact(fd, &value, sizeof value, what);
    return value;
}
