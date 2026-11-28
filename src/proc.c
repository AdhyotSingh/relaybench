#define _GNU_SOURCE
#include "proc.h"
#include "fault.h"
#include <errno.h>
#include <inttypes.h>
#include <pthread.h>
#include <sched.h>
#include <signal.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/prctl.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

_Noreturn void die(const char *what) { perror(what); exit(EXIT_FAILURE); }

_Noreturn void fail(const char *fmt, ...) {
    va_list ap;
    va_start(ap, fmt);
    vfprintf(stderr, fmt, ap);
    va_end(ap);
    fputc('\n', stderr);
    exit(EXIT_FAILURE);
}

void check(int error, const char *what) {
    if (error) { errno = error; die(what); }
}

/* Supervisor state. Only the client process ever sets `child`; a service
 * inherits zero from before fork(), so its exit hook does nothing.
 *
 * Invariants (all fields under `mu`):
 *  - Only the supervisor thread reaps, and only while holding `mu`, after
 *    waitid(WNOWAIT) has seen the exit. So whenever `!exited` holds under
 *    `mu`, the PID still names our (possibly zombie) child and cannot have
 *    been reused: kill() under `mu` is safe.
 *  - `expected` is set before the client sends shutdown or kills the
 *    service itself; an exit seen while it is clear is a peer failure. */
static struct {
    pthread_mutex_t mu;
    pthread_cond_t cv;
    pid_t child;
    int started, exited, expected, joined;
    siginfo_t info;
    pthread_t thread;
    char discard[4096];         /* partial output to unlink on failure */
} sv = {.mu = PTHREAD_MUTEX_INITIALIZER};

static void describe(const siginfo_t *info, char *buf, size_t n) {
    if (info->si_code == CLD_EXITED)
        snprintf(buf, n, "exited with status %d", info->si_status);
    else
        snprintf(buf, n, "was killed by signal %d (%s)", info->si_status,
                 strsignal(info->si_status));
}

static void *supervisor(void *arg) {
    (void)arg;
    siginfo_t info;
    for (;;) {
        memset(&info, 0, sizeof info);
        if (!waitid(P_PID, (id_t)sv.child, &info, WEXITED | WNOWAIT)) break;
        if (errno == EINTR) continue;
        perror("ipcbench: supervisor waitid");
        _exit(EXIT_FAILURE);
    }
    check(pthread_mutex_lock(&sv.mu), "supervisor lock");
    siginfo_t reaped;
    while (waitid(P_PID, (id_t)sv.child, &reaped, WEXITED) < 0 && errno == EINTR) {}
    sv.info = info;
    sv.exited = 1;
    int expected = sv.expected;
    char discard[sizeof sv.discard];
    memcpy(discard, sv.discard, sizeof discard);
    check(pthread_cond_broadcast(&sv.cv), "supervisor broadcast");
    check(pthread_mutex_unlock(&sv.mu), "supervisor unlock");
    if (!expected && !fault_watchdog_passive()) {
        /* Peer failure. The client may be blocked in a shared-memory wait
         * that will never complete, so end the process from here. This is a
         * thread, not a signal handler, but it still avoids stdio locks and
         * exit handlers that the stuck main thread might hold or race with:
         * discard the output first (so output integrity never depends on
         * stderr), then format into a buffer, one write(2), _exit. If stderr
         * is a pipe that nobody drains, that write can block; the runner and
         * the tests send stderr to regular files. */
        if (discard[0]) unlink(discard);
        char why[96], msg[256];
        describe(&info, why, sizeof why);
        int len = snprintf(msg, sizeof msg,
                           "ipcbench: service (pid %d) %s unexpectedly; benchmark aborted "
                           "(fail-stop), results discarded\n", (int)sv.child, why);
#ifdef RELAYBENCH_FAULTS
        dprintf(2, "WATCHDOG-DETECTED t_ns=%" PRIu64 "\n", fault_now_ns());
#endif
        if (len > 0) { ssize_t w = write(2, msg, (size_t)len); (void)w; }
        _exit(EXIT_FAILURE);
    }
    return NULL;
}

/* Absolute CLOCK_MONOTONIC deadline timeout_ms from now (no overflow: the
 * millisecond part is normalized below one second). */
