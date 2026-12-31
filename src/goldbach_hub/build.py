"""Compile slots, the shared olean store and prebuilding."""
import json, os, re, shutil, subprocess, threading, time
from hashlib import sha1, sha256
from pathlib import Path

from . import leanrun
from .core import SITE, HubError  # noqa: F401
from .paths import ROOT

SLOT_DIR = ROOT / 'scratch/monitor/cm/yu/lean/.slots'  # shared with tools/tcheck.sh, so both respect one limit
NSLOTS, KEEP_SNIPE, LONG_MIN, MIN_FREE = 14, 2, 2, 6
WORKERS = 8  # modules built at once at most; prebuilds are held to Slots.max_prebuild
NEW_JOB_GB, NEW_JOB_COMMIT = 3, 8  # every Lean process reserves 8 GB of commit for Mathlib as it starts
# older olean folders and the source tree each was built from
LEGACY = {ROOT / 'scratch/monitor/other/real': ROOT / 'envs/other-main/lean', ROOT / 'scratch/monitor/cm/real2': ROOT / 'envs/cm-mazur/lean',
          ROOT / 'real-olean': ROOT / 'goldbach-work/lean'}


class Slots:
    """Hands out the machine-wide compile slots: snipe > long > prebuild."""
    def __init__(self, folder=SLOT_DIR, free=leanrun.free_gb, alive=leanrun.pid_alive, n=NSLOTS, clock=time.time):
        self.dir, self.free, self.alive, self.n, self.clock = Path(folder), free, alive, n, clock
        self.dir.mkdir(parents=True, exist_ok=True)
        self.cv = threading.Condition()
        self.held, self.wait, self.seq = {}, {}, 0
        self.max_prebuild = 3
        self.last_abort = 0
        for d in self.dir.glob('slot*'):  # left over from a hub that died
            f = d / 'hub'
            if f.exists() and not self._owner(f):
                shutil.rmtree(d, ignore_errors=True)
            elif f.exists():
                # a gbhub compile that outlived the old hub keeps its slot
                pid, kind, label = (f.read_text(encoding='utf-8').split('\t') + ['', ''])[:3]
                self.held[int(d.name[4:])] = dict(pid=int(pid), kind=kind, label=label, at=d.stat().st_mtime, stop=None)

    def _owner(self, f):
        try:
            pid = int(f.read_text(encoding='utf-8').split('\t')[0])
            return pid != os.getpid() and self.alive(pid)
        except (OSError, ValueError):
            return False

    def _busy(self):
        out = {}
        for d in self.dir.glob('slot*'):
            try:
                out[int(d.name[4:])] = d.stat().st_mtime
            except (OSError, ValueError):
                pass
        return out

    def _may(self, kind, busy):
        free = self.n - len(busy)
        now = self.clock()
        def fresh(secs):  # compiles that have not taken their memory yet
            return sum(1 for t in busy.values() if now - t < secs)
        phys, commit = self.free()
        if free <= 0 or phys - NEW_JOB_GB * fresh(45) < MIN_FREE or commit - NEW_JOB_COMMIT * (fresh(10) + 1) < 4:
            return False
        run = [h['kind'] for h in self.held.values()]
        if kind == 'snipe':
            return True
        if kind == 'long':
            return free > KEEP_SNIPE or run.count('long') < LONG_MIN
        return free > KEEP_SNIPE and run.count('prebuild') < self.max_prebuild and not any(
            x['kind'] != 'prebuild' for x in self.wait.values())

    def acquire(self, kind, pid, label='', timeout=50, stop=None):
        """Slot number, or None if none became free in time. `stop` is set when a prebuild must give way."""
        rank = {'snipe': 0, 'long': 1, 'prebuild': 2}
        end = time.monotonic() + timeout
        with self.cv:
            me = self.wait.get((pid, label))
            if not me:
                self.seq += 1
                me = dict(kind=kind, seq=self.seq, label=label, since=self.clock())
            me['seen'] = None
            self.wait[(pid, label)] = me
            while True:
                for k, x in list(self.wait.items()):  # a client that stopped asking no longer waits
                    if x['seen'] and self.clock() - x['seen'] > 5:
                        del self.wait[k]
                busy = self._busy()
                mine = (rank[kind], me['seq'])
                if self._may(kind, busy) and not any((rank[x['kind']], x['seq']) < mine and self._may(x['kind'], busy)
                                                     for x in self.wait.values()):
                    for i in range(1, self.n + 1):
                        d = self.dir / f'slot{i}'
                        try:
                            d.mkdir()
                        except OSError:
                            continue
                        # No `pid` file: tools/tcheck.sh reads that as an msys pid and would reclaim the slot.
                        (d / 'hub').write_text(f'{pid}\t{kind}\t{label}', encoding='utf-8')
                        self.held[i] = dict(pid=pid, kind=kind, label=label, at=self.clock(), stop=stop)
                        self.wait.pop((pid, label), None)
                        return i
                if kind == 'snipe':
                    self._make_room()
                left = end - time.monotonic()
                if left <= 0:
                    me['seen'] = self.clock()
                    return None
                self.cv.wait(min(left, 0.5))

    def _make_room(self):
        pre = [h for h in self.held.values() if h['kind'] == 'prebuild' and h['stop'] and not h['stop'].is_set()]
        if pre and self.clock() - self.last_abort > 3:
            self.last_abort = self.clock()
            max(pre, key=lambda h: h['at'])['stop'].set()  # the youngest one loses the least work

    def stop_prebuilds(self):
        """The user switched prebuilding off: free the machine now, not when the running ones are done."""
        with self.cv:
            for h in self.held.values():
                if h['kind'] == 'prebuild' and h['stop']:
                    h['stop'].set()

    def release(self, i, pid):
        with self.cv:
            h = self.held.get(i)
            if h and h['pid'] == pid:
                del self.held[i]
                shutil.rmtree(self.dir / f'slot{i}', ignore_errors=True)
                self.cv.notify_all()

    def reap(self):
        """Give back slots whose program is gone, and drop those of killed tools/tcheck.sh runs."""
        for i, h in list(self.held.items()):
            if h['pid'] != os.getpid() and not self.alive(h['pid']):
                self.release(i, h['pid'])
        old = [d for d in self.dir.glob('slot*') if (d / 'pid').exists()]
        if old and self.wait:
            bash = r'C:\Program Files\Git\bin\bash.exe'
            sh = 'mkdir "$1/.reclaim" 2>/dev/null || exit 0; for p in "$1"/slot*/pid; do q=$(cat "$p" 2>/dev/null); [ -n "$q" ] && ! kill -0 "$q" 2>/dev/null && rm -rf "$(dirname "$p")"; done; rmdir "$1/.reclaim"'
            try:
                subprocess.run([bash, '-c', sh, 'reap', str(self.dir).replace('\\', '/')], timeout=30, creationflags=0x08000000)
            except subprocess.TimeoutExpired:
                shutil.rmtree(self.dir / '.reclaim', ignore_errors=True)  # the killed script may have left its lock
                raise

    def state(self):
        now = self.clock()
        with self.cv:
            legacy = [i for i in self._busy() if i not in self.held]
            return dict(total=self.n, free=self.n - len(self._busy()), gb=round(self.free()[0], 1), commit=round(self.free()[1], 1),
                        running=[dict(slot=i, kind=h['kind'], label=h['label'], secs=now - h['at']) for i, h in sorted(self.held.items())]
                        + [dict(slot=i, kind='old', label='旧脚本 tcheck.sh', secs=0) for i in legacy],
                        waiting=[dict(kind=x['kind'], label=x['label'], secs=now - x['since'])
                                 for x in sorted(self.wait.values(), key=lambda x: x['seq'])])


