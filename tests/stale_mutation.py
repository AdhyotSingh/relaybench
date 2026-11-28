"""Targeted stale-buffer mutation test for the copy verification path.

Shows that post-verification poisoning stops a previously correct private
buffer from masking an omitted or incomplete later copy.

Scenario: `ipcbench --slot-size 64 --sizes 100 shm copy`. The pre-flight
checks verify these messages in order:
  #2 1, #3 63, #4 64, #5 65, #6 127, #7 129, #8 199, #9 99, #10 100
(#1 is the CRC vector and is not verified). Message #9 (99 bytes) is shorter
than #8 (199 bytes), so without poisoning #9's private buffer still holds
#8's correct bytes. Payload bytes depend only on offset, so those stale bytes
equal #9's expected content.

Mutants (applied to a scratch copy of the source, never the repository):
  omitted     copy nothing for messages >= 9
  incomplete  copy only the first slot chunk for messages >= 9

Each mutant is built twice: as is (poisoning on) and with poisoning removed.
Expected: with poisoning the mutant is caught at length 99; without it the
run passes, which shows that poisoning is what catches the mutant.
"""
import os
import shutil
import subprocess
import tempfile

import bounded

MUTANTS = {
    'omitted': 'if (w->messages < 9) memcpy(w->dest + w->received, chunk, n);',
    'incomplete': 'if (w->messages < 9 || w->received == 0) '
                  'memcpy(w->dest + w->received, chunk, n);',
}
COPY = 'memcpy(w->dest + w->received, chunk, n);'
POISON = 'memset(w->dest, POISON, w->last_length);'


def build(root, mutant, poison):
    path = os.path.join(root, 'src', 'workload.c')
    with open(path) as f:
        src = f.read()
    assert src.count(COPY) == 1 and src.count(POISON) == 1, 'mutation anchors moved'
    src = src.replace(COPY, MUTANTS[mutant])
    if not poison:
        src = src.replace(POISON, '(void)0;')
    with open(path, 'w') as f:
        f.write(src)
    subprocess.run(['make', '-s', '-C', root, 'ipcbench'], check=True, timeout=120,
                   stdout=subprocess.DEVNULL)
    return os.path.join(root, 'ipcbench')


cases = 0
for mutant in MUTANTS:
    for poison in (True, False):
        with tempfile.TemporaryDirectory() as tmp:
            root = os.path.join(tmp, 'src-copy')
            os.mkdir(root)
            for item in ('Makefile', 'src', 'include'):
                (shutil.copytree if os.path.isdir(item) else shutil.copy)(
                    item, os.path.join(root, item))
            exe = build(root, mutant, poison)
            p = bounded.run([exe, '--slot-size', '64', '--sizes', '100', 'shm', 'copy',
                             '1', '0', os.path.join(tmp, 'out.csv')], timeout=60)
            label = f'{mutant} copy, poisoning {"on" if poison else "removed"}'
            if poison:
                assert p.returncode == 1, (label, p.returncode, p.stderr)
                assert 'copy verification failed length=99' in p.stderr, (label, p.stderr)
                print(f'PASS {label}: caught ({p.stderr.strip().splitlines()[-1]})')
            else:
                assert p.returncode == 0, (label, p.returncode, p.stderr)
                print(f'PASS {label}: stale buffer masks the defect (expected)')
            cases += 1
print(f'PASS stale-buffer mutation test: {cases} cases')
