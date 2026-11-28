#ifndef RELAYBENCH_BENCHMARK_H
#define RELAYBENCH_BENCHMARK_H
/* Benchmark configuration, timing and reply verification. */
#include "transport.h"
#include "workload.h"
#include <stddef.h>
#include <stdint.h>

#define RB_DEFAULT_SEED UINT64_C(20261128)
#define RB_MAX_SIZES 4096

typedef struct {
    transport_kind transport;
    workload_kind workload;
    unsigned samples, warmups;
    const char *output;
    size_t slot;                    /* shm only */
    uint32_t sizes[RB_MAX_SIZES];   /* timed message sizes, in order */
    size_t nsizes;
    uint64_t seed;
} bench_config;

/* Runs the correctness pre-flight, then the timed sweep; writes the CSV.
 * Exits the process on any failure. */
void benchmark_run(const bench_config *c);

#endif
