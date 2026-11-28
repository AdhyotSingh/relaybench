CC = cc
CFLAGS = -O2 -std=c11 -Wall -Wextra -Wpedantic
CPPFLAGS = -Iinclude
LDLIBS = -pthread
LIB = src/benchmark.c src/transport.c src/transport_fd.c \
      src/transport_shm.c src/workload.c src/io.c src/proc.c src/fault.c src/crc32.c
SRC = src/main.c $(LIB)
HDR = include/benchmark.h include/transport.h include/workload.h \
      include/io.h include/proc.h include/fault.h include/crc32.h
PYTHON = python3 -B

SAN_CFLAGS = -O1 -g -std=c11 -Wall -Wextra -Wpedantic \
             -fsanitize=address,undefined -fno-sanitize-recover=all \
             -fno-omit-frame-pointer
SAN_ENV = ASAN_OPTIONS=detect_leaks=1:exitcode=99 \
          UBSAN_OPTIONS=print_stacktrace=1:halt_on_error=1:exitcode=99
# Test-only fault hooks (see src/workload.c); never in the benchmark binary.
FAULT_FLAGS = -DRELAYBENCH_FAULTS

all: ipcbench

ipcbench: $(SRC) $(HDR)
	$(CC) $(CPPFLAGS) $(CFLAGS) $(LDFLAGS) -o $@ $(SRC) $(LDLIBS)

# Same flags plus -Werror (benchmark and fault builds), to a separate file
# that is then deleted, so the default build is untouched.
strict: $(SRC) $(HDR)
	$(CC) $(CPPFLAGS) $(CFLAGS) -Werror $(LDFLAGS) -o ipcbench-strict $(SRC) $(LDLIBS)
	$(CC) $(CPPFLAGS) $(FAULT_FLAGS) $(CFLAGS) -Werror $(LDFLAGS) -o ipcbench-strict $(SRC) $(LDLIBS)
	rm -f ipcbench-strict

ipcbench-fault: $(SRC) $(HDR)
	$(CC) $(CPPFLAGS) $(FAULT_FLAGS) $(CFLAGS) $(LDFLAGS) -o $@ $(SRC) $(LDLIBS)

# Protocol-level test of the copy-verification request (links $(LIB) directly).
protocol-test: tests/protocol_test.c $(LIB) $(HDR)
	$(CC) $(CPPFLAGS) $(CFLAGS) $(LDFLAGS) -o $@ tests/protocol_test.c $(LIB) $(LDLIBS)

test: ipcbench ipcbench-fault protocol-test crc-test
	$(PYTHON) tests/test.py
	$(PYTHON) tests/faults.py
	./protocol-test
	$(PYTHON) tests/copy_evidence.py
	$(PYTHON) tests/stale_mutation.py
	$(PYTHON) tests/peer_failure.py
	$(PYTHON) tests/output_test.py
	$(PYTHON) tests/runner_test.py

crc-test:
	$(PYTHON) tests/crc_reference.py

# Negative controls for the bounded test harness itself.
selftest:
	$(PYTHON) tests/selftest.py

# ASan + UBSan: the end-to-end suite and the fault-hook cases. The LD_PRELOAD
# short-I/O shim is deliberately not combined with the sanitizer runtime.
ipcbench-asan: $(SRC) $(HDR)
	$(CC) $(CPPFLAGS) $(SAN_CFLAGS) $(LDFLAGS) -o $@ $(SRC) $(LDLIBS)

ipcbench-fault-asan: $(SRC) $(HDR)
	$(CC) $(CPPFLAGS) $(FAULT_FLAGS) $(SAN_CFLAGS) $(LDFLAGS) -o $@ $(SRC) $(LDLIBS)

protocol-test-asan: tests/protocol_test.c $(LIB) $(HDR)
	$(CC) $(CPPFLAGS) $(SAN_CFLAGS) $(LDFLAGS) -o $@ tests/protocol_test.c $(LIB) $(LDLIBS)

sanitize: ipcbench-asan ipcbench-fault-asan protocol-test-asan
	$(SAN_ENV) ./protocol-test-asan
	$(SAN_ENV) IPCBENCH=./ipcbench-asan $(PYTHON) tests/test.py
	$(SAN_ENV) IPCBENCH=./ipcbench-asan IPCBENCH_FAULT=./ipcbench-fault-asan NO_PRELOAD=1 $(PYTHON) tests/faults.py
	$(SAN_ENV) IPCBENCH_FAULT=./ipcbench-fault-asan $(PYTHON) tests/peer_failure.py
	$(SAN_ENV) IPCBENCH_FAULT=./ipcbench-fault-asan $(PYTHON) tests/output_test.py

check: strict test selftest sanitize

# Recorded by tools/run_benchmarks.py in campaign manifests.
print-build-flags:
	@echo "$(CC) $(CPPFLAGS) $(CFLAGS) $(LDFLAGS) -o ipcbench $(SRC) $(LDLIBS)"

clean:
	rm -f ipcbench ipcbench-asan ipcbench-strict ipcbench-fault ipcbench-fault-asan \
	      protocol-test protocol-test-asan

.PHONY: print-build-flags all strict test crc-test selftest sanitize check clean