class Cold(Exception):
    """The file is not on this computer yet. `Builder.warm` downloads it, outside the lock."""


# goldbach-work is a partial clone: by itself git downloads each missing file alone, for seconds, while we hold the lock.
LOCAL = dict(os.environ, GIT_NO_LAZY_FETCH='1')


def lean_args(opts):
    """Compiler arguments for a library's `leanOptions`, written the way Lake passes them (-Dname=value)."""
    if isinstance(opts, dict):  # [lean_lib.leanOptions] table; dotted keys such as pp.unicode.fun arrive nested
        def flat(d, pre=''):
            for k, v in d.items():
                yield from flat(v, f'{pre}{k}.') if isinstance(v, dict) else [(pre + k, v)]
        items = list(flat(opts))
    else:  # leanOptions = [{name = ..., value = ...}]
        items = [(o['name'], o['value']) for o in opts or []]
    return [f"-D{k}={str(v).lower() if isinstance(v, bool) else v}" for k, v in items]


class Lib:
    """One [[lean_lib]] of the platform lakefile: its source folder, the modules it owns and how Lake compiles them."""
    def __init__(self, c):
        self.name = c.get('name', '')
        self.src = (c.get('srcDir') or '.').replace('\\', '/').strip('/')
        self.src = '' if self.src in ('', '.') else self.src.removeprefix('./')
        self.roots = list(c.get('roots', [self.name]))
        self.globs = list(c.get('globs', self.roots))
        self.args = lean_args(c.get('leanOptions')) + [str(a) for a in c.get('moreLeanArgs', [])]

    def owns(self, mod):
        """Lake's isLocalModule: under one of the roots, or matched by a glob (X.+ submodules, X.* X and submodules)."""
        def match(g):
            if g.endswith(('.+', '.*')):
                return mod.startswith(g[:-1]) or (g[-1] == '*' and mod == g[:-2])
            return mod == g
        return any(mod == r or mod.startswith(r + '.') for r in self.roots) or any(match(g) for g in self.globs)


