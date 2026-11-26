/* Linux LD_PRELOAD shim: force fragmented integers/payloads and EINTR.
 * Used only in tests, never in performance measurements. */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <stddef.h>
#include <unistd.h>

ssize_t read(int fd, void *buf, size_t n) {
    static ssize_t (*real_read)(int, void *, size_t);
    static unsigned calls;
    if (!real_read) *(void **)(&real_read) = dlsym(RTLD_NEXT, "read");
    if (++calls % 17 == 0) { errno = EINTR; return -1; }
    if (n > 4 && n > 4093) n = 4093;
    else if (n > 1 && n <= 4) n = 1;
    return real_read(fd, buf, n);
}
ssize_t write(int fd, const void *buf, size_t n) {
    static ssize_t (*real_write)(int, const void *, size_t);
    static unsigned calls;
    if (!real_write) *(void **)(&real_write) = dlsym(RTLD_NEXT, "write");
    if (++calls % 17 == 0) { errno = EINTR; return -1; }
    if (n > 4093) n = 4093;
    else if (n > 1 && n <= 4) n = 1;
    return real_write(fd, buf, n);
}
