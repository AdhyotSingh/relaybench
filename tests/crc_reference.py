"""Verify crc32.c against an independent reference: Python's zlib.crc32.

crc32.c is compiled unchanged into a temporary shared library and called via
ctypes. Both APIs use the same convention: start from 0, chain the previous
result into the next call, and the init/final XOR is handled internally, so
crc32_update(0, m) == zlib.crc32(m) and chaining matches zlib.crc32(b, crc).

Randomized cases use a fixed seed (override with CRC_SEED) so failures can
be reproduced. Every executed case is counted and reported.
"""
import ctypes
import os
import random
import subprocess
import tempfile
import zlib

SEED = int(os.environ.get('CRC_SEED', '20261126'))
CAP = 256 * 1024          # ipcbench shared-memory slot size
MIB = 1 << 20

counts = {}


def case(category):
    counts[category] = counts.get(category, 0) + 1


with tempfile.TemporaryDirectory() as tmp:
    lib_path = os.path.join(tmp, 'libcrc32.so')
    subprocess.run(['cc', '-O2', '-std=c11', '-Wall', '-Wextra', '-Wpedantic',
                    '-shared', '-fPIC', '-Iinclude', '-o', lib_path, 'src/crc32.c'],
                   check=True, timeout=60)
    lib = ctypes.CDLL(lib_path)
    lib.crc32_update.restype = ctypes.c_uint32
    lib.crc32_update.argtypes = [ctypes.c_uint32, ctypes.c_void_p, ctypes.c_size_t]
    lib.crc32_selftest.restype = ctypes.c_int
    lib.crc32_selftest.argtypes = []

    def c_crc(data, offset=0, crc=0):
        """crc32_update over data placed at a chosen misalignment."""
        buf = ctypes.create_string_buffer(len(data) + 16)
        base = ctypes.addressof(buf)
        start = base + ((offset - base) % 8)   # address = offset (mod 8)
        assert start % 8 == offset % 8
        ctypes.memmove(start, data, len(data))
        return lib.crc32_update(crc, start, len(data))

    def c_chunks(data, cuts, offset=0):
        crc = 0
        bounds = [0] + sorted(cuts) + [len(data)]
        for a, b in zip(bounds, bounds[1:]):
            crc = c_crc(data[a:b], offset, crc)
        return crc

    def z_chunks(data, cuts):
        crc = 0
        bounds = [0] + sorted(cuts) + [len(data)]
        for a, b in zip(bounds, bounds[1:]):
            crc = zlib.crc32(data[a:b], crc)
        return crc

    def check(data, category, offset=0):
        want = zlib.crc32(data)
        got = c_crc(data, offset)
        assert got == want, (category, len(data), offset, hex(got), hex(want))
        case(category)
        return want

    # 1. Canonical vector and the library's own self-test.
    assert check(b'123456789', 'canonical vector') == 0xCBF43926
    assert lib.crc32_selftest() == 0
    case('library self-test')

    # 2. Empty input, and empty chunks leave any running CRC unchanged.
    assert check(b'', 'empty input') == 0
    for value in (0, 1, 0xCBF43926, 0xFFFFFFFF, 0x80000000, 0x12345678):
        assert c_crc(b'', 0, value) == value == zlib.crc32(b'', value)
        case('empty chunk identity')

    # 3. Every single-byte message.
    for b in range(256):
        check(bytes([b]), 'single byte (all 256 values)')

    rng = random.Random(SEED)

    # 4. Every length 0..64 at every alignment 0..7 (8-byte loop boundaries).
    for n in range(65):
        data = rng.randbytes(n)
        for offset in range(8):
            check(data, 'lengths 0-64 x alignments 0-7', offset)

    # 5. Powers of two, their neighbours, and ipcbench chunk boundaries,
    #    each at an aligned and an unaligned address.
    lengths = set()
    for k in range(21):
        lengths.update({2**k - 1, 2**k, 2**k + 1})
    lengths.update({CAP - 1, CAP, CAP + 1, 2*CAP - 1, 2*CAP + 1, MIB - 1, MIB})
    pool = rng.randbytes(MIB + 1)
    for n in sorted(lengths):
        for offset in (0, 3):
            check(pool[:n], 'powers of two +/-1 and slot boundaries', offset)

    # 6. Deterministic random payloads with random alignment and random
    #    incremental splits (cut points may repeat, giving empty chunks).
    plan = [(400, 0, 64), (300, 65, 4096), (250, 4097, 65536), (50, 65537, MIB)]
    for number, lo, hi in plan:
        for _ in range(number):
            n = rng.randint(lo, hi)
            data = rng.randbytes(n)
            offset = rng.randrange(8)
            want = check(data, 'random payload (one-shot)', offset)
            cuts = [rng.randint(0, n) for _ in range(rng.randint(1, 8))]
            got = c_chunks(data, cuts, rng.randrange(8))
            assert got == want == z_chunks(data, cuts), ('split', n, cuts)
            case('random payload (incremental split)')

    # 7. Large payloads, fed whole and in the chunk sizes the benchmark uses:
    #    256 KiB shared slots, 64 KiB pipe capacity, 4093-byte shim fragments.
    for label, data in (('random', pool[:MIB]), ('zeros', bytes(MIB)),
                        ('0xFF', b'\xff' * MIB)):
        want = check(data, 'large 1 MiB payload')
        for step in (CAP, 64 * 1024, 4093):
            cuts = list(range(step, MIB, step))
            assert c_chunks(data, cuts) == want == z_chunks(data, cuts), (label, step)
            case('large 1 MiB incremental')

total = sum(counts.values())
print(f'CRC reference seed: {SEED}')
for category, n in counts.items():
    print(f'  {n:5d}  {category}')
print(f'PASS crc32.c matches zlib.crc32: {total} cases')