def lake_libs(text):
    import tomllib
    return [Lib(c) for c in tomllib.loads(text).get('lean_lib', [])]


class Repo:
    """Reads modules straight from git objects of origin/main; no working tree of our own."""
    def __init__(self, path=ROOT / 'goldbach-work'):
        self.path, self.cat, self.lock = str(path), None, threading.Lock()

    def git(self, *a, timeout=300):
        r = subprocess.run(['git', '-C', self.path, *a], capture_output=True, timeout=timeout, creationflags=0x08000000)
        if r.returncode:
            raise RuntimeError(f"git {a[0]}: {r.stderr.decode('utf-8', 'replace')[-300:]}")
        return r.stdout.decode('utf-8', 'replace')

    def fetch(self):
        self.git('fetch', '-q', 'origin', 'main')

    def remote_head(self):
        head = self.git('ls-remote', 'origin', 'refs/heads/main', timeout=20).split()
        if not head:
            raise RuntimeError('git ls-remote returned nothing')
        return head[0]

    def merged(self, rev, mods):
        """Which of these modules exist at rev. Fetches it first when it is not here yet."""
        for i in range(6):
            try:
                self.git('cat-file', '-e', rev + '^{commit}')
                break
            except RuntimeError:
                try:
                    self.fetch()
                except RuntimeError as e:  # another program may be fetching right now
                    if 'lock' not in str(e) or i == 5:
                        raise
                    time.sleep(0.5)
        paths = {'lean/' + m.replace('.', '/') + '.lean': m for m in mods}
        out = self.git('-c', 'core.quotepath=off', 'ls-tree', '--name-only', rev, '--', *paths)
        return {paths[p] for p in out.splitlines() if p in paths}

    def rev(self):
        return self.git('rev-parse', 'origin/main').strip()

    def tree(self, rev):
        """module name -> blob id"""
        return self.layout(rev)[0]

    def layout(self, rev):
        """(module name -> blob id, module name -> extra compiler arguments).

        Every file under lean/ is named by its path, as before. Libraries with their own srcDir in the lakefile (the
        GL(n) and GRH libraries) add their files under the names Lean imports them by, and modules of a library with
        leanOptions or moreLeanArgs are compiled with those.
        """
        files = {}
        for l in self.git('ls-tree', '-r', rev, 'lean/').splitlines():
            meta, path = l.split('\t', 1)
            if path.endswith('.lean'):
                files[path[5:-5]] = meta.split()[2]
        out = {p.replace('/', '.'): s for p, s in files.items()}
        try:
            libs = lake_libs(self.git('show', f'{rev}:lean/lakefile.toml'))
        except (RuntimeError, ValueError, KeyError, TypeError):
            libs = []
        owner = lambda m: next((x for x in libs if x.owns(m)), None)  # noqa: E731  Lake takes the first library that claims a name
        opts = {}
        for m in out:
            o = owner(m)
            if o and not o.src and o.args:
                opts[m] = o.args
        for lib in libs:
            if not lib.src:
                continue
            pre = lib.src + '/'
            for p, s in files.items():
                if p.startswith(pre):
                    m = p[len(pre):].replace('/', '.')
                    if owner(m) is lib:
                        out[m] = s
                        if lib.args:
                            opts[m] = lib.args
                        else:
                            opts.pop(m, None)
        return out, opts

    def blob(self, sha):
        with self.lock:
            if not self.cat or self.cat.poll() is not None:
                self.cat = subprocess.Popen(['git', '-C', self.path, 'cat-file', '--batch'], stdin=subprocess.PIPE,
                                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=0x08000000, env=LOCAL)
            self.cat.stdin.write(sha.encode() + b'\n')
            self.cat.stdin.flush()
            head = self.cat.stdout.readline().split()
            if len(head) != 3:
                raise Cold(f'git object {sha} is missing')
            data = self.cat.stdout.read(int(head[2]))
            self.cat.stdout.read(1)
            return data

    def download(self, shas):
        """Get these files from GitHub in one go."""
        for i in range(4):
            r = subprocess.run(['git', '-C', self.path, '-c', 'fetch.negotiationAlgorithm=noop', 'fetch', '-q', 'origin', '--no-tags',
                                '--no-write-fetch-head', '--recurse-submodules=no', '--filter=blob:none', '--stdin'],
                               input='\n'.join(shas).encode() + b'\n', capture_output=True, timeout=300, creationflags=0x08000000)
            if not r.returncode:
                return
            err = r.stderr.decode('utf-8', 'replace')[-300:]
            if 'lock' not in err:
                break
            time.sleep(1)  # another program is fetching
        raise RuntimeError(f'git fetch: {err}')

    def times(self, rev):
        """module name -> time of its last commit"""
        out, t = {}, 0
        for l in self.git('log', '--format=@%ct', '--name-only', rev, '--', 'lean/Conjectures').splitlines():
            if l.startswith('@'):
                t = int(l[1:])
            elif l.endswith('.lean'):
                out.setdefault(l[5:-5].replace('/', '.'), t)
        return out


