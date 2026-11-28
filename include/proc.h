#ifndef RELAYBENCH_PROC_H
#define RELAYBENCH_PROC_H
/* Process lifecycle and fatal-error handling. */
#include <sys/types.h>

/* Print what plus strerror(errno) and exit(EXIT_FAILURE). */
_Noreturn void die(const char *what);
/* Print a message without errno and exit(EXIT_FAILURE). */
_Noreturn void fail(const char *fmt, ...);
/* For pthread-style return codes: die if error is nonzero. */
void check(int error, const char *what);

/* Once per process, before any fork: ignore SIGPIPE (broken peers surface as
 * EPIPE) and install the exit hook that terminates a registered service. */
void proc_init(void);
/* Parent only: the service to SIGTERM and reap if the client exits early. */
void proc_register_child(pid_t child);
/* Parent only: reap the registered service. Returns 0 if it exited with 0. */
int proc_wait_child(void);

#endif
