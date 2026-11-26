"""Force short reads/writes and EINTR on the pipe transport via LD_PRELOAD.

Run against the normal build only: the preload shim is not combined with the
sanitizer runtime, which expects to be first in the initial library list.
"""
import os
from pathlib import Path
import subprocess
import tempfile

import bounded

with tempfile.TemporaryDirectory() as tmp:
    shim = str(Path(tmp) / 'shortio.so')
    subprocess.run(['cc', '-shared', '-fPIC', '-Wall', '-Wextra', '-o', shim,
                    'tests/shortio.c', '-ldl'], check=True, timeout=60)
    for mode in ('crc', 'transfer'):
        env = dict(os.environ, LD_PRELOAD=shim)
        p = bounded.run(['./ipcbench', 'pipe', mode, '2', '1', str(Path(tmp)/'out.csv')],
                        env=env)
        assert p.returncode == 0, (mode, p.returncode, p.stderr)
        print(p.stderr, end='')
        print('PASS forced short reads/writes + EINTR:', mode)