class Builder:
    """Keeps <store>/live full of oleans that match origin/main.

    A module's key covers its source and the keys of everything it imports, so an olean counts as valid only while
    nothing below it has changed. Prebuilding order: asked for by an agent > imports of new and claimed tasks >
    freshly merged modules > imports of the other open tasks.
    """
    def __init__(self, hub, slots, store, repo=None, run=leanrun.run, base=leanrun.BASE_PATH[-1], legacy=LEGACY):
        self.hub, self.slots, self.repo, self.run = hub, slots, repo or Repo(), run
        self.store = Path(store)
        self.live_dir, self.src, self.tmp = self.store / 'live', self.store / 'src', self.store / 'tmp'
        for d in (self.live_dir, self.src, self.tmp):
            d.mkdir(parents=True, exist_ok=True)
        self.base, self.legacy = Path(base), {Path(p): Path(s) for p, s in legacy.items()}
        self.lock = threading.RLock()
        self.cv = threading.Condition(self.lock)
        self.tree, self.rev, self.ctime, self.opts = {}, None, {}, {}
        self._keys, self._fresh, self._base = {}, {}, {}
        self.busy, self.asked, self.order, self.merged = {}, {}, [], {}
        self.dirty, self.planned, self.known, self._imps = True, 0, frozenset(), {}
        self.cold, self.last = set(), dict(live=0, want=0, todo=0, rev='', busy=[], failed=[])
        self.closing = threading.Event()
        hub.x('CREATE TABLE IF NOT EXISTS mods(mod TEXT PRIMARY KEY, key TEXT, state TEXT, tries INTEGER, secs REAL, ts REAL, err TEXT)')
        hub.x('CREATE TABLE IF NOT EXISTS blob_imports(blob TEXT PRIMARY KEY, imports TEXT)')
        self.mods = {r['mod']: r for r in hub.q('SELECT * FROM mods')}
        for m, r in list(self.mods.items()):
            if r['state'] == 'ok' and not self.path(m).exists():
                del self.mods[m]

    # ---- names and versions
    def path(self, mod, ext='.olean'):
        return self.live_dir / (mod.replace('.', '/') + ext)

    def in_base(self, mod):
        if mod not in self._base:
            self._base[mod] = (self.base / (mod.replace('.', '/') + '.olean')).exists()
        return self._base[mod]

    def ours(self, mod):
        """Modules the store is responsible for: merged Conjectures, plus library files the shared build lacks."""
        return mod in self.tree and (mod.startswith('Conjectures.') or not self.in_base(mod))

    def deps(self, mod):
        sha = self.tree[mod]
        if sha in self._imps:
            return [m for m in self._imps[sha] if self.ours(m)]
        r = self.hub.one('SELECT imports FROM blob_imports WHERE blob=?', sha)
        if not r:
            raise Cold(mod)  # never ask git here: we hold the lock, and one miss makes it search thousands of packs
        self._imps[sha] = imps = json.loads(r['imports'])
        return [m for m in imps if self.ours(m)]

    def _read(self, sha):
        imps = leanrun.imports_of(self.repo.blob(sha).decode('utf-8', 'replace'))
        self.hub.x('INSERT OR REPLACE INTO blob_imports VALUES(?,?)', sha, json.dumps(imps))
        return imps

    def warm(self, tree=None, roots=None):
        """Make everything these modules import readable from this computer. Slow, so never call it with the lock held."""
        mine = roots is None
        if mine:
            with self.lock:
                tree, roots = self.tree, list(self.cold)
        seen, front, siblings = set(), roots, None
        while front:
            front = [m for m in dict.fromkeys(front) if m not in seen and m in tree and (m.startswith('Conjectures.') or not self.in_base(m))]
            seen.update(front)
            absent = []
            for m in front:
                sha = tree[m]
                if sha not in self._imps:
                    r = self.hub.one('SELECT imports FROM blob_imports WHERE blob=?', sha)
                    if r:
                        self._imps[sha] = json.loads(r['imports'])
                    else:
                        absent.append(m)
            if absent:
                if siblings is None:
                    siblings = {}
                    for m in tree:
                        siblings.setdefault(m.rpartition('.')[0], []).append(m)
                # Parts of one proof import each other in a chain, so their whole folder comes along.
                want = {tree[m] for m in absent}
                for d in dict.fromkeys(m.rpartition('.')[0] for m in absent):
                    if len(siblings[d]) <= 300 and len(want) < 5000:
                        want |= {tree[x] for x in siblings[d] if tree[x] not in self._imps
                                 and not self.hub.one('SELECT 1 FROM blob_imports WHERE blob=?', tree[x])}
                err = None
                try:
                    self.repo.download(sorted(want))
                except RuntimeError as e:
                    err = e  # they may be here all the same
                for sha in want:  # the siblings too, or they would be asked for again
                    try:
                        self._imps[sha] = self._read(sha)
                    except Cold as e:
                        raise err or e
            front = [d for m in front for d in self._imps[tree[m]]]
        if mine:
            if roots:
                with self.cv:
                    self.cold -= set(roots)
                    self.dirty = True
                    self.cv.notify_all()
            self.hub.ok('依赖文件')

    def closure(self, roots, skip=()):
        """Everything the roots need, dependencies first. `skip` must hold whole closures."""
        out, state = [], {}
        for r in roots:
            stack = [(r, False)]
            while stack:
                m, done = stack.pop()
                if done:
                    if state[m] != 2:
                        state[m] = 2
                        out.append(m)
                elif m not in state and m not in skip and self.ours(m):
                    state[m] = 1
                    stack.append((m, True))
                    stack.extend((d, False) for d in reversed(self.deps(m)))
        return out

    def key(self, mod):
        if mod not in self._keys:
            for m in self.closure([mod]):
                if m not in self._keys:
                    own = [' '.join(self.opts[m])] if m in self.opts else []  # a library's options are part of what it builds
                    self._keys[m] = sha256('|'.join([self.tree[m]] + own + [d + self._keys.get(d, '') for d in self.deps(m)]).encode()).hexdigest()[:20]
        return self._keys.get(mod)

    def valid(self, mod):
        r = self.mods.get(mod)
        return bool(r and r['state'] == 'ok' and r['key'] == self.key(mod))

    def failed(self, mod):
        r = self.mods.get(mod)
        return bool(r and r['state'] == 'fail' and r['tries'] >= 2 and r['key'] == self.key(mod))

    def _record(self, mod, key, state, secs=0, err=''):
        old = self.mods.get(mod) or {}
        tries = (old['tries'] if old.get('state') == 'fail' and old.get('key') == key else 0) + 1
        r = dict(mod=mod, key=key, state=state, tries=tries, secs=secs, ts=self.hub.clock(), err=err[-1500:])
        self.mods[mod] = r
        self.hub.x('INSERT OR REPLACE INTO mods VALUES(?,?,?,?,?,?,?)', *r.values())

    # ---- following origin/main
    def sync(self):
        try:
            self.repo.fetch()
        except Exception as e:  # another program may be fetching into the same repository
            if 'lock' not in str(e):
                raise
        rev = self.repo.rev()
        if rev == self.rev:
            self.hub.ok('主干')
            return
        (tree, opts), ctime = self.repo.layout(rev), self.repo.times(rev)
        self.warm(tree, [m for m, r in list(self.mods.items()) if r['state'] == 'ok'])
        with self.cv:
            if self.tree:
                now = self.hub.clock()
                for m, sha in tree.items():
                    if m.startswith('Conjectures.') and self.tree.get(m) != sha:
                        self.merged[m] = now
            else:
                # In a shallow clone every older file carries the time of the oldest commit.
                cut = max(self.hub.clock() - 86400, min(ctime.values(), default=0))
                self.merged = {m: t for m, t in ctime.items() if t > cut and m in tree}
            self.tree, self.rev, self.ctime, self.opts = tree, rev, ctime, opts
            self._keys, self._fresh = {}, {}
            for m, r in list(self.mods.items()):
                if r['state'] == 'ok' and (not self.ours(m) or r['key'] != self.key(m)):
                    self._discard(m)
            self.dirty = True
            self.cv.notify_all()
        self.hub.ok('主干')

    def _discard(self, mod):
        for ext in ('.olean', '.ilean'):
            try:
                self.path(mod, ext).unlink(missing_ok=True)
            except OSError:  # a running compile still reads it; it is replaced when the new one is ready
                pass
        self.mods.pop(mod, None)
        self.hub.x('DELETE FROM mods WHERE mod=?', mod)

    # ---- taking over what the older prebuilders made
    def _since(self, folder, mod):
        """Olean files made after this time come from the current text of the module."""
        f = self.legacy[folder] / (mod.replace('.', '/') + '.lean')
        try:  # git rewrites a file only when it changes, so its time in the old source tree is the exact answer
            text = f.read_bytes().replace(b'\r\n', b'\n')
            if sha1(b'blob %d\0' % len(text) + text).hexdigest() == self.tree[mod]:
                return f.stat().st_mtime + 2
        except OSError:
            pass
        return self.ctime.get(mod, time.time()) + 1200

    def fresh(self, folder, mod):
        """The olean in an old folder was made after the module's last change, and so was everything below it."""
        k = (folder, mod)
        if k not in self._fresh:
            ok = True
            for m in self.closure([mod]):
                km = (folder, m)
                if km in self._fresh:
                    continue
                o = folder / (m.replace('.', '/') + '.olean')
                try:
                    t = o.stat()
                    ok = (t.st_size > 0 and t.st_mtime < time.time() - 60 and t.st_mtime > self._since(folder, m)
                          and not o.with_suffix('.buildlock').exists()
                          and all(self._fresh.get((folder, d)) and
                                  (folder / (d.replace('.', '/') + '.olean')).stat().st_mtime <= t.st_mtime for d in self.deps(m)))
                except OSError:
                    ok = False
                self._fresh[km] = ok
        return self._fresh.get(k, False)

    def adopt(self, mod):
        for f in self.legacy:
            if self.fresh(f, mod):
                self.path(mod).parent.mkdir(parents=True, exist_ok=True)
                for ext in ('.ilean', '.olean'):
                    s = f / (mod.replace('.', '/') + ext)
                    if s.exists():
                        t = self.path(mod, ext + '.tmp')
                        shutil.copyfile(s, t)
                        os.replace(t, self.path(mod, ext))
                self._record(mod, self.key(mod), 'ok')
                return True
        return False

    # ---- what to build next
    def ask(self, mods, kind='snipe'):
        """An agent needs these now. Returns {module: 'ready' | 'building' | 'waiting' | 'failed' | 'unknown'}."""
        out = {}
        with self.cv:
            for m in mods:
                if not self.tree and m.startswith('Conjectures.'):
                    out[m] = 'waiting'  # just started: main has not been read yet
                    continue
                if not self.ours(m):
                    out[m] = 'ready' if self.in_base(m) else 'unknown'
                    continue
                try:
                    need = [x for x in self.closure([m]) if not self.valid(x)]
                except Cold:
                    self.cold.add(m)
                    self.asked[m] = (kind, self.hub.clock())
                    out[m] = 'waiting'
                    continue
                if any(self.failed(x) for x in need):
                    out[m] = 'failed'
                elif need:
                    self.asked[m] = (kind, self.hub.clock())
                    out[m] = 'building' if any(x in self.busy for x in need) else 'waiting'
                else:
                    out[m] = 'ready'
            if any(v == 'waiting' for v in out.values()):
                self.cv.notify_all()
        return out

    def missing(self, mods):
        """How many modules would have to be compiled before these can be imported."""
        if not self.lock.acquire(timeout=1):
            raise TimeoutError('the builder is busy')
        try:
            return sum(1 for m in self.closure(mods) if not self.valid(m) and not any(self.fresh(f, m) for f in self.legacy)) + sum(
                1 for m in mods if m not in self.tree)
        finally:
            self.lock.release()

    def _task_imports(self, where, *a):
        rows = self.hub.q(f"SELECT imports FROM tasks WHERE status='open' AND full=1 AND {where}", *a)
        return [m for r in rows for m in json.loads(r['imports'] or '[]')]

    def named(self, t):
        """Modules a task needs: its imports, and those its brief names in full or by the last part of their name."""
        out = json.loads(t.get('imports') or '[]')
        brief, home = t.get('brief') or '', (t.get('module') or '').rpartition('.')[0]
        out += re.findall(r'Conjectures(?:\.[A-Z]\w*)+', brief, re.A)
        if home:
            out += [f'{home}.{w}' for w in re.findall(r'(?<![\w.])[A-Z][a-z0-9]+[A-Z]\w+', brief, re.A)]
        return [m for m in dict.fromkeys(out) if m in self.tree and m != t.get('module')]

    def plan(self):
        """(module, tier) in build order; tier 0 is waited for by an agent."""
        now = self.hub.clock()
        self.asked = {m: v for m, v in self.asked.items() if now - v[1] < 1800 and (m in self.cold or not self.valid(m))}
        tiers = [list(self.asked),
                 [m for t in self.hub.q("""SELECT imports, brief, module FROM tasks WHERE status='open' AND full=1 AND
                     (id IN (SELECT task_id FROM claims) OR opened_at>?) ORDER BY opened_at DESC""", now - 7200) for m in self.named(t)],
                 sorted((m for m, t in self.merged.items() if now - t < 86400), key=lambda m: -self.merged[m]),
                 self._task_imports('1 ORDER BY points_base DESC')]
        seen, out = set(), []
        for n, roots in enumerate(tiers):
            for r in dict.fromkeys(roots):
                if r in seen or r in self.cold or not self.ours(r):
                    continue
                try:
                    todo = self.closure([r], seen)
                except Cold:
                    self.cold.add(r)
                    continue
                seen.update(todo)
                out += [(m, n) for m in todo]
        return out

    def next(self):
        """Claim one module that can be built or adopted now, or None."""
        with self.lock:
            if not self.tree:
                return None
            if self.dirty or self.hub.clock() - self.planned > 60 or any(m not in self.known for m in self.asked):
                self.order = self.plan()
                self.known = {m for m, n in self.order if n == 0} | self.cold
                self.dirty, self.planned = False, self.hub.clock()
            full = self.hub.setting('prebuild')
            pre = sum(1 for b in self.busy.values() if b['tier'])
            for m, tier in self.order:
                if m in self.busy or m not in self.tree or self.valid(m) or self.failed(m):
                    continue
                if tier and pre >= self.slots.max_prebuild:
                    return None  # the other threads stay free for what an agent asks for
                if not all(self.valid(d) for d in self.deps(m)):
                    continue
                if tier and not full and not any(self.fresh(f, m) for f in self.legacy):
                    continue
                kind = max((v[0] for v in self.asked.values()), default='snipe') if tier == 0 else 'prebuild'
                self.busy[m] = dict(at=self.hub.clock(), tier=tier)
                return m, kind
            return None

    def work(self, mod, kind):
        """Adopt or compile one claimed module. Returns 'adopted' | 'ok' | 'fail' | 'aborted' | 'changed'."""
        slot = None
        stop = threading.Event()
        try:
            with self.lock:
                key = self.key(mod)
                if self.adopt(mod):
                    return 'adopted'
                sha, extra = self.tree[mod], self.opts.get(mod, [])
            try:
                text = self.repo.blob(sha)
            except Cold:
                self.repo.download([sha])
                text = self.repo.blob(sha)
            f = self.src / (mod.replace('.', '/') + '.lean')
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_bytes(text)
            while slot is None:
                slot = self.slots.acquire(kind, os.getpid(), mod, 30, stop if kind == 'prebuild' else None)
                if slot is None and kind == 'prebuild' and not self.hub.setting('prebuild'):
                    return 'aborted'
                if slot is None and (self.closing.is_set() or self.tree.get(mod) is None or self.key(mod) != key):
                    return 'changed'
            t0 = time.time()
            o, i = self.tmp / f'{mod}.olean', self.tmp / f'{mod}.ilean'
            rc, out, why = self.run(str(f).replace('\\', '/'), [str(self.live_dir).replace('\\', '/')],
                                    ['-o', str(o).replace('\\', '/'), '-i', str(i).replace('\\', '/'), *extra],
                                    log=str(self.tmp / f'{mod}.log'), low=kind == 'prebuild', stop=stop)
            secs = time.time() - t0
            if why == 'stopped':
                return 'aborted'
            with self.lock:
                if mod not in self.tree or self.key(mod) != key or not all(self.valid(d) for d in self.deps(mod)):
                    return 'changed'
                if rc or not o.exists():
                    self._record(mod, key, 'fail', secs, {'timeout': '超过 60 分钟', 'memory': '超过内存上限'}.get(why, '') + out[-1200:])
                    return 'fail'
                self.path(mod).parent.mkdir(parents=True, exist_ok=True)
                for a, ext in ((i, '.ilean'), (o, '.olean')):
                    if a.exists():
                        os.replace(a, self.path(mod, ext))
                self._record(mod, key, 'ok', secs)
                return 'ok'
        finally:
            if slot is not None:
                self.slots.release(slot, os.getpid())
            for ext in ('.olean', '.ilean', '.log'):
                (self.tmp / f'{mod}{ext}').unlink(missing_ok=True)
            with self.cv:
                self.busy.pop(mod, None)
                self.cv.notify_all()

    def loop(self, log):
        while not self.closing.is_set():
            try:
                job = self.next()
                if not job:
                    with self.cv:
                        self.cv.wait(3)
                    continue
                r = self.work(*job)
                if r != 'adopted':
                    log(f'build {job[0]} [{job[1]}] {r}')
                self.hub.ok('预编译')
            except Exception as e:
                log(f'build: {e!r}')
                self.hub.ok('预编译', e)
                self.closing.wait(10)

    def state(self):
        if not self.lock.acquire(timeout=1):
            return self.last  # the window must open whatever the builder is doing
        try:
            todo = [m for m, _ in self.order if m in self.tree and not self.valid(m)]
            bad = [m for m in todo if self.failed(m)]
            self.last = dict(live=sum(1 for r in self.mods.values() if r['state'] == 'ok'), want=len(self.order), todo=len(todo) - len(bad),
                        rev=(self.rev or '')[:9], busy=[dict(mod=m, tier=b['tier'], secs=self.hub.clock() - b['at']) for m, b in self.busy.items()],
                        failed=[dict(mod=m, err=re.sub(r'\s+', ' ', self.mods[m]['err'])[:200]) for m in bad[:30]])
            return self.last
        finally:
            self.lock.release()
