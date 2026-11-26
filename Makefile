CC = cc
CFLAGS = -O2 -std=c11 -Wall -Wextra -Wpedantic
LDLIBS = -pthread
SRC = ipcbench.c crc32.c
PYTHON = python3 -B

SAN_CFLAGS = -O1 -g -std=c11 -Wall -Wextra -Wpedantic \
             -fsanitize=address,undefined -fno-sanitize-recover=all \
             -fno-omit-frame-pointer
SAN_ENV = ASAN_OPTIONS=detect_leaks=1:exitcode=99 \
          UBSAN_OPTIONS=print_stacktrace=1:halt_on_error=1:exitcode=99

all: ipcbench

ipcbench: $(SRC) crc32.h
	$(CC) $(CPPFLAGS) $(CFLAGS) $(LDFLAGS) -o $@ $(SRC) $(LDLIBS)

# Same flags plus -Werror, built to a separate file so the default build is untouched.
strict: $(SRC) crc32.h
	$(CC) $(CPPFLAGS) $(CFLAGS) -Werror $(LDFLAGS) -o ipcbench-strict $(SRC) $(LDLIBS)
	rm -f ipcbench-strict

test: ipcbench crc-test
	$(PYTHON) tests/test.py
	$(PYTHON) tests/shortio.py

crc-test:
	$(PYTHON) tests/crc_reference.py

# ASan + UBSan end-to-end run. The LD_PRELOAD short-I/O test is deliberately
# not run against this build (see docs/validation.md).
ipcbench-asan: $(SRC) crc32.h
	$(CC) $(CPPFLAGS) $(SAN_CFLAGS) $(LDFLAGS) -o $@ $(SRC) $(LDLIBS)

sanitize: ipcbench-asan
	$(SAN_ENV) IPCBENCH=./ipcbench-asan $(PYTHON) tests/test.py

clean:
	rm -f ipcbench ipcbench-asan ipcbench-strict

.PHONY: all strict test crc-test sanitize clean
