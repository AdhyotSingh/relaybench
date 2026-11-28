#ifndef RELAYBENCH_FAULT_H
#define RELAYBENCH_FAULT_H
/* Test-only fault injection. Compiled in only with -DRELAYBENCH_FAULTS
 * (the `ipcbench-fault` build). In the benchmark build every function below
 * is an empty inline stub, so no hook code or strings exist there.
 *
 * RELAYBENCH_FAULT=SITE:N arms one site for its Nth occurrence. Service
 * sites count data messages received by the service; client sites count
 * data messages sent by the client (both start at 1 with the CRC vector).
 * Sites are listed in src/fault.c. A site that fires first writes a marker
 * line to stderr:
 *     FAULT-INJECTED site=SITE n=N pid=PID t_ns=CLOCK_MONOTONIC
 * so tests can confirm that the fault really happened and measure detection
 * latency.
 *
 * Two test-only switches disable a protection layer so that the layer behind
 * it can be exercised deterministically:
 *   RELAYBENCH_FAULT_WATCHDOG=passive  watchdog records the exit, never aborts
 *   RELAYBENCH_FAULT_PDEATHSIG=off     service does not request PR_SET_PDEATHSIG */
#include <stdint.h>

#ifdef RELAYBENCH_FAULTS
void fault_init(void);
int fault_armed(const char *site, unsigned long n);
void fault_mark(const char *site, unsigned long n);
_Noreturn void fault_kill_self(const char *site, unsigned long n);
void fault_point(const char *site, unsigned long n);  /* armed -> kill self */
void fault_stall(const char *site, unsigned long n);  /* armed -> block forever */
int fault_watchdog_passive(void);
int fault_pdeathsig_off(void);
uint64_t fault_now_ns(void);
#else
static inline void fault_init(void) {}
static inline int fault_armed(const char *site, unsigned long n) {
    (void)site; (void)n; return 0;
}
static inline void fault_mark(const char *site, unsigned long n) { (void)site; (void)n; }
static inline void fault_point(const char *site, unsigned long n) { (void)site; (void)n; }
static inline void fault_stall(const char *site, unsigned long n) { (void)site; (void)n; }
static inline int fault_watchdog_passive(void) { return 0; }
static inline int fault_pdeathsig_off(void) { return 0; }
#endif

#endif