struct timespec proc_deadline(unsigned timeout_ms) {
    struct timespec t;
    if (clock_gettime(CLOCK_MONOTONIC, &t)) die("clock_gettime");
    t.tv_sec += (time_t)(timeout_ms / 1000u);
    t.tv_nsec += (long)(timeout_ms % 1000u) * 1000000L;
    if (t.tv_nsec >= 1000000000L) { t.tv_sec++; t.tv_nsec -= 1000000000L; }
    return t;
}

/* With sv.mu held: wait until the service has been reaped or the deadline
 * passes. Spurious wakeups re-check the predicate. Returns 0 if reaped. */
static int wait_reaped(const struct timespec *deadline) {
    while (!sv.exited) {
        int rc = pthread_cond_timedwait(&sv.cv, &sv.mu, deadline);
        if (rc == ETIMEDOUT) return sv.exited ? 0 : -1;
        check(rc, "supervisor timedwait");
    }
    return 0;
}

static void join_supervisor(void) {
    if (sv.started && !sv.joined) {
        check(pthread_join(sv.thread, NULL), "pthread_join");
        sv.joined = 1;
    }
}

static void discard_output(void) {
    if (pthread_mutex_lock(&sv.mu)) return;
    if (sv.discard[0]) { unlink(sv.discard); sv.discard[0] = '\0'; }
    pthread_mutex_unlock(&sv.mu);
}

/* Exit hook (client only): never leave a live service or a partial output
 * file behind. */
static void abort_service(void) {
    discard_output();
    if (sv.child <= 0 || !sv.started) return;
    if (pthread_mutex_lock(&sv.mu)) return;
    if (!sv.exited) {
        sv.expected = 1;
        kill(sv.child, SIGKILL);
        struct timespec d = proc_deadline(RB_ABORT_TIMEOUT_MS);
        if (wait_reaped(&d)) {
            /* The kernel did not report the exit in time. Give up waiting;
             * the service is SIGKILLed and cannot outlive us for long. */
            pthread_mutex_unlock(&sv.mu);
            return;
        }
    }
    pthread_mutex_unlock(&sv.mu);
    join_supervisor();
}

void proc_init(void) {
    if (signal(SIGPIPE, SIG_IGN) == SIG_ERR) die("signal");
    pthread_condattr_t ca;
    check(pthread_condattr_init(&ca), "pthread_condattr_init");
    check(pthread_condattr_setclock(&ca, CLOCK_MONOTONIC), "pthread_condattr_setclock");
    check(pthread_cond_init(&sv.cv, &ca), "pthread_cond_init");
    check(pthread_condattr_destroy(&ca), "pthread_condattr_destroy");
    if (atexit(abort_service)) fail("atexit failed");
}

void proc_protect_service(pid_t expected_parent) {
    if (!fault_pdeathsig_off() && prctl(PR_SET_PDEATHSIG, SIGKILL) < 0) {
        perror("service: PR_SET_PDEATHSIG");
        _exit(EXIT_FAILURE);
    }
    /* If the parent died before prctl(), no signal will ever come; we were
     * reparented, so getppid() no longer matches. */
    if (getppid() != expected_parent) {
        dprintf(2, "service: client exited before supervision began; exiting\n");
        _exit(EXIT_FAILURE);
    }
}

static cpu_set_t aff_allowed;
static int aff_ready, aff_client = -1, aff_service = -1;

void proc_affinity_init(void) {
    CPU_ZERO(&aff_allowed);
    if (sched_getaffinity(0, sizeof aff_allowed, &aff_allowed)) die("sched_getaffinity");
    aff_ready = 1;
}

int proc_cpu_allowed(long cpu) {
    return aff_ready && cpu >= 0 && cpu < CPU_SETSIZE && CPU_ISSET((int)cpu, &aff_allowed);
}

void proc_set_affinity(int client_cpu, int service_cpu) {
    aff_client = client_cpu;
    aff_service = service_cpu;
}

static void pin(int cpu, const char *who) {
    cpu_set_t set;
    CPU_ZERO(&set);
    CPU_SET(cpu, &set);
    if (sched_setaffinity(0, sizeof set, &set)) {
        perror(who);
        _exit(EXIT_FAILURE);
    }
}

void proc_apply_client_affinity(void) {
    if (aff_client >= 0) pin(aff_client, "client sched_setaffinity");
}

