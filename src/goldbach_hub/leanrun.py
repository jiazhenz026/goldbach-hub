"""Run one Lean compile with hard limits. Shared by the hub (prebuilds) and gbhub check (the agent's own files).

The compiler runs inside a Windows job object: it dies with the program that started it, and it cannot take more
memory than allowed, so a runaway proof fails by itself instead of freezing the machine.
"""
import ctypes, os, re, subprocess, time
from ctypes import wintypes as w

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), *['..'] * 3)).replace('\\', '/')
BASE = ROOT + '/goldbach-work/lean'
LEAN = os.path.expanduser('~').replace('\\', '/') + '/.elan/toolchains/leanprover--lean4---v4.36.0/bin/lean.exe'
PKGS = 'Cli batteries Qq aesop proofwidgets importGraph LeanSearchClient plausible mathlib'.split()
BASE_PATH = [f'{BASE}/.lake/packages/{p}/.lake/build/lib/lean' for p in PKGS] + [BASE + '/.lake/build/lib/lean']
MEM_GB, MINUTES = 32, 60  # mapping Mathlib alone counts as 8 GB, so a proof really gets about 24

k32 = ctypes.WinDLL('kernel32', use_last_error=True)
k32.CreateJobObjectW.restype = k32.OpenProcess.restype = w.HANDLE
k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, w.LPCWSTR]
k32.SetInformationJobObject.argtypes = [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD]
k32.AssignProcessToJobObject.argtypes = [w.HANDLE, w.HANDLE]
k32.CloseHandle.argtypes = [w.HANDLE]
k32.TerminateJobObject.argtypes = [w.HANDLE, w.UINT]
k32.OpenProcess.argtypes = [w.DWORD, w.BOOL, w.DWORD]
k32.WaitForSingleObject.argtypes = [w.HANDLE, w.DWORD]


class _Basic(ctypes.Structure):
    _fields_ = [('ptime', ctypes.c_int64), ('jtime', ctypes.c_int64), ('flags', w.DWORD), ('minws', ctypes.c_size_t),
                ('maxws', ctypes.c_size_t), ('nproc', w.DWORD), ('affinity', ctypes.c_size_t), ('prio', w.DWORD), ('sched', w.DWORD)]


class _Ext(ctypes.Structure):
    _fields_ = [('basic', _Basic), ('io', ctypes.c_uint64 * 6), ('pmem', ctypes.c_size_t), ('jmem', ctypes.c_size_t),
                ('peakp', ctypes.c_size_t), ('peakj', ctypes.c_size_t)]


class _Mem(ctypes.Structure):
    _fields_ = [('len', w.DWORD), ('load', w.DWORD)] + [(n, ctypes.c_uint64) for n in ('tp', 'ap', 'tf', 'af', 'tv', 'av', 'ae')]


def free_gb():
    """(free physical memory, what is left of the commit limit)"""
    m = _Mem(len=ctypes.sizeof(_Mem))
    k32.GlobalMemoryStatusEx(ctypes.byref(m))
    return m.ap / 2**30, m.af / 2**30


def pid_alive(pid):
    h = k32.OpenProcess(0x100000, False, pid)  # SYNCHRONIZE
    if not h:
        return ctypes.get_last_error() == 5  # exists, but access denied
    try:
        return k32.WaitForSingleObject(h, 0) == 0x102
    finally:
        k32.CloseHandle(h)


def _job(mem_gb, kill_on_close=True):
    h = k32.CreateJobObjectW(None, None)
    x = _Ext()
    x.basic.flags = 0x200 | (0x2000 if kill_on_close else 0)  # kill on close, job memory limit
    x.jmem = int(mem_gb * 2**30)
    if not h or not k32.SetInformationJobObject(h, 9, ctypes.byref(x), ctypes.sizeof(x)):
        raise OSError('cannot create a job object')
    return h


def run(file, extra_path, args=(), log=None, mem_gb=MEM_GB, minutes=MINUTES, low=False, stop=None, exe=LEAN):
    """Compile `file`. Returns (exit code, output, reason); reason is '' | 'timeout' | 'stopped' | 'memory'."""
    env = dict(os.environ, LEAN_PATH=';'.join([p for p in extra_path if p] + BASE_PATH))
    log = log or file + '.log'
    cmd = [exe, '-DautoImplicit=false', '-DrelaxedAutoImplicit=false', '--tstack=131072', *args, file]
    flags = 0x08000000 | (0x4000 if low else 0)  # no window; below-normal priority for prebuilds
    job = _job(mem_gb)
    reason, end = '', time.monotonic() + minutes * 60
    try:
        with open(log, 'wb') as f:
            p = subprocess.Popen(cmd, env=env, stdin=subprocess.DEVNULL, stdout=f, stderr=subprocess.STDOUT, creationflags=flags)
            k32.AssignProcessToJobObject(job, int(p._handle))
            while True:
                try:
                    p.wait(0.3)
                    break
                except subprocess.TimeoutExpired:
                    reason = 'stopped' if stop and stop.is_set() else 'timeout' if time.monotonic() > end else ''
                    if reason:
                        p.kill()
                        p.wait()
                        break
    finally:
        k32.CloseHandle(job)
    out = open(log, encoding='utf-8', errors='replace').read()
    if p.returncode and not reason and re.search(r'out of memory|bad_alloc|memory limit', out, re.I):
        reason = 'memory'
    return p.returncode, out, reason


def imports_of(text):
    """Module names imported at the head of a Lean file (comments before and between imports are skipped)."""
    out, i, n = [], 0, len(text)
    word = re.compile(r'(?:public\s+|private\s+|meta\s+)*import\s+(?:all\s+)?([^\s]+)')
    while i < n:
        if text[i].isspace() or text[i] == '\ufeff':
            i += 1
        elif text.startswith('--', i):
            i = text.find('\n', i)
            if i < 0:
                break
        elif text.startswith('/-', i):
            depth, i = 1, i + 2
            while i < n and depth:
                if text.startswith('-/', i):
                    depth, i = depth - 1, i + 2
                elif text.startswith('/-', i):
                    depth, i = depth + 1, i + 2
                else:
                    i += 1
        elif re.compile(r'(module|prelude)\b').match(text, i):
            i = re.compile(r'\w+').match(text, i).end()
        else:
            m = word.match(text, i)
            if not m:
                break
            out.append(m[1])
            i = m.end()
    return out
