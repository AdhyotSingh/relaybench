"""Check that optimized builds keep the copy workload's private-buffer copy.

src/workload.c is compiled at -O2 and -O3, exactly as the benchmark build
compiles it. The test requires a memcpy call (relocation) inside
workload_chunk, which is the shared-memory copy path. The stream copy path
needs no such check: the kernel stores into the buffer through read().
"""
import subprocess
import tempfile
import os

cases = 0
with tempfile.TemporaryDirectory() as tmp:
    for opt in ('-O2', '-O3'):
        obj = os.path.join(tmp, 'workload.o')
        subprocess.run(['cc', opt, '-std=c11', '-Iinclude', '-c', 'src/workload.c',
                        '-o', obj], check=True, timeout=60)
        dis = subprocess.run(['objdump', '-dr', '--no-show-raw-insn', obj], check=True,
                             capture_output=True, text=True, timeout=60).stdout
        start = dis.index('<workload_chunk>:')
        end = dis.find('\n\n', start)
        body = dis[start:end if end != -1 else len(dis)]
        assert 'memcpy' in body, f'{opt}: no memcpy in workload_chunk\n{body}'
        print(f'PASS {opt}: workload_chunk calls memcpy')
        cases += 1
print(f'PASS copy evidence: {cases} optimization levels')