void proc_apply_service_affinity(void) {
    if (aff_service >= 0) pin(aff_service, "service sched_setaffinity");
    else if (aff_client >= 0 && sched_setaffinity(0, sizeof aff_allowed, &aff_allowed)) {
        perror("service sched_setaffinity");
        _exit(EXIT_FAILURE);
    }
}

/* "0-3,6" style list. */
static void format_set(const cpu_set_t *set, char *buf, size_t n) {
    size_t used = 0;
    buf[0] = '\0';
    for (int c = 0; c < CPU_SETSIZE; c++) {
        if (!CPU_ISSET(c, set)) continue;
        int e = c;
        while (e + 1 < CPU_SETSIZE && CPU_ISSET(e + 1, set)) e++;
        int k = e > c ? snprintf(buf + used, n - used, "%s%d-%d", used ? "," : "", c, e)
                      : snprintf(buf + used, n - used, "%s%d", used ? "," : "", c);
        if (k < 0 || (size_t)k >= n - used) break;
        used += (size_t)k;
        c = e;
    }
}

static void report_set(const char *key, const cpu_set_t *set) {
    char list[1024];
    format_set(set, list, sizeof list);
    dprintf(2, "%s=%s\n", key, list);
}

void proc_report_affinity(const char *who) {
    cpu_set_t set;
    CPU_ZERO(&set);
    if (sched_getaffinity(0, sizeof set, &set)) die("sched_getaffinity");
    char key[64];
    snprintf(key, sizeof key, "%s_affinity", who);
    report_set(key, &set);
    if (!strcmp(who, "client") && aff_ready) report_set("allowed_cpus", &aff_allowed);
}

void proc_supervise(pid_t child) {
    /* One service at a time; the previous one (if any) is reaped and its
     * supervisor joined. */
    sv.child = child;
    sv.started = sv.exited = sv.expected = sv.joined = 0;
    int rc = pthread_create(&sv.thread, NULL, supervisor, NULL);
    if (rc) {
        /* No supervisor and nobody has reaped the child: kill and reap it
         * directly, then fail. */
        kill(child, SIGKILL);
        while (waitpid(child, NULL, 0) < 0 && errno == EINTR) {}
        sv.child = 0;
        errno = rc;
        die("pthread_create supervisor");
    }
    sv.started = 1;
    cpu_set_t set;
    CPU_ZERO(&set);
    if (!pthread_getaffinity_np(sv.thread, sizeof set, &set))
        report_set("supervisor_affinity", &set);
}

void proc_expect_exit(void) {
    check(pthread_mutex_lock(&sv.mu), "supervisor lock");
    sv.expected = 1;
    check(pthread_mutex_unlock(&sv.mu), "supervisor unlock");
}

int proc_wait_exit_until(const struct timespec *deadline) {
    check(pthread_mutex_lock(&sv.mu), "supervisor lock");
    int timed_out = wait_reaped(deadline) != 0;
    if (timed_out) {
        kill(sv.child, SIGKILL);            /* safe: not reaped (under mu) */
        struct timespec d2 = proc_deadline(RB_ABORT_TIMEOUT_MS);
        if (wait_reaped(&d2)) {
            check(pthread_mutex_unlock(&sv.mu), "supervisor unlock");
            fail("service did not exit after shutdown or SIGKILL");
        }
    }
    siginfo_t info = sv.info;
    check(pthread_mutex_unlock(&sv.mu), "supervisor unlock");
    join_supervisor();
    sv.child = 0;
    if (timed_out) {
        fprintf(stderr, "service did not exit by the shutdown deadline; killed\n");
        return -1;
    }
    if (info.si_code == CLD_EXITED && info.si_status == 0) return 0;
    char why[96];
    describe(&info, why, sizeof why);
    fprintf(stderr, "service %s\n", why);
    return -1;
}

void proc_kill_service(void) {
    check(pthread_mutex_lock(&sv.mu), "supervisor lock");
    if (!sv.exited) kill(sv.child, SIGKILL);
    check(pthread_mutex_unlock(&sv.mu), "supervisor unlock");
}

void proc_set_discard_path(const char *path) {
    check(pthread_mutex_lock(&sv.mu), "supervisor lock");
    if (!path) sv.discard[0] = '\0';
    else if (snprintf(sv.discard, sizeof sv.discard, "%s", path) >= (int)sizeof sv.discard)
        fail("output path too long");
    check(pthread_mutex_unlock(&sv.mu), "supervisor unlock");
}
