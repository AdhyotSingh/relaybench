#define _GNU_SOURCE
#include "crc32.h"
#include <errno.h>
#include <fcntl.h>
#include <inttypes.h>
#include <limits.h>
#include <pthread.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#define CAP (256u * 1024u)
#define MAX_MESSAGE (1u << 20)
/* Each request has one header, then one or more buffer handoffs. The parent
 * never overwrites a full slot. The child publishes a reply after the last slot. */
typedef struct {
    pthread_mutex_t mutex;
    pthread_cond_t changed;
    int header, full, replied;
    uint32_t length, used, reply;
    unsigned char data[CAP];
} Shared;
typedef struct {
    int shm, transfer, request, response;
    pid_t child;
    Shared *s;
} Service;

/* On a fatal parent-side error, do not strand a service blocked in IPC.
 * The child inherits zero here; only the parent sets this after fork(). */
static pid_t live_child;
static void abort_child(void) {
    if (live_child > 0) {
        kill(live_child, SIGTERM);
        while (waitpid(live_child, NULL, 0) < 0 && errno == EINTR) {}
    }
}
static void die(const char *what) { perror(what); exit(EXIT_FAILURE); }
static void check(int error) { if (error) { errno = error; die("pthread"); } }
/* A partial integer, EOF, or failed transfer is fatal, never a valid message. */
static void read_all(int fd, void *buf, size_t n) {
    unsigned char *p = buf;
    while (n) {
        ssize_t k = read(fd, p, n);
        if (k < 0 && errno == EINTR) continue;
        if (k <= 0) { if (!k) errno = EPIPE; die("read"); }
        p += k; n -= (size_t)k;
    }
}
static void write_all(int fd, const void *buf, size_t n) {
    const unsigned char *p = buf;
    while (n) {
        ssize_t k = write(fd, p, n);
        if (k < 0 && errno == EINTR) continue;
        if (k <= 0) { if (!k) errno = EPIPE; die("write"); }
        p += k; n -= (size_t)k;
    }
}
static void pipe_server(int input, int output, int transfer) {
    unsigned char buf[CAP];
    for (;;) {
        uint32_t length, crc = 0, received = 0;
        read_all(input, &length, sizeof length);
        if (!length) break;
        while (received < length) {
            size_t n = length - received;
            if (n > sizeof buf) n = sizeof buf;
            /* Process each actual read immediately, even if the pipe is small. */
            ssize_t k = read(input, buf, n);
            if (k < 0 && errno == EINTR) continue;
            if (k <= 0) { if (!k) errno = EPIPE; die("service read"); }
            if (!transfer) crc = crc32_update(crc, buf, (size_t)k);
            received += (uint32_t)k;
        }
        uint32_t reply = transfer ? received : crc;
        write_all(output, &reply, sizeof reply);
    }
    close(input); close(output);
}
static void shm_server(Shared *s, int transfer) {
    check(pthread_mutex_lock(&s->mutex));
    for (;;) {
        while (!s->header) check(pthread_cond_wait(&s->changed, &s->mutex));
        uint32_t length = s->length, received = 0, crc = 0;
        s->header = 0;
        if (!length) break;
        while (received < length) {
            while (!s->full) check(pthread_cond_wait(&s->changed, &s->mutex));
            if (!s->used || s->used > CAP || s->used > length - received) {
                fprintf(stderr, "invalid shared chunk\n"); _exit(1);
            }
            if (!transfer) crc = crc32_update(crc, s->data, s->used);
            received += s->used;
            s->full = 0;
            check(pthread_cond_signal(&s->changed));
        }
        s->reply = transfer ? received : crc;
        s->replied = 1;
        check(pthread_cond_signal(&s->changed));
    }
    check(pthread_mutex_unlock(&s->mutex));
}
static Service start_service(int shm, int transfer) {
    Service v = {.shm = shm, .transfer = transfer, .request = -1, .response = -1};
    int req[2] = {-1,-1}, rep[2] = {-1,-1};
    if (shm) {
        v.s = mmap(NULL, sizeof *v.s, PROT_READ | PROT_WRITE,
                   MAP_SHARED | MAP_ANONYMOUS, -1, 0);
        if (v.s == MAP_FAILED) die("mmap");
        memset(v.s, 0, sizeof *v.s);
        pthread_mutexattr_t ma; pthread_condattr_t ca;
        check(pthread_mutexattr_init(&ma)); check(pthread_condattr_init(&ca));
        check(pthread_mutexattr_setpshared(&ma, PTHREAD_PROCESS_SHARED));
        check(pthread_condattr_setpshared(&ca, PTHREAD_PROCESS_SHARED));
        check(pthread_mutex_init(&v.s->mutex, &ma));
        check(pthread_cond_init(&v.s->changed, &ca));
        check(pthread_mutexattr_destroy(&ma)); check(pthread_condattr_destroy(&ca));
    } else {
        if (pipe(req) < 0) die("request pipe");
        if (pipe(rep) < 0) { close(req[0]); close(req[1]); die("reply pipe"); }
        int capacity = fcntl(req[0], F_GETPIPE_SZ);
        if (capacity < 0) die("F_GETPIPE_SZ");
        fprintf(stderr, "request_pipe_bytes=%d\n", capacity);
    }
    v.child = fork();
    if (v.child < 0) die("fork");
    if (!v.child) {
        if (shm) { shm_server(v.s, transfer); munmap(v.s, sizeof *v.s); }
        else { close(req[1]); close(rep[0]); pipe_server(req[0], rep[1], transfer); }
        _exit(0);
    }
    live_child = v.child;
    if (!shm) {
        close(req[0]); close(rep[1]); v.request = req[1]; v.response = rep[0];
    }
    return v;
}
static uint32_t exchange(Service *v, const unsigned char *data, uint32_t length) {
    uint32_t reply = 0;
    if (!v->shm) {
        write_all(v->request, &length, sizeof length);
        if (length) { write_all(v->request, data, length); read_all(v->response, &reply, sizeof reply); }
        return reply;
    }
    Shared *s = v->s;
    check(pthread_mutex_lock(&s->mutex));
    s->length = length; s->header = 1; s->replied = 0;
    check(pthread_cond_signal(&s->changed));
    for (uint32_t sent = 0; sent < length;) {
        while (s->full) check(pthread_cond_wait(&s->changed, &s->mutex));
        uint32_t n = length - sent;
        if (n > CAP) n = CAP;
        memcpy(s->data, data + sent, n);
        s->used = n; s->full = 1; sent += n;
        check(pthread_cond_signal(&s->changed));
    }
    if (length) {
        while (!s->replied) check(pthread_cond_wait(&s->changed, &s->mutex));
        reply = s->reply;
    }
    check(pthread_mutex_unlock(&s->mutex));
    return reply;
}
static void stop_service(Service *v) {
    exchange(v, NULL, 0);
    if (!v->shm) { close(v->request); close(v->response); }
    int status; pid_t p;
    do { p = waitpid(v->child, &status, 0); } while (p < 0 && errno == EINTR);
    if (p < 0) die("waitpid");
    live_child = 0;
    if (!WIFEXITED(status) || WEXITSTATUS(status)) {
        fprintf(stderr, "child failed\n"); exit(1);
    }
    if (v->shm) {
        check(pthread_cond_destroy(&v->s->changed));
        check(pthread_mutex_destroy(&v->s->mutex));
        if (munmap(v->s, sizeof *v->s)) die("munmap");
    }
}
static uint64_t now(void) {
    struct timespec t;
    if (clock_gettime(CLOCK_MONOTONIC, &t)) die("clock_gettime");
    return (uint64_t)t.tv_sec * 1000000000u + (uint64_t)t.tv_nsec;
}
static unsigned number(const char *s, unsigned min, unsigned max) {
    char *end; errno = 0;
    unsigned long n = strtoul(s, &end, 10);
    if (errno || !*s || *end || *s == '-' || n < min || n > max) {
        fprintf(stderr, "invalid numeric argument: %s\n", s); exit(2);
    }
    return (unsigned)n;
}
static void verify(uint32_t got, uint32_t expected, uint32_t length) {
    if (got != expected) {
        fprintf(stderr, "mismatch length=%" PRIu32 " got=%08" PRIx32 " expected=%08" PRIx32 "\n", length, got, expected);
        exit(1);
    }
}
int main(int argc, char **argv) {
    if (argc != 6 || (strcmp(argv[1], "pipe") && strcmp(argv[1], "shm")) ||
        (strcmp(argv[2], "crc") && strcmp(argv[2], "transfer"))) {
        fprintf(stderr, "usage: %s pipe|shm crc|transfer SAMPLES WARMUPS OUTPUT.csv\n", argv[0]); return 2;
    }
    unsigned samples = number(argv[3], 1, 1000000), warm = number(argv[4], 0, 1000000);
    if (atexit(abort_child)) { fprintf(stderr, "atexit failed\n"); return 1; }
    if (signal(SIGPIPE, SIG_IGN) == SIG_ERR) die("signal");
    if (crc32_selftest()) { fprintf(stderr, "CRC selftest failed\n"); return 1; }
    /* Allocate client-only resources after fork so the service inherits neither
     * the message/sample buffers nor the CSV stream and its descriptor. */
    Service v = start_service(!strcmp(argv[1], "shm"), !strcmp(argv[2], "transfer"));
    unsigned char *data = malloc(MAX_MESSAGE);
    uint64_t *times = malloc((size_t)samples * sizeof *times);
    if (!data || !times) die("malloc");
    int random = open("/dev/urandom", O_RDONLY);
    if (random < 0) die("urandom");
    read_all(random, data, MAX_MESSAGE); close(random);
    FILE *csv = fopen(argv[5], "w"); if (!csv) die("CSV open");
    /* Exercise the canonical vector and non-power-of-two chunk boundaries too. */
    const unsigned char vector[] = "123456789";
    verify(exchange(&v, vector, 9), v.transfer ? 9 : 0xCBF43926u, 9);
    const uint32_t edges[] = {CAP-1, CAP, CAP+1, 2*CAP-1, 2*CAP+1, MAX_MESSAGE-1};
    for (size_t i = 0; i < sizeof edges / sizeof edges[0]; i++) {
        uint32_t n = edges[i], expected = v.transfer ? n : crc32_update(0, data, n);
        verify(exchange(&v, data, n), expected, n);
    }
    if (fprintf(csv, "service,mode,bytes,sample,latency_ns\n") < 0) die("CSV header");
    for (uint32_t n = 1; n <= MAX_MESSAGE; n *= 2) {
        uint32_t expected = v.transfer ? n : crc32_update(0, data, n);
        for (unsigned i = 0; i < warm; i++) verify(exchange(&v, data, n), expected, n);
        for (unsigned i = 0; i < samples; i++) {
            uint64_t begin = now();
            uint32_t got = exchange(&v, data, n);
            times[i] = now() - begin;
            verify(got, expected, n);
        }
        for (unsigned i = 0; i < samples; i++)
            if (fprintf(csv, "%s,%s,%" PRIu32 ",%u,%" PRIu64 "\n", argv[1], argv[2], n, i, times[i]) < 0) die("CSV write");
    }
    stop_service(&v);
    if (fclose(csv)) die("CSV close");
    free(times); free(data);
    fprintf(stderr, "%s/%s: verified 21 sizes, %u samples + %u warmups each, 7 boundary/vector checks; child exited cleanly\n", argv[1], argv[2], samples, warm);
    return 0;
}
