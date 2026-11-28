#ifndef RELAYBENCH_IO_H
#define RELAYBENCH_IO_H
/* Exact-length descriptor I/O and the stream framing shared by the pipe and
 * Unix-socket transports.
 *
 * Wire format (host byte order; both ends are the same process image):
 *   request  = u32 length, then `length` payload bytes
 *   reply    = u32 value
 *   length 0              -> shutdown, no reply
 *   length RB_VERIFY_COPY -> control request, no payload, one reply
 *
 * Every function retries EINTR and short transfers. EOF or an error in the
 * middle of a value is fatal: it is never accepted as a valid message. */
#include <stddef.h>
#include <stdint.h>

#define RB_VERIFY_COPY UINT32_C(0xFFFFFFFF)
/* Verification reply: 0 = identical, 1 + offset = first mismatch,
 * RB_VERIFY_REJECTED = request not valid in the current state. */
#define RB_VERIFY_REJECTED UINT32_C(0xFFFFFFFF)

void io_read_exact(int fd, void *buf, size_t n, const char *what);
void io_write_exact(int fd, const void *buf, size_t n, const char *what);
/* Read at least 1 and at most n bytes (n > 0); returns the count. */
size_t io_read_some(int fd, void *buf, size_t n, const char *what);

void frame_send_u32(int fd, uint32_t value, const char *what);
uint32_t frame_recv_u32(int fd, const char *what);

#endif
