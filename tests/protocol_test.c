/* Protocol-level regression test for the copy-verification control request
 * (RB_VERIFY_COPY). Links the transport and workload modules directly (no
 * CLI) so it can send requests that ipcbench itself never sends:
 *   - verification before any message, repeated, or in a non-copy workload
 *     must be rejected, not reported as success
 *   - verification covers exactly the last completed message
 *   - mismatches report the first bad offset
 *   - the service keeps working after a rejected request
 * Every check runs on all three transports; shm uses a 64-byte slot so the
 * messages are multi-chunk. */
#include "crc32.h"
#include "io.h"
#include "proc.h"
#include "transport.h"
#include "workload.h"
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define SEED UINT64_C(42)
#define MAX 4096
static unsigned checks;

static void expect(uint32_t got, uint32_t want, const char *tr, const char *what) {
    if (got != want)
        fail("FAIL %s: %s: got %" PRIu32 " expected %" PRIu32, tr, what, got, want);
    checks++;
}

int main(void) {
    proc_init();
    unsigned char *good = malloc(MAX), *bad = malloc(MAX);
    if (!good || !bad) die("malloc");
    payload_fill(good, MAX, SEED);
    const transport_kind kinds[] = {TR_PIPE, TR_SHM, TR_SOCKET};
    for (size_t k = 0; k < 3; k++) {
        const char *tr = transport_name(kinds[k]);
        transport t;
        transport_start(&t, kinds[k], 64, MAX, WL_COPY, SEED);
        expect(transport_exchange(&t, NULL, RB_VERIFY_COPY), RB_VERIFY_REJECTED, tr,
               "verify before any message");
        expect(transport_exchange(&t, good, 1000), 1000, tr, "message 1000");
        expect(transport_exchange(&t, NULL, RB_VERIFY_COPY), 0, tr, "verify 1000");
        expect(transport_exchange(&t, NULL, RB_VERIFY_COPY), RB_VERIFY_REJECTED, tr,
               "repeated verify");
        /* Corrupt byte 700 of a 1000-byte message: first bad offset 700. */
        memcpy(bad, good, MAX);
        bad[700] ^= 0x5A;
        expect(transport_exchange(&t, bad, 1000), 1000, tr, "corrupt message");
        expect(transport_exchange(&t, NULL, RB_VERIFY_COPY), 701, tr, "mismatch offset");
        /* A correct 600-byte message verifies 0: only the last message's
         * length is checked (byte 700 is outside it). */
        expect(transport_exchange(&t, good, 600), 600, tr, "message 600");
        expect(transport_exchange(&t, NULL, RB_VERIFY_COPY), 0, tr, "verify last length");
        bad[0] ^= 0x01;
        expect(transport_exchange(&t, bad, 1), 1, tr, "corrupt byte 0");
        expect(transport_exchange(&t, NULL, RB_VERIFY_COPY), 1, tr, "mismatch offset 0");
        /* Two messages, then one verify: covers the second (3000 bytes). */
        expect(transport_exchange(&t, bad, 10), 10, tr, "unverified message");
        expect(transport_exchange(&t, good, 3000), 3000, tr, "message 3000");
        expect(transport_exchange(&t, NULL, RB_VERIFY_COPY), 0, tr, "verify second of two");
        transport_stop(&t);
        checks++;

        /* Non-copy workloads reject verification and keep serving. */
        const workload_kind others[] = {WL_HANDOFF, WL_CRC};
        for (size_t w = 0; w < 2; w++) {
            transport_start(&t, kinds[k], 64, MAX, others[w], SEED);
            int crc = others[w] == WL_CRC;
            expect(transport_exchange(&t, good, 100), crc ? crc32_update(0, good, 100) : 100,
                   tr, "message");
            expect(transport_exchange(&t, NULL, RB_VERIFY_COPY), RB_VERIFY_REJECTED, tr,
                   "verify in non-copy workload");
            expect(transport_exchange(&t, good, 9), crc ? crc32_update(0, good, 9) : 9,
                   tr, "message after rejected verify");
            transport_stop(&t);
            checks++;
        }
    }
    free(good);
    free(bad);
    printf("PASS copy-verification protocol: %u checks (pipe, shm, socket)\n", checks);
    return 0;
}
