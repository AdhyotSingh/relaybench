#ifndef RELAYBENCH_WORKLOAD_H
#define RELAYBENCH_WORKLOAD_H
/* Receiver workloads: what the service does with each message.
 *
 *   handoff  Acknowledge receipt through the transport's natural receive
 *            path; reply = bytes received. Stream transports drain every byte
 *            into a reusable scratch buffer; shared memory only consumes chunk
 *            metadata and never touches payload bytes.
 *   copy     Materialize the whole message in receiver-owned private memory;
 *            reply = bytes received. Streams read() straight into the right
 *            offset of the private buffer; shared memory memcpy()s each chunk.
 *   crc      Incremental IEEE CRC-32 over every byte; reply = the CRC.
 *
 * The service owns one `workload` for its lifetime. All buffers are allocated
 * by workload_init(), before the first message, never inside an exchange. */
#include <stddef.h>
#include <stdint.h>

typedef enum { WL_HANDOFF, WL_COPY, WL_CRC } workload_kind;

/* Stream transports read handoff/crc payloads through this many bytes at most
 * per read() call (the pre-refactor pipe service used the same 256 KiB). */
#define RB_SCRATCH_BYTES (256u * 1024u)

typedef struct {
    workload_kind kind;
    uint64_t seed;          /* payload seed, for copy verification */
    size_t max_message;
    unsigned char *scratch; /* handoff/crc on stream transports */
    unsigned char *dest;    /* copy: private destination, max_message bytes */
    uint32_t length, received, crc, last_length;
    unsigned long messages; /* data messages started, for fault hooks */
} workload;

/* Parse "handoff", "copy", "crc" or the legacy alias "transfer". */
int workload_parse(const char *name, workload_kind *out);
const char *workload_name(workload_kind kind);

void workload_init(workload *w, workload_kind kind, size_t max_message, uint64_t seed);
void workload_destroy(workload *w);

/* Start a data message of 1..max_message bytes (validated). */
void workload_begin(workload *w, uint32_t length);
/* Stream transports: where the next read() may store up to *max bytes. */
unsigned char *workload_stream_target(workload *w, size_t *max);
/* Stream transports: k bytes were stored at the address returned above. */
void workload_stream_commit(workload *w, const unsigned char *p, size_t k);
/* Shared memory: consume one chunk that lives in the shared slot. */
void workload_chunk(workload *w, const unsigned char *chunk, size_t n);
/* After the whole message: the reply value. */
uint32_t workload_reply(workload *w);
/* Correctness path (never inside a timed exchange): compare the private copy
 * of the last message with independently regenerated payload bytes, then
 * poison the buffer. Returns 0 if identical, 1 + first mismatching offset
 * otherwise, or RB_VERIFY_REJECTED if the workload is not `copy` or there is
 * no completed message that has not already been verified. */
uint32_t workload_verify_copy(workload *w);

/* Deterministic, position-addressable payload: byte i depends only on
 * (seed, i). Used by the client to fill messages and by the service to
 * regenerate expected content without seeing the client's buffer. */
void payload_fill(unsigned char *buf, size_t n, uint64_t seed);
unsigned char payload_byte(uint64_t seed, size_t index);

#endif
