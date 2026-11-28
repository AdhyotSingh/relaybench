#define _GNU_SOURCE
#include "proc.h"
#include <errno.h>
#include <signal.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/wait.h>

/* Only the parent sets this after fork(); a forked service inherits zero, so
 * a failing service never signals anything. */
static pid_t live_child;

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

/* On a fatal client-side error, do not strand a service blocked in IPC. */
static void abort_child(void) {
    if (live_child > 0) {
        kill(live_child, SIGTERM);
        while (waitpid(live_child, NULL, 0) < 0 && errno == EINTR) {}
        live_child = 0;
    }
}

void proc_init(void) {
    if (signal(SIGPIPE, SIG_IGN) == SIG_ERR) die("signal");
    if (atexit(abort_child)) fail("atexit failed");
}

void proc_register_child(pid_t child) { live_child = child; }

int proc_wait_child(void) {
    int status;
    pid_t p;
    do { p = waitpid(live_child, &status, 0); } while (p < 0 && errno == EINTR);
    if (p < 0) die("waitpid");
    live_child = 0;
    return WIFEXITED(status) && WEXITSTATUS(status) == 0 ? 0 : -1;
}
