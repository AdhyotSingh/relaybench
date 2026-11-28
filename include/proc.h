#ifndef RELAYBENCH_PROC_H
#define RELAYBENCH_PROC_H
/* Process lifecycle, supervision and fatal-error handling.
 *
 * Fail-stop model: any unrecoverable error or unexpected peer termination
 * ends the benchmark with a diagnostic and a nonzero status. Nothing is
 * recovered or continued.
 *
 * Ownership: after fork() the client starts one supervisor thread. It is the
 * only code that reaps the service. It blocks in waitid() and needs no
 * shared-memory lock or condition variable, so it detects service death even
 * when the client is stuck inside a shared-memory wait. An exit that the
 * client did not announce with proc_expect_exit() aborts the whole client
 * with _exit(EXIT_FAILURE). The service is protected against client death by
 * PR_SET_PDEATHSIG(SIGKILL). */
#include <sys/types.h>
#include <time.h>

_Noreturn void die(const char *what);
_Noreturn void fail(const char *fmt, ...);
void check(int error, const char *what);

/* Once per process, before fork: ignore SIGPIPE (broken stream peers surface
 * as EPIPE) and install the exit hook that kills and reaps the service. */
void proc_init(void);

/* Service, first thing after fork(): request SIGKILL on parent death, then
 * exit if the parent (expected_parent, captured before fork) has already
 * gone, which closes the fork/registration race. */
void proc_protect_service(pid_t expected_parent);

/* Client, right after fork(): start supervising the service. */
void proc_supervise(pid_t child);
/* Client: the service is about to exit normally (call before shutdown). */
void proc_expect_exit(void);
/* Absolute CLOCK_MONOTONIC deadline timeout_ms from now. */
struct timespec proc_deadline(unsigned timeout_ms);
/* Client: wait until `deadline` for the announced exit. Returns 0 if the
 * service exited with status 0. Otherwise prints why, and returns -1 after
 * the service is dead and reaped (it is SIGKILLed at the deadline). */
int proc_wait_exit_until(const struct timespec *deadline);
/* Client: SIGKILL the service if it has not been reaped yet (PID-reuse safe).
 * The exit is not announced, so the supervisor treats it as unexpected; used
 * by fault injection. */
void proc_kill_service(void);

/* Client: a file to unlink if the run fails (the partial output), or NULL.
 * Published under the supervisor mutex, so the supervisor thread and the
 * exit hook always see a complete path; the string is copied. */
void proc_set_discard_path(const char *path);

/* Optional CPU affinity (Linux sched_setaffinity). cpu = -1 means unpinned.
 * proc_affinity_init() records the CPUs this process may use; requested CPUs
 * must be in that set. All calls happen before any timed exchange:
 *   client:  pinned (main thread) before fork(); the supervisor thread is
 *            created after fork() and inherits the client's mask
 *   service: after fork(), pinned to its CPU, or reset to the full allowed
 *            set if only the client was pinned
 * Effective masks are read back and printed to stderr as
 * allowed_cpus=, client_affinity=, supervisor_affinity=, service_affinity=. */
void proc_affinity_init(void);
int proc_cpu_allowed(long cpu);
void proc_set_affinity(int client_cpu, int service_cpu);
void proc_apply_client_affinity(void);
void proc_apply_service_affinity(void);
void proc_report_affinity(const char *who);

#define RB_SHUTDOWN_TIMEOUT_MS 5000u
#define RB_ABORT_TIMEOUT_MS 5000u

#endif
