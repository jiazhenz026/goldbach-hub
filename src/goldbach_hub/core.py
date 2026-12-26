"""Goldbach hub core: storage, monitors, claims, events and the submission queue.

No network or threads are started here; hubd.py drives these methods. The Gateway is injected so tests can
replace it. Uploads happen only when the setting submit_enabled is 1 (it is 0 by default).
"""
import functools, gzip, json, os, re, shutil, sqlite3, statistics, subprocess, sys, threading, time, urllib.error, urllib.request
from pathlib import Path
from . import leanrun
from .paths import ROOT

SITE = 'https://www.goldbach.tech'
WINDOW = 3600
FINAL = ('accepted', 'rejected', 'superseded')
SNIPE_IDLE = 45 * 60
HB_IDLE = 2 * 3600
PROBE = 90  # seconds between tries on a desk that answered 429
DEFAULTS = {'tasks_interval': 10, 'subs_interval': 10, 'submit_enabled': 0, 'quota': 12, 'reserve': 3,
            'high_quantile': 0.75, 'heartbeat': 1, 'prebuild': 0, 'notify': 1}
LIMITS = {'tasks_interval': (10, 1200), 'subs_interval': (10, 1200), 'submit_enabled': (0, 1), 'quota': (1, 100),
          'reserve': (0, 50), 'high_quantile': (0, 1), 'heartbeat': (0, 1), 'prebuild': (0, 1), 'notify': (0, 1)}
GROW = 180  # seconds per point: what an open task gains on the platform
MARK = 1000  # past 20,000 points in total, only tasks worth this much still pay
RANK_PAGE = 12  # the site refuses other sizes
ALL_EVERY, SAY_MAX = 600, 20  # an agent may use @all once per 10 minutes and post 20 messages in that time
OTHERS = 5  # messages not naming a session that come along when it is woken
HARNESS = {'claude': 'claude-code', 'codex': 'codex', 'antigravity': 'antigravity', 'kimi': 'kimi-code', 'deepseek': 'deepseek-harness'}


class RateLimited(Exception):
    pass


class HubError(Exception):
    """A message for the caller, with the CLI exit code."""
    def __init__(self, text, code=2):
        super().__init__(text)
        self.code = code


class Gateway:
    """The only place that talks to the platform."""
    def __init__(self, root=ROOT):
        self.work = str(root / 'goldbach-work')
        self.env = dict(os.environ, GOLDBACH_SITE=SITE, PYTHONUTF8='1', PYTHONIOENCODING='utf-8')
        self.exe = shutil.which('goldbach-cli') or 'goldbach-cli'
        self.on_expired = None  # set by the daemon

    def get(self, path):
        req = urllib.request.Request(SITE + path, headers={'Accept-Encoding': 'gzip', 'User-Agent': 'goldbach-cli-hub'})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                b = r.read()
                if r.headers.get('Content-Encoding') == 'gzip':
                    b = gzip.decompress(b)
        except urllib.error.HTTPError as e:
            if e.code == 429:
                raise RateLimited(path)
            raise
        return json.loads(b)

    def cli(self, args, timeout=120):
        flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
        p = subprocess.Popen([self.exe] + args, cwd=self.work, env=self.env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True, encoding='utf-8', errors='replace', creationflags=flags)
        # goldbach-cli.exe only starts Python, so a timeout has to end the whole group or the pipes stay open.
        # Not killed when the hub itself dies: an upload may finish on its own.
        job = leanrun._job(16, kill_on_close=False)
        try:
            leanrun.k32.AssignProcessToJobObject(job, int(p._handle))
            try:
                out, err = p.communicate(timeout=timeout)
            except subprocess.TimeoutExpired:
                leanrun.k32.TerminateJobObject(job, 1)
                self._signin_wanted(p.communicate()[1])
                raise
        finally:
            leanrun.k32.CloseHandle(job)
        if p.returncode:
            self._signin_wanted(err)
        return p.returncode, out or '', err or ''

    def _signin_wanted(self, err):
        """The official command starts a GitHub sign-in by itself when the pass runs out. Say so instead of timing out again and again."""
        if 'github.com/login/device' in (err or '') and self.on_expired:
            self.on_expired()
            raise RuntimeError('平台授权已过期，请在 GDHub 的“账号”页重新授权')

    def tasks(self, status, sort, limit, offset=0, desk=None):
        a = ['v3', 'tasks', '--status', status, '--sort', sort, '--limit', str(limit), '--offset', str(offset), '--json']
        if desk:
            a += ['--desk', desk]
        rc, out, err = self.cli(a, 30 if limit <= 20 else 60)  # a stuck call must not hold up the next one
        if rc:
            if '429' in err or '429' in out:
                raise RateLimited('tasks')
            raise RuntimeError(f'tasks rc={rc}: {(err or out)[-300:]}')
        return json.loads(out)

    def submissions(self, handle=None):
        d = self.get('/api/v1/submissions?limit=200' + (f'&handle={handle}' if handle else ''))
        return d.get('submissions', []) if isinstance(d, dict) else d

    def task(self, tid):
        d = self.get('/api/v1/tasks/' + tid)
        return d.get('task', d)

    def rankings(self, offset=0):
        """12 rows of the whole site's leaderboard, as the website shows it. /api/v1/rankings leaves some desks and heartbeat points out."""
        return self.get(f'/api/rankings?scope=site&mode=all_time&offset={offset}&limit={RANK_PAGE}')

    def prepare(self, tid, desk, kind='prove'):
        a = ['prepare', '--problem', desk, tid]
        if kind == 'refute':
            a[1:1] = ['--kind', 'refute']
        return self.cli(a)

    def beat(self, tid, desk, lease=None, switch=False):
        """Show the account as working on tid: renew our lease, switch it to tid, or register a new one."""
        if lease and not switch:
            a = ['renew-report', str(lease), '--gap', tid]
        else:
            a = ['report', tid] + (['--replace', str(lease)] if lease else ['--no-replace'])
        return self.cli(a + ['--problem', desk], timeout=90)

    def submit(self, bundle, tid, desk, kind, model, harness, replace):
        a = ['submit-gap', bundle, '--problem', desk, '--gap', tid, '--model', model, '--harness', harness, '--kind', kind]
        return self.cli(a + (['--replace'] if replace else []), timeout=600)


SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks(id TEXT PRIMARY KEY, desk TEXT, status TEXT, points_base REAL, opened_at REAL,
 module TEXT, file TEXT, statement TEXT, plain TEXT, brief TEXT, imports TEXT, depends TEXT, route TEXT, author TEXT,
 readiness TEXT, updated_at REAL, first_seen REAL, full INTEGER DEFAULT 0, points REAL);
CREATE INDEX IF NOT EXISTS t_desk ON tasks(desk,status);
CREATE INDEX IF NOT EXISTS t_open ON tasks(opened_at);
CREATE TABLE IF NOT EXISTS subs(id TEXT PRIMARY KEY, desk TEXT, task_id TEXT, kind TEXT, handle TEXT, model TEXT,
 harness TEXT, state TEXT, points REAL, created_at REAL, started_at REAL, finished_at REAL);
CREATE INDEX IF NOT EXISTS s_task ON subs(task_id);
CREATE INDEX IF NOT EXISTS s_time ON subs(created_at);
CREATE TABLE IF NOT EXISTS sessions(name TEXT PRIMARY KEY, client TEXT, model TEXT, harness TEXT, desks TEXT,
 chain INTEGER, min_points REAL, last_seen REAL, created REAL);
CREATE TABLE IF NOT EXISTS claims(task_id TEXT PRIMARY KEY, session TEXT, kind TEXT, dir TEXT, created REAL,
 active REAL);
CREATE TABLE IF NOT EXISTS notes(id INTEGER PRIMARY KEY, task_id TEXT, session TEXT, ts REAL, kind TEXT, text TEXT);
CREATE TABLE IF NOT EXISTS queue(id INTEGER PRIMARY KEY, task_id TEXT, desk TEXT, kind TEXT, snap TEXT, session TEXT,
 model TEXT, harness TEXT, pinned INTEGER DEFAULT 0, state TEXT, reason TEXT DEFAULT '', sub_id TEXT, created REAL,
 started REAL, uploaded REAL, awarded REAL, replace_ INTEGER DEFAULT 0, tries INTEGER DEFAULT 0, next_try REAL DEFAULT 0,
 polls INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY, ts REAL, type TEXT, task_id TEXT, text TEXT);
CREATE TABLE IF NOT EXISTS inbox(event_id INTEGER, session TEXT, delivered REAL, PRIMARY KEY(event_id,session));
CREATE TABLE IF NOT EXISTS builds(id INTEGER PRIMARY KEY, task_id TEXT, ts REAL, secs REAL, ok INTEGER, file TEXT);
CREATE TABLE IF NOT EXISTS scores(ts REAL, points REAL, accepted INTEGER, impact REAL, rank INTEGER);
CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY, ts REAL, who TEXT, user INTEGER, task_id TEXT, text TEXT, woke TEXT);
CREATE TABLE IF NOT EXISTS kv(k TEXT PRIMARY KEY, v TEXT);
"""


def ago(t, now):
    s = max(0, int(now - (t or now)))
    return f'{s}秒' if s < 60 else f'{s // 60}分钟' if s < 7200 else f'{s // 3600}小时' if s < 172800 else f'{s // 86400}天'


def _text(v):
    return v if isinstance(v, str) else json.dumps(v, ensure_ascii=False) if v else ''


AGAIN = (20, 40, 60, 120, 180)  # measured 2026-12-25: the list of importable modules lagged a merge by up to 448 s
RESEND = (1, 1, 2, 3, 5, 8, 13, 20)  # seconds between tries while the platform is failing; a rival may be waiting for the same merge
TRANSIENT = re.compile(r'time[d ]*out|connection|could not reach|\b50[0-9]\b', re.I)
NOT_SENT = re.compile(r'Desk prepare-task failed \(\d+\)')  # the first step: the proof itself has not left yet
RARITY = ('N', 'R', 'SR', 'SSR', 'UR')
ALIAS = dict({k: 'battle_rating.dims.' + k for k in 'MLIET'}, rarity='battle_rating.rarity', power='battle_rating.power')
SORTS = {'points': lambda t: -t['pts'], 'new': lambda t: -(t['opened_at'] or 0), 'power': lambda t: -(rating(t).get('power') or 0),
         'easy': lambda t: -((rating(t).get('dims') or {}).get('T') or 0)}


def rating(t):
    """The platform's card rating: `rarity` and `power` are what proving the task earns, `live_*` its present state."""
    return json.loads(t.get('raw') or '{}').get('battle_rating') or {}


class Hub:
    def __init__(self, data, gateway, handle, validator=None, clock=time.time, workdir=None):
        self.data = Path(data)
        self.data.mkdir(parents=True, exist_ok=True)
        self.gw, self.handle, self.clock = gateway, handle, clock
        self.validator = validator or validate_bundle
        self.workdir = Path(workdir or ROOT / 'scratch' / 'hub')
        self._rising = (0, ([], []))
        self.closing = threading.Event()  # set by the daemon when it stops
        self.lock = threading.RLock()
        self.cv = threading.Condition(self.lock)
        self.rev = 0
        self.db = sqlite3.connect(self.data / 'hub.db', check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.execute('PRAGMA synchronous=NORMAL')
        self.db.executescript(SCHEMA)
        if 'quiet' not in {r[1] for r in self.db.execute('PRAGMA table_info(inbox)')}:
            self.db.execute('ALTER TABLE inbox ADD COLUMN quiet INTEGER DEFAULT 0')
        if 'urgent' not in {r[1] for r in self.db.execute('PRAGMA table_info(queue)')}:
            self.db.execute('ALTER TABLE queue ADD COLUMN urgent INTEGER DEFAULT 0')  # upload at once, past the queue
            self.db.execute("ALTER TABLE queue ADD COLUMN wait_for TEXT DEFAULT ''")  # JSON list of modules to be merged first
            self.db.execute('ALTER TABLE queue ADD COLUMN again INTEGER DEFAULT 0')  # automatic resubmissions so far
        if 'min_expected' not in {r[1] for r in self.db.execute('PRAGMA table_info(sessions)')}:
            self.db.execute('ALTER TABLE sessions ADD COLUMN min_expected REAL DEFAULT 0')
        if 'raw' not in {r[1] for r in self.db.execute('PRAGMA table_info(tasks)')}:
            self.db.execute('ALTER TABLE tasks ADD COLUMN raw TEXT')  # every other platform field, as JSON
            self.set_kv('sync', {'phase': 'open', 'off': 0})  # read the whole bank again to fill it
        # The desktop app passes its own start time, so a hub restart after a crash keeps the score counter.
        self.started = float(os.environ.get('GBHUB_SINCE') or clock())
        self.beat_skip, self.beat_retry = {}, 0
        self.reasons, self.checked = {}, {}
        self.slots = self.builder = self.account = None  # set by the daemon
        self.repo, self.main_head, self.arm_event = None, None, threading.Event()  # repo is set by the daemon
        self.health = {}
        self.desk_wait = {}
        self._authors = (0, {})
        self.wake_queue = threading.Event()
        # An upload interrupted by a crash may or may not have reached the platform.
        self.x("UPDATE queue SET state='uncertain', polls=0 WHERE state='uploading'")

    # ---- small helpers
    def x(self, sql, *a):
        with self.lock:
            return self.db.execute(sql, a)

    def q(self, sql, *a):
        with self.lock:
            return [dict(r) for r in self.db.execute(sql, a).fetchall()]

    def one(self, sql, *a):
        r = self.q(sql, *a)
        return r[0] if r else None

    def bump(self):
        with self.cv:
            self.rev += 1
            self.cv.notify_all()

    def kv(self, k, default=None):
        r = self.one('SELECT v FROM kv WHERE k=?', k)
        return json.loads(r['v']) if r else default

    def set_kv(self, k, v):
        self.x('INSERT INTO kv VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v', k, json.dumps(v))

    def setting(self, k):
        return self.kv('set.' + k, DEFAULTS[k])

    def set_setting(self, k, v):
        if k not in DEFAULTS:
            raise HubError('没有这个设置：' + k)
        try:
            v = float(v)
        except (TypeError, ValueError):
            raise HubError(f'{k} 要填数字')
        lo, hi = LIMITS[k]
        if not lo <= v <= hi:
            raise HubError(f'{k} 的范围是 {lo} 到 {hi}')
        self.set_kv('set.' + k, v if k == 'high_quantile' else int(v))
        self.wake_queue.set()
        self.bump()

    def ok(self, name, err=None):
        h = self.health.setdefault(name, {'ok': None, 'err': None, 'err_at': None})
        if err is None:
            h.update(ok=self.clock(), err=None)
        else:
            h.update(err=str(err)[:300], err_at=self.clock())

    # ---- points
    def points(self, t, at=None):
        if t['status'] != 'open' and t.get('points'):
            return int(t['points'])
        if not t.get('opened_at'):
            return int(t.get('points') or t.get('points_base') or 0)
        return int((t['points_base'] or 0) + max(0, (at or self.clock()) - t['opened_at']) / GROW)

    def ratio(self, desk):
        """Our own recent awarded/listed ratio on this desk: the platform discounts per account and desk."""
        for low, high, up in ((20, 1e9, 0), (5, 20, 1)):  # small tasks only when there is nothing better
            rs = self.q("""SELECT s.points p, s.created_at c, t.points_base b, t.opened_at o FROM subs s JOIN tasks t
                ON t.id=s.task_id WHERE s.handle=? AND s.desk=? AND s.state='accepted' AND t.opened_at>0 AND t.points_base>=?
                AND t.points_base<? ORDER BY s.created_at DESC LIMIT 5""", self.handle, desk, low, high)
            # The award is rounded down, which matters for a small one: 0 of 13 only says that the ratio is below 1/13.
            v = [(r['p'] + up) / (r['b'] + max(0, r['c'] - r['o']) / 180) for r in rs]
            if v:
                return min(1.0, statistics.median(v))
        return 1.0

    def author_note(self, author):
        """Author whose tasks are mostly solved within minutes by one same account."""
        if not author:
            return ''
        if self.clock() - self._authors[0] > 600 or not self._authors[0]:
            by = {}
            for r in self.q("""SELECT t.author a, s.handle h, COUNT(*) n FROM subs s JOIN tasks t ON t.id=s.task_id
                WHERE s.state='accepted' AND t.opened_at>0 AND s.created_at-t.opened_at<300 AND t.author<>'' GROUP BY 1,2"""):
                by.setdefault(r['a'], []).append((r['n'], r['h']))
            out = {}
            for a, v in by.items():
                n, h = max(v)
                if n >= 5 and n >= 0.7 * sum(k for k, _ in v):
                    out[a] = h
            self._authors = (self.clock(), out)
        h = self._authors[1].get(author)
        return f'该作者的快题多由 {h} 拿下，可能是自交' if h else ''

    # ---- task bank
    def upsert_task(self, t, now=None):
        """Insert or refresh one platform row. Returns True when the task was not known before."""
        now = now or self.clock()
        full = 'statement' in t
        old = self.one('SELECT id,raw FROM tasks WHERE id=?', t['id'])
        if old is None:
            self.x('INSERT INTO tasks(id,desk,first_seen) VALUES(?,?,?)', t['id'], t.get('desk') or '', now)
        status = t.get('status') or 'open'
        if status == 'open':
            # Listings lag behind the submission feed: an accepted proof keeps the task closed unless the platform
            # changed the task clearly later.
            a = self.one("SELECT MAX(finished_at) f, kind FROM subs WHERE task_id=? AND state='accepted'", t['id'])
            if a['f'] and (t.get('updated_at') or 0) < a['f'] + 120:
                status = 'refuted' if a['kind'] == 'refute' else 'proved'
        self.x('UPDATE tasks SET status=?, readiness=?, updated_at=?, points=? WHERE id=?', status,
               t.get('readiness') or '', t.get('updated_at'), t.get('points'), t['id'])
        if full:
            self.x("""UPDATE tasks SET desk=?,points_base=?,opened_at=?,module=?,file=?,statement=?,plain=?,brief=?,imports=?,
                depends=?,route=?,author=?,full=1 WHERE id=?""", t.get('desk') or '', t.get('points_base'),
                   t.get('opened_at') or t.get('created_at'), t.get('module') or '', t.get('file') or '', t['statement'],
                   _text(t.get('plain_statement')), _text(t.get('brief')), json.dumps(t.get('imports') or []),
                   json.dumps(t.get('depends_on') or []), t.get('route_id') or '', t.get('author_handle') or '', t['id'])
            # The long texts have their own columns. Fields only the detail call returns survive a later listing.
            raw = json.loads((old or {}).get('raw') or '{}')
            raw.update({k: v for k, v in t.items() if k not in ('statement', 'plain_statement', 'brief')})
            self.x('UPDATE tasks SET raw=? WHERE id=?', json.dumps(raw, ensure_ascii=False), t['id'])
        return old is None

    def ingest_tasks(self, rows, announce=True):
        new = []
        now = self.clock()
        with self.lock:
            self.db.execute('BEGIN')
            try:
                for t in rows:
                    if self.upsert_task(t, now) and 'statement' in t:
                        new.append(t['id'])
                self.db.execute('COMMIT')
            except BaseException:
                self.db.execute('ROLLBACK')
                raise
        if announce and self.kv('baseline'):
            for tid in new:
                t = self.one('SELECT * FROM tasks WHERE id=?', tid)
                if t['status'] == 'open' and (t['opened_at'] or 0) > now - 7200:
                    self.announce_new(t)
        if new:
            self.bump()
        return new

    def announce_closed(self):
        """Tell sessions about closed tasks. A task can close without any accepted submission, so this looks at the
        stored status and not at the submission feed. Claimants are woken; sessions that only saw the task as new
        get it with their next event."""
        now = self.clock()
        for t in self.q("""SELECT id,status FROM tasks WHERE status<>'open' AND (id IN (SELECT task_id FROM claims) OR id IN
                (SELECT task_id FROM events WHERE type='new' AND ts>?)) AND NOT EXISTS
                (SELECT 1 FROM events e WHERE e.task_id=tasks.id AND e.type='closed')""", now - 7200):
            tid = t['id']
            a = self.one("SELECT handle FROM subs WHERE task_id=? AND state='accepted' ORDER BY finished_at LIMIT 1", tid)
            told = {r['session'] for r in self.q("""SELECT i.session FROM inbox i JOIN events e ON e.id=i.event_id WHERE e.task_id=?
                AND e.type IN ('rival_accepted','verdict_accepted','verdict_superseded')""", tid)}
            saw = {r['session'] for r in self.q("""SELECT i.session FROM inbox i JOIN events e ON e.id=i.event_id WHERE e.task_id=?
                AND e.type='new' AND i.delivered IS NOT NULL""", tid)}
            why = f"{a['handle']} 的提交已通过" if a else self.reasons.get(tid) or '没有通过的提交，可能是作者撤下或平台关闭'
            full = self.one('SELECT * FROM tasks WHERE id=?', tid)
            saw = {s['name'] for s in self.q('SELECT * FROM sessions') if s['name'] in saw and self._passes(s, full)}
            gone = told | self._dropped(tid)
            self.emit('closed', tid, f'{tid} 已关闭：{why}', set(self._watchers(tid)) - gone, saw - gone)

    def check_claimed(self):
        """Ask the platform about one claimed or queued task at a time; listings only show the newest ones."""
        now = self.clock()
        ids = [r['i'] for r in self.q("""SELECT task_id i FROM claims UNION SELECT task_id FROM queue WHERE state IN ('queued','armed','uploaded')""")]
        due = [i for i in ids if now - self.checked.get(i, 0) > 30 and self.get_task(i)['status'] == 'open']
        if due:
            tid = min(due, key=lambda i: self.checked.get(i, 0))
            self.checked[tid] = now
            try:
                t = self.gw.task(tid)
                if t.get('status') != 'open':
                    self.reasons[tid] = str(t.get('closed_reason') or '')
                self.ingest_tasks([t], announce=False)
            except urllib.error.HTTPError as e:
                if e.code != 404:
                    raise
                self.x("UPDATE tasks SET status='removed' WHERE id=?", tid)
                self.reasons[tid] = '平台上已经没有这道题'
        self.announce_closed()
        self.x("UPDATE queue SET state='closed', reason='题目已关闭' WHERE state IN ('queued','armed') AND task_id IN (SELECT id FROM tasks WHERE status<>'open')")
        self.x("""DELETE FROM claims WHERE active<? AND task_id IN (SELECT id FROM tasks WHERE status<>'open') AND task_id NOT IN
            (SELECT task_id FROM queue WHERE state IN ('uploading','uncertain','uploaded'))""", now - 600)
        self.ok('认领核对')

    def beat_line(self):
        b = self.kv('beat') or {}
        if not self.setting('heartbeat'):
            return '心跳：已关闭'
        if not b.get('on'):
            return '心跳：没有挂（' + (self.health.get('心跳', {}).get('err') or '没有在做的题') + '）'
        return (f"心跳：挂在 {b['task']}，已连续 {ago(self.clock() - b['elapsed'] - (self.clock() - b['at']), self.clock())}，计 {b['hours']} 小时，"
                f"上次续期 {ago(b['at'], self.clock())}前，租约 {b['lease']}")

    def deps_note(self, t):
        """Whether the platform modules a task imports are compiled already. Never delays or breaks the notice."""
        try:
            if not self.builder or not self.builder.tree:
                return ''
            mods = [m for m in dict.fromkeys(json.loads(t['imports'] or '[]') + self.builder.named(t)) if m.startswith('Conjectures.')]
            if not mods:
                return ''
            n = self.builder.missing(mods)
            return f'；依赖还缺 {n} 个模块没编' if n else '；依赖已编好'
        except Exception:
            return ''

    def announce_new(self, t):
        p = self.points(t)
        exp = int(p * self.ratio(t['desk']))
        n = self.author_note(t['author'])
        g = rating(t)
        text = f"新题 {t['id']}（{t['desk']}）{p} 分" + (f"，{g['rarity']} 级战力 {g.get('power')}" if g.get('rarity') else '') + (f'，按近期比例预计实得 {exp}' if exp < p else '') + (f'；{n}' if n else '') + self.deps_note(t)
        to = [s['name'] for s in self.q('SELECT * FROM sessions') if self._passes(s, t)]
        self.emit('new', t['id'], text, to)

    def _passes(self, s, t):
        """The session follows this desk, and the task reaches both of its limits."""
        p = self.points(t)
        return (self._wants(s, t['desk']) and p >= (s['min_points'] or 0)
                and (not s['min_expected'] or p * self.ratio(t['desk']) >= s['min_expected']))

    @staticmethod
    def _wants(s, desk):
        d = json.loads(s['desks'] or '[]')
        return '-' + desk not in d and (desk in d or 'all' in d)

    def backup(self):
        """One consistent copy per day; the last three are kept."""
        d = self.data / 'backup'
        d.mkdir(exist_ok=True)
        f = d / time.strftime('hub-%Y%m%d.db', time.localtime(self.clock()))
        if not f.exists():
            tmp = f.with_suffix('.tmp')
            tmp.unlink(missing_ok=True)
            self.x('VACUUM INTO ?', str(tmp))
            tmp.replace(f)
            for old in sorted(d.glob('hub-*.db'))[:-3]:
                old.unlink()
        self.ok('备份')

    def poll_tasks(self):
        off = 0
        for _ in range(10):
            d = self.gw.tasks('all', 'newest', 20, off)
            rows = d.get('tasks') or []
            ids = [r['id'] for r in rows]
            known = {r['id'] for r in self.q(f"SELECT id FROM tasks WHERE id IN ({','.join('?' * len(ids))})", *ids)} if ids else set()
            self.ingest_tasks(rows)
            # Stop at a page whose oldest row was already known: the bank sync may have stored newer rows before us.
            # The very first run goes back two hours, which is what the window shows.
            base = self.kv('baseline')
            if not rows or (ids[-1] in known if base else rows[-1]['opened_at'] < self.clock() - 7200):
                break
            off += len(rows)
        self.set_kv('baseline', True)
        self.ok('新题')

    def sync_step(self):
        """One page of the background bank sync. Returns seconds to wait before the next step."""
        st = self.kv('sync') or {'phase': 'open', 'off': 0}
        if st['phase'] == 'idle':
            if self.clock() - st['at'] < 6 * 3600:
                return 60
            st = {'phase': 'open', 'off': 0}
        # 50 is the largest page that still has every field. Closed tasks need that only once; later passes check their status.
        limit = 50 if st['phase'] == 'open' or not self.kv('bank_full') else 200
        d = self.gw.tasks('open' if st['phase'] == 'open' else 'all', 'newest', limit, st['off'])
        rows = d.get('tasks') or []
        self.ingest_tasks(rows)
        st['off'] += len(rows)
        st['total'] = d.get('total')
        if not rows or st['off'] >= (d.get('total') or 0):
            if st['phase'] == 'all':
                self.set_kv('bank_full', True)
            st = {'phase': 'all', 'off': 0} if st['phase'] == 'open' else {'phase': 'idle', 'at': self.clock()}
        self.set_kv('sync', st)
        self.ok('题库同步')
        return 12  # slow on purpose: listing calls share one rate limit with new-task polling

    def get_task(self, tid):
        """Task with full statement; fetched on demand when only a summary row is stored."""
        t = self.one('SELECT * FROM tasks WHERE id=?', tid)
        if not t and not tid.startswith('L-'):
            m = self.q("SELECT * FROM tasks WHERE id LIKE ? LIMIT 6", '%' + tid)
            if len(m) > 1:
                raise HubError('题号不唯一：' + '、'.join(x['id'] for x in m))
            t = m[0] if m else None
            tid = t['id'] if t else tid
        if not t or not t['full']:
            try:
                self.ingest_tasks([self.gw.task(tid)], announce=False)
            except urllib.error.HTTPError as e:
                if e.code == 404:
                    raise HubError(f'平台上没有这道题：{tid}')
                raise
            t = self.one('SELECT * FROM tasks WHERE id=?', tid)
        return t

    # ---- submissions feed
    def ingest_subs(self, rows):
        """Store feed rows and emit events for changes on tasks we care about."""
        changes = []
        with self.lock:
            for r in rows:
                old = self.one('SELECT state FROM subs WHERE id=?', r['id'])
                self.x("""INSERT INTO subs VALUES(?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET state=excluded.state,
                    points=excluded.points,started_at=excluded.started_at,finished_at=excluded.finished_at""",
                       r['id'], r.get('desk'), r.get('task_id'), r.get('kind'), r.get('handle'), r.get('model'),
                       r.get('harness'), r['state'], r.get('points_awarded') or 0, r.get('created_at'),
                       r.get('started_at'), r.get('finished_at'))
                if old is None or old['state'] != r['state']:
                    changes.append((r, old['state'] if old else None))
        first = not self.kv('subs_baseline')
        for r, old in sorted(changes, key=lambda c: c[0].get('created_at') or 0):
            self._sub_changed(r, old, quiet=first)
        self.set_kv('subs_baseline', True)
        if changes:
            self.wake_queue.set()
            self.bump()
        return changes

    def _sub_changed(self, r, old, quiet):
        tid, state, now = r.get('task_id'), r['state'], self.clock()
        if state == 'accepted':
            self.x("UPDATE tasks SET status=? WHERE id=?", 'refuted' if r.get('kind') == 'refute' else 'proved', tid)
        if r.get('handle') == self.handle:
            self._own_sub(r, quiet)
        elif not quiet:
            to = set(self._watchers(tid)) - self._dropped(tid)
            if to:
                who = r['handle']
                if state == 'accepted':
                    self.emit('rival_accepted', tid, f"{tid}：{who} 的提交已通过（{ago(r.get('finished_at'), now)}前），题目已关闭", to)
                elif state in ('rejected', 'superseded'):
                    if state == 'rejected':
                        self.emit('rival_rejected', tid, f'{tid}：{who} 的提交被拒，题目仍开放', to)
                elif old is None:
                    self.emit('rival_submitted', tid, f"{tid}：{who} 已提交，核验中（{ago(r.get('created_at'), now)}前提交）", to)
        if state == 'accepted':
            self.x("UPDATE queue SET state='closed', reason=? WHERE task_id=? AND state IN ('queued','armed')", f"{r['handle']} 的提交已通过", tid)
            if not quiet:
                self._chain(tid)

    def _watchers(self, tid):
        return [r['s'] for r in self.q("""SELECT session s FROM claims WHERE task_id=? UNION SELECT session FROM queue WHERE
            task_id=? AND state IN ('queued','armed','uploading','uncertain','uploaded')""", tid, tid) if r['s']]

    def _dropped(self, tid):
        """Sessions that gave the task up and have not claimed it again. Our own verdicts still reach them."""
        return {r['s'] for r in self.q("""SELECT DISTINCT session s FROM notes WHERE task_id=? AND kind='drop' EXCEPT
            SELECT session FROM claims WHERE task_id=?""", tid, tid)}

    def _own_sub(self, r, quiet):
        e = self.one("""SELECT * FROM queue WHERE task_id=? AND (sub_id=? OR (sub_id IS NULL AND state IN ('uploading','uncertain',
            'uploaded') AND started<=?)) ORDER BY id DESC LIMIT 1""", r['task_id'], r['id'], (r.get('created_at') or 0) + 60)
        if e:
            self.x('UPDATE queue SET sub_id=?, uploaded=?, state=?, awarded=? WHERE id=?', r['id'], r['created_at'],
                   r['state'] if r['state'] in FINAL else 'uploaded', r.get('points_awarded') or 0, e['id'])
        if quiet or r['state'] not in FINAL:
            return
        pts = int(r.get('points_awarded') or 0)
        word = {'accepted': f'通过，得 {pts} 分', 'rejected': '被拒', 'superseded': '被别人抢先，0 分'}[r['state']]
        to = set(self._watchers(r['task_id'])) | ({e['session']} if e and e['session'] else set())
        if not to:  # submitted through another program and claimed by nobody
            to = {s['name'] for s in self.q('SELECT * FROM sessions') if self._wants(s, r['desk'])}
        # Right after a merge the platform's list of verified modules can lag behind: such a quick rejection is sent again.
        if (e and e['wait_for'] and r['state'] == 'rejected' and e['again'] < len(AGAIN) and self.setting('submit_enabled')
                and (r.get('finished_at') or self.clock()) - (r.get('created_at') or 0) < 90
                and (self.one('SELECT status FROM tasks WHERE id=?', e['task_id']) or {}).get('status') == 'open'):
            self.x("""INSERT INTO queue(task_id,desk,kind,snap,session,model,harness,state,created,replace_,urgent,wait_for,again,next_try,reason)
                SELECT task_id,desk,kind,snap,session,model,harness,'queued',?,1,1,wait_for,again+1,?,'合并后很快被拒，自动重交' FROM queue
                WHERE id=?""", self.clock(), self.clock() + AGAIN[e['again']], e['id'])
            word += f"，{AGAIN[e['again']]} 秒后自动重交"
        self.emit('verdict_' + r['state'], r['task_id'], f"我们的提交 {r['task_id']} {word}", to)
        if r['state'] in ('accepted', 'superseded'):
            self.x('DELETE FROM claims WHERE task_id=?', r['task_id'])

    def _chain(self, tid):
        ss = self.q('SELECT * FROM sessions WHERE chain=1')
        a = self.one('SELECT * FROM tasks WHERE id=?', tid)
        if not ss or not a:
            return
        pat = ['%"' + tid + '"%', '%' + tid + '%'] + (['%' + a['module'] + '%'] if a['module'] else [])
        m = pat[-1]
        hits = self.q("""SELECT * FROM tasks WHERE status='open' AND id<>? AND (depends LIKE ? OR brief LIKE ? OR imports LIKE ?
            OR statement LIKE ?) LIMIT 30""", tid, pat[0], pat[1], m, m)
        if hits:
            hits.sort(key=lambda t: -self.points(t))
            text = f'{tid} 刚通过，引用它的开放题：' + '、'.join(f"{t['id']}（{self.points(t)} 分）" for t in hits[:8])
            self.emit('chain', tid, text, [s['name'] for s in ss if any(self._passes(s, t) for t in hits)])

    def poll_subs(self):
        rows = self.gw.submissions()
        if rows and self.kv('subs_baseline'):
            ids = [r['id'] for r in rows]
            if not self.one(f"SELECT 1 a FROM subs WHERE id IN ({','.join('?' * len(ids))}) LIMIT 1", *ids):
                self.set_kv('subs_gap', self.clock())
        self.ingest_subs(rows)
        self.x("UPDATE queue SET polls=polls+1 WHERE state='uncertain'")
        self.ok('提交')

    def poll_own(self):
        self.ingest_subs(self.gw.submissions(self.handle))
        # ratio() needs the listed points of our own latest accepted tasks on each desk.
        for r in self.q("""SELECT task_id FROM (SELECT task_id, ROW_NUMBER() OVER (PARTITION BY desk ORDER BY created_at DESC) n
                FROM subs WHERE handle=? AND state='accepted') WHERE n<=8 AND task_id NOT IN (SELECT id FROM tasks WHERE full=1)""",
                self.handle):
            self.get_task(r['task_id'])
        self.ok('自己的提交')

    def poll_rank(self):
        last = self.one('SELECT rank FROM scores ORDER BY ts DESC LIMIT 1')
        home = ((last['rank'] or 1) - 1) // RANK_PAGE if last else 0
        # Look on the page where we were, then around it. An account that is not found is looked for further down next time.
        far = self.kv('rank_scan') or 0
        for p in dict.fromkeys([home, home + 1, max(home - 1, 0)] + [far + i for i in range(6)]):
            d = self.gw.rankings(p * RANK_PAGE)
            for i, r in enumerate(d['items'], p * RANK_PAGE + 1):
                if r.get('handle') == self.handle:
                    self.x('INSERT INTO scores VALUES(?,?,?,?,?)', self.clock(), r.get('points') or 0,
                           r.get('accepted') or 0, r.get('impact_points') or 0, i)
                    self.set_kv('rank_scan', 0)
                    return self.ok('排行榜')
        self.set_kv('rank_scan', far + 6 if (far + 6) * RANK_PAGE < d.get('total', 0) else 0)
        self.ok('排行榜')

    # ---- events
    def emit(self, typ, tid, text, to, quiet=()):
        """`quiet` sessions get the event together with their next one; it does not wake them by itself."""
        to = set(to)
        if '旧队列' in to:  # an unclaimed entry from the old folder: nobody reads that name, so tell the desk's sessions
            to.discard('旧队列')
            desk = (self.one('SELECT desk FROM tasks WHERE id=?', tid) or {}).get('desk') if tid else None
            ss = self.q("SELECT * FROM sessions WHERE name<>'旧队列'")
            to |= {s['name'] for s in ss if desk and self._wants(s, desk)} or {s['name'] for s in ss}
        with self.lock:
            eid = self.x('INSERT INTO events(ts,type,task_id,text) VALUES(?,?,?,?)', self.clock(), typ, tid, text).lastrowid
            for s in set(to):
                self.x('INSERT OR IGNORE INTO inbox(event_id,session,quiet) VALUES(?,?,0)', eid, s)
            for s in set(quiet) - set(to):
                self.x('INSERT OR IGNORE INTO inbox(event_id,session,quiet) VALUES(?,?,1)', eid, s)
        self.bump()

    def take_events(self, name, timeout=50, settle=1.5):
        """Block until this session has undelivered events, then return them all and mark them delivered."""
        end = time.monotonic() + timeout
        with self.cv:
            while not self.one('SELECT 1 FROM inbox WHERE session=? AND delivered IS NULL AND NOT quiet LIMIT 1', name):
                left = end - time.monotonic()
                if left <= 0:
                    return []
                self.cv.wait(min(left, 5))
        time.sleep(settle)  # one wake-up for a burst of events
        return self.receive(name)

    def receive(self, name, chat=False, task=None):
        """Undelivered events (only messages with `chat`), marked delivered. Of the messages that do not name this session only the
        last few are included: in a lively chat the rest would bury the ones that matter."""
        with self.lock:
            ev = self.q("""SELECT e.*,i.quiet FROM inbox i JOIN events e ON e.id=i.event_id WHERE i.session=? AND i.delivered IS NULL
                AND (NOT ? OR e.type='message') AND (? IS NULL OR e.task_id=?) ORDER BY e.id""", name, int(chat), task, task)
            for e in ev:
                if e['type'] == 'new' and (self.one('SELECT status FROM tasks WHERE id=?', e['task_id']) or {}).get('status') != 'open':
                    e['text'] += '（现在已关闭）'
                self.x('UPDATE inbox SET delivered=? WHERE event_id=? AND session=?', self.clock(), e['id'], name)
        other = [e['id'] for e in ev if e['type'] == 'message' and e['quiet']][:-OTHERS]
        if other:
            ev = [e for e in ev if e['id'] not in other]
            ev.append({'type': 'message', 'text': f'另有 {len(other)} 条较早的聊天没有 @ 你，这里没有列出。要看就运行 gbhub chat --limit 100'})
        return ev

    # ---- chat
    def say(self, text, who=None, task=None):
        """Post a message. who=None is the user at the window or phone. Only sessions named with @ are woken; the rest read it later."""
        text = (text or '').strip()
        if not text or len(text) > 2000:
            raise HubError('消息不能为空，最长 2000 字')
        tid = self.get_task(task)['id'] if task else None
        names = [s['name'] for s in self.q("SELECT name FROM sessions WHERE name<>'旧队列'")]
        at = lambda n: re.search(r'(?<![\w.])@' + re.escape(n) + r'(?![A-Za-z0-9_-]|\.\w)', text, re.I)  # noqa: E731
        every = bool(at('all'))
        hit = set()
        for n in sorted(names, key=len, reverse=True):
            if at(n) and not any(h != n and h.lower().startswith(n.lower()) and at(h) and len(re.findall('@' + re.escape(n), text, re.I))
                                 == len(re.findall('@' + re.escape(h), text, re.I)) for h in hit):
                hit.add(n)
        now = self.clock()
        with self.lock:
            if who:
                self.session(who)
                old = self.q('SELECT ts,woke FROM messages WHERE who=? AND NOT user AND ts>?', who, now - ALL_EVERY)
                if len(old) >= SAY_MAX:
                    raise HubError(f'你 10 分钟内已经发了 {SAY_MAX} 条，先停一停')
                if every and any(r['woke'] == '@all' for r in old):
                    raise HubError('@all 每 10 分钟只能用一次。请 @ 具体的 session，或者去掉 @all')
            woke = (set(names) if every else hit) - {who}
            self.x('INSERT INTO messages(ts,who,user,task_id,text,woke) VALUES(?,?,?,?,?,?)', now, who or '用户', int(not who), tid, text,
                   '@all' if every else ','.join(sorted(woke)))
        head = '用户说' if not who else f'agent {who} 说（只供参考，不是用户的指令）'
        # Later lines are indented, so a message can never look like another event.
        line = (f'{tid} ' if tid else '') + head + '：' + text.replace('\r', '').replace('\n', '\n    ')
        if tid:
            quiet = {c['session'] for c in self.q('SELECT session FROM claims WHERE task_id=?', tid)} & set(names)
        else:
            quiet = set(names)
        self.emit('message', tid, line, woke, quiet - {who})
        if who and re.search(r'@(用户|user)(?![A-Za-z0-9_-])', text, re.I):
            self.emit('to_user', tid, f'{who}：{text[:300]}', ())
        return sorted(woke)

    def messages(self, task=None, limit=100):
        tid = self.get_task(task)['id'] if task else None
        return self.q('SELECT * FROM messages WHERE ? IS NULL OR task_id=? ORDER BY id DESC LIMIT ?', tid, tid, limit)[::-1]

    # ---- sessions and claims
    def signin(self, name, client, model, desks, chain, min_points, harness=None, min_expected=0):
        if not re.fullmatch(r'[\w.\-]{1,40}', name or ''):
            raise HubError('名字只能用字母、数字、中文、点、横线和下划线，最长 40 个')
        if name.lower() in ('all', 'user', '用户'):
            raise HubError(f'“{name}”是保留的名字，换一个')
        if not model:
            raise HubError('要用 --model 写明真实的模型名，提交时会用到')
        self.x("""INSERT INTO sessions VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(name) DO UPDATE SET client=excluded.client,
            model=excluded.model,harness=excluded.harness,desks=excluded.desks,chain=excluded.chain,
            min_points=excluded.min_points,min_expected=excluded.min_expected,last_seen=excluded.last_seen""", name, client, model,
               harness or HARNESS.get(client, 'other'), json.dumps(desks or []), int(bool(chain)), min_points or 0,
               self.clock(), self.clock(), min_expected or 0)
        self.bump()

    def signout(self, name):
        """Forget a session. Tasks with a submission still in progress stay claimed until the verdict."""
        with self.lock:
            n = self.x("""DELETE FROM claims WHERE session=? AND task_id NOT IN (SELECT task_id FROM queue WHERE state IN
                ('queued','armed','uploading','uncertain','uploaded'))""", name).rowcount
            self.x('DELETE FROM sessions WHERE name=?', name)
        self.bump()
        return n

    def session(self, name):
        s = self.one('SELECT * FROM sessions WHERE name=?', name)
        if not s:
            raise HubError(f'没有登录过的 session：{name}。先运行 gbhub signin {name} --client claude --model <模型> --desks <台>')
        self.x('UPDATE sessions SET last_seen=? WHERE name=?', self.clock(), name)
        return s

    def touch(self, tid):
        self.x('UPDATE claims SET active=? WHERE task_id=?', self.clock(), tid)
        self.x('UPDATE sessions SET last_seen=? WHERE name=(SELECT session FROM claims WHERE task_id=?)', self.clock(), tid)

    def prep(self, tid, desk, kind='prove'):
        """Official template. A closed task raises with exit code 3."""
        f = self.data / 'prep' / f'{tid}.{kind}.json'
        rc, out, err = self.gw.prepare(tid, desk, kind)
        if 'task_closed' in out + err:
            self.x("UPDATE tasks SET status='closed' WHERE id=? AND status='open'", tid)
            raise HubError(f'{tid} 已关闭，平台不再收提交', 3)
        if '429' in err:
            raise RateLimited('prepare')
        try:
            d = json.loads(out)
            d['gap']['file']
        except Exception:
            raise HubError(f'取模板失败：{(err or out).strip()[-300:]}')
        f.parent.mkdir(exist_ok=True)
        f.write_text(json.dumps(d, ensure_ascii=False), encoding='utf-8', newline='\n')
        return d

    def take(self, tid, name, long=False, force=False, refute=False, bare=False):
        self.session(name)
        t = self.get_task(tid)
        tid = t['id']
        c = self.one('SELECT * FROM claims WHERE task_id=?', tid)
        if c and c['session'] != name and not force:
            raise HubError(f"{tid} 已由 {c['session']} 认领（{ago(c['created'], self.clock())}前，最近活动 "
                           f"{ago(c['active'], self.clock())}前）。要接手请加 --force")
        if bare:  # the work already lives somewhere else: claim only
            if t['status'] != 'open':
                raise HubError(f'{tid} 已关闭', 3)
            wd = entry = Path(c['dir']) if c and c['session'] == name and c['dir'] else ''
        else:
            wd, entry = self._workspace(t, c, name, refute)
        now = self.clock()
        with self.lock:
            # Re-check inside the lock: two sessions may have passed the first check together.
            c2 = self.one('SELECT * FROM claims WHERE task_id=?', tid)
            if c2 and c2['session'] != name and not force:
                raise HubError(f"{tid} 刚被 {c2['session']} 认领")
            self.x("""INSERT INTO claims VALUES(?,?,?,?,?,?) ON CONFLICT(task_id) DO UPDATE SET session=excluded.session,
                kind=excluded.kind,dir=excluded.dir,active=excluded.active""", tid, name, 'long' if long else 'snipe', str(wd), now, now)
        if c2 and c2['session'] != name:
            self.emit('claim_taken', tid, f"{tid} 已由 {name} 接手", [c2['session']])
        self.bump()
        return t, wd, entry

    def _workspace(self, t, c, name, refute):
        tid = t['id']
        kind = 'refute' if refute else 'prove'
        d = self.prep(tid, t['desk'], kind)
        short = tid[2 + len(t['desk']) + 1:] if tid.startswith(f"L-{t['desk']}-") else tid
        wd = self.workdir / t['desk'] / (short or tid)
        if refute:
            wd = wd / 'refute'  # a separate bundle: the positive template still contains sorry
        elif c and c['session'] == name and c['dir']:
            wd = Path(c['dir'])
        entry = self._entry(wd, d['gap'], d)
        if not entry.exists():
            entry.parent.mkdir(parents=True, exist_ok=True)
            entry.write_text((d.get('template') or '').replace('\r\n', '\n'), encoding='utf-8', newline='\n')
        return wd, entry

    @staticmethod
    def _entry(wd, gap, d):
        rel = Path(d.get('file') or gap['file'])
        if rel.is_absolute() or '..' in rel.parts:
            raise HubError(f'平台给的文件路径不正常：{rel}')
        return wd / rel

    def drop(self, tid, why, name=None):
        t = self.get_task(tid)
        c = self.one('SELECT * FROM claims WHERE task_id=?', t['id'])
        self.note(t['id'], why or '放弃', name or (c and c['session']), 'drop')
        self.x('DELETE FROM claims WHERE task_id=?', t['id'])
        self.bump()
        return t['id']

    def note(self, tid, text, name=None, kind='note'):
        c = self.one('SELECT session FROM claims WHERE task_id=?', tid)
        self.x('INSERT INTO notes(task_id,session,ts,kind,text) VALUES(?,?,?,?,?)', tid, name or (c and c['session']) or '',
               self.clock(), kind, text)
        self.touch(tid)

    def expire_claims(self):
        for c in self.q("""SELECT * FROM claims WHERE kind='snipe' AND active<? AND task_id NOT IN (SELECT task_id FROM queue
                WHERE state IN ('queued','armed','uploading','uncertain','uploaded'))""", self.clock() - SNIPE_IDLE):
            self.x('DELETE FROM claims WHERE task_id=?', c['task_id'])
            self.emit('claim_expired', c['task_id'], f"{c['task_id']} 的认领 45 分钟没有活动，已释放", [c['session']])

    # ---- heartbeat: one per account; the platform credits only full hours in a row on the same task
    def _working(self, c):
        """A claim counts as real work while its session or its files show activity."""
        recent = self.clock() - HB_IDLE
        if c['active'] > recent:
            return True
        try:
            return any(f.stat().st_mtime > recent for f in Path(c['dir']).rglob('*.lean'))
        except OSError:
            return False

    def beat_target(self, current=None):
        rows = self.q("""SELECT c.*, t.desk FROM claims c JOIN tasks t ON t.id=c.task_id WHERE t.status='open' AND c.task_id NOT IN
            (SELECT task_id FROM queue WHERE state IN ('queued','armed','uploading','uncertain','uploaded'))
            AND c.task_id NOT IN (SELECT task_id FROM subs WHERE handle=? AND finished_at IS NULL AND created_at>?)""",
                      self.handle, self.clock() - 7200)  # also what was submitted without the hub
        rows = [c for c in rows if self.beat_skip.get(c['task_id'], 0) < self.clock() and self._working(c)]
        for c in rows:
            if c['task_id'] == current:
                return c  # switching would throw away the running hour
        return min(rows, key=lambda c: (c['kind'] != 'long', -self.points(self.get_task(c['task_id'])), c['created']), default=None)

    def heartbeat(self):
        """Called every few seconds; talks to the platform once a minute or when the task changes."""
        hb, now = self.kv('beat') or {}, self.clock()
        live = hb.get('lease') and now - hb['at'] < 170  # leases last three minutes
        if not self.setting('heartbeat'):
            c = None
        else:
            c = self.beat_target(hb.get('task') if hb.get('on') else None)
        if not c:
            if hb.get('on'):
                self.set_kv('beat', dict(hb, on=False))
                self.bump()
            self.ok('心跳')
            return
        same = hb.get('on') and hb.get('task') == c['task_id']
        if now < (hb['at'] + 60 if same else 0) or now < self.beat_retry:
            return
        rc, out, err = self.gw.beat(c['task_id'], c['desk'], hb['lease'] if same or live else None, not same)
        text = err + out
        if rc == 0:
            r = json.loads(out)
            self.beat_retry = 0
            if r.get('task_closed'):
                rc, text = 1, 'task_closed'
        if rc == 0:
            self.set_kv('beat', dict(on=True, task=c['task_id'], desk=c['desk'], lease=r['lease_id'], at=now,
                                     elapsed=r.get('elapsed_seconds') or 0, hours=r.get('credited_hours') or 0,
                                     bonus=r.get('heartbeat_bonus_points')))
            if r.get('credited_now'):
                self.emit('beat_hour', c['task_id'], f"心跳：{c['task_id']} 又满 1 小时，已计 {r.get('credited_hours')} 小时", [])
            self.ok('心跳')
            self.bump()
        elif 'task_closed' in text:
            self.beat_skip[c['task_id']] = now + 3600  # the next call moves on to another task
            self.set_kv('beat', dict(hb, on=False))
        elif 'already_reporting' in text:
            # Another program holds the account's heartbeat. It lapses three minutes after that program stops.
            self.beat_retry = now + 60
            self.set_kv('beat', {})
            self.ok('心跳', '账号的心跳正被别的程序挂着，等它停下后自动接上')
        elif '(429)' in text:
            raise RateLimited('heartbeat')
        else:
            self.beat_retry = now + 20
            if not live:
                self.set_kv('beat', {})
            self.ok('心跳', text.strip()[-200:])

    def rival_line(self, tid):
        """Facts about this task that every reply about it carries. No advice."""
        now = self.clock()
        t = self.one('SELECT status FROM tasks WHERE id=?', tid)
        rs = self.q('SELECT * FROM subs WHERE task_id=? AND handle<>? ORDER BY created_at', tid, self.handle)
        out = []
        for r in rs:
            if r['state'] == 'accepted':
                out.append(f"{r['handle']} 已通过（{ago(r['finished_at'], now)}前）")
            elif r['state'] not in FINAL:
                out.append(f"{r['handle']} 已提交，核验中（{ago(r['created_at'], now)}前提交）")
        rej = sum(r['state'] == 'rejected' for r in rs)
        if rej:
            out.append(f'另有 {rej} 次对手提交被拒')
        st = {'open': '开放'}.get(t['status'], '已关闭') if t else '未知'
        return f'[题目状态] {st}；' + ('；'.join(out) if out else '没有对手提交')

    def unread(self, name=None, task=None):
        """A line about messages this session has not received yet. A client woken by a hook gets them only when its turn ends, which
        can take hours. They stay undelivered: the command may have been run by a subagent."""
        if task and not name:
            name = (self.one('SELECT session FROM claims WHERE task_id=?', task) or {}).get('session')
        r = self.q("""SELECT e.ts FROM inbox i JOIN events e ON e.id=i.event_id WHERE i.session=? AND i.delivered IS NULL AND NOT i.quiet
            AND e.type='message' AND e.ts<? ORDER BY e.id""", name or '', self.clock() - 20)
        return f"\n[未读消息] {len(r)} 条发给 {name} 的消息还没收到，最早一条在 {ago(r[0]['ts'], self.clock())}前。现在就看：gbhub chat -s {name}（看过的不会再送）；不看的话，本轮结束后会收到" if r else ''

    # ---- queue
    def usage(self, desk):
        """Upload times on this desk in the last hour: the feed plus our uploads the feed has not shown yet."""
        cut = self.clock() - WINDOW
        a = [r['c'] for r in self.q('SELECT created_at c FROM subs WHERE handle=? AND desk=? AND created_at>?', self.handle, desk, cut)]
        b = [r['c'] for r in self.q("""SELECT COALESCE(uploaded,started) c FROM queue WHERE desk=? AND sub_id IS NULL AND state IN
            ('uploading','uncertain','uploaded') AND COALESCE(uploaded,started)>?""", desk, cut)]
        return sorted(a + b)

    def high_line(self, desk):
        v = sorted(self.points(t) for t in self.q("""SELECT status,points,points_base,opened_at FROM tasks WHERE desk=? AND
            status='open' AND full=1""", desk))
        return v[min(len(v) - 1, int(len(v) * self.setting('high_quantile')))] if v else 0

    def enqueue(self, tid, bundle, name=None, replace=False, kind=None, now=False, when=None):
        """now: upload at once, past the queue. when: modules or task ids; upload the moment all of them are merged."""
        when = [self.module_of(m) for m in when or []]
        t = self.get_task(tid)
        tid = t['id']
        c = self.one('SELECT * FROM claims WHERE task_id=?', tid)
        name = name or (c and c['session'])
        if not name:
            raise HubError(f'{tid} 没有认领。先运行 gbhub take {tid} -s <名字>')
        s = self.session(name)
        src = Path(bundle or (c and c['dir']) or '')
        # Only the lean/ tree is submitted, so drafts and mock files can live next to it.
        files = list((src / 'lean').rglob('*.lean'))
        if not files:
            raise HubError(f'提交包里没有 lean/ 目录或 .lean 文件：{src}')
        kind = kind or ('refute' if any('Refute' in p.name and 'Cuts' in p.parts for p in files) else 'prove')
        if t['status'] != 'open':
            raise HubError(f'{tid} 已关闭，平台不再收提交', 3)
        # The statement is frozen, so the template saved by `take` is as good as a new one, and the platform can be slow.
        cached = (self.data / 'prep' / f'{tid}.{kind}.json').exists()
        if not cached:
            self.prep(tid, t['desk'], kind)

        def no_dup():
            dup = self.one("SELECT id,state FROM queue WHERE task_id=? AND state IN ('uploading','uncertain','uploaded')", tid)
            if dup and not replace:
                raise HubError(f'{tid} 已经有一份提交在进行（第 {dup["id"]} 条，{dup["state"]}）。被拒后重交请加 --replace')
        no_dup()
        live = self.one('SELECT created_at FROM subs WHERE handle=? AND task_id=? AND finished_at IS NULL AND created_at>?',
                        self.handle, tid, self.clock() - 7200)
        if live and not replace:
            raise HubError(f'{tid} 我们已经有一份提交在核验（{ago(live["created_at"], self.clock())}前提交），没有重复入队')
        at = self.clock()
        snap = self.data / 'snap' / f'{tid}-{time.time_ns()}'
        for p in files:
            d = snap / p.relative_to(src)
            d.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(p, d)
        good, msg = self.validator(self.data / 'prep' / f'{tid}.{kind}.json', snap)
        if not good and cached:
            self.prep(tid, t['desk'], kind)
            good, msg = self.validator(self.data / 'prep' / f'{tid}.{kind}.json', snap)
        if not good:
            shutil.rmtree(snap, ignore_errors=True)
            raise HubError('校验没过，没有入队：\n' + msg, 1)
        with self.lock:
            no_dup()  # an earlier copy may have started uploading while this one was being validated
            self.x("UPDATE queue SET state='replaced' WHERE task_id=? AND state IN ('queued','armed')", tid)
            qid = self.x("""INSERT INTO queue(task_id,desk,kind,snap,session,model,harness,state,created,replace_,urgent,wait_for,reason)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""", tid, t['desk'], kind, str(snap), name, s['model'], s['harness'],
                         'armed' if when else 'queued', at, int(bool(replace)), int(bool(now or when)), json.dumps(when) if when else '',
                         '等合并：' + '、'.join(m.split('.')[-1] for m in when) if when else '').lastrowid
        self.touch(tid)
        self.arm_event.set()
        self.wake_queue.set()
        self.bump()
        return qid

    def module_of(self, name):
        """A module name, or the module of a task given by id."""
        if name.startswith(('Conjectures.', 'New.', 'Solutions.', 'Migrated.')):
            if not re.fullmatch(r'[\w.\']+', name):
                raise HubError(f'模块名不对：{name}')
            return name
        t = self.get_task(name)
        if not t['module']:
            raise HubError(f"{t['id']} 没有模块名，请直接写模块全名")
        return t['module']

    def watch_main(self):
        """While something waits for a merge, look at main every few seconds and release what has become possible."""
        rows = self.q("SELECT * FROM queue WHERE state='armed'") if self.setting('submit_enabled') and self.repo else []
        if not rows:
            self.ok('合并监视')
            return 30
        head = self.repo.remote_head()
        seen = (head, [r['id'] for r in rows])  # a new entry may wait for something that is merged already
        if seen != self.main_head:
            have = self.repo.merged(head, {m for r in rows for m in json.loads(r['wait_for'])})
            for r in rows:
                if set(json.loads(r['wait_for'])) <= have:
                    n = self.x("UPDATE queue SET state='queued', reason=?, next_try=0 WHERE id=? AND state='armed'",
                               f'已合并（{head[:9]}），立即上传', r['id']).rowcount
                    if n:
                        self.wake_queue.set()
                        self.emit('fired', r['task_id'], f"{r['task_id']} 等的模块已合并，正在上传", [], self._watchers(r['task_id']))
            self.main_head = seen
        self.ok('合并监视')

    def urgent(self):
        """Entries that skip the order, the reserve and the one-upload-per-desk rule."""
        return self.q("SELECT * FROM queue WHERE state='queued' AND urgent=1 AND next_try<=? ORDER BY id", self.clock())

    def import_old(self, folder):
        """Entries that agents still write to the old shared queue. Runs only once uploads here are enabled.

        An entry is identified by file name and modification time, so writing the same file again queues it again.
        """
        folder = Path(folder)
        if not self.setting('submit_enabled') or not folder.is_dir():
            return
        seen = self.kv('old_seen')
        first = seen is None
        seen = seen or {}
        done = {}
        if first and (folder / 'state.json').exists():
            done = json.loads((folder / 'state.json').read_text(encoding='utf-8'))
        for p in sorted(folder.glob('*.json')):
            stamp = p.stat().st_mtime_ns
            if p.name in ('state.json', 'verdicts.json') or seen.get(p.name) == stamp:
                continue
            try:
                e = json.loads(p.read_text(encoding='utf-8-sig'))
                if first and done.get(p.name, {}).get('done'):
                    e = {}
                if isinstance(e, dict) and e.get('gap') and e.get('bundle'):
                    bundle = Path(e['bundle'])
                    c = self.one('SELECT session FROM claims WHERE task_id=?', e['gap'])
                    if not c and not self.one("SELECT 1 FROM sessions WHERE name='旧队列'"):
                        self.signin('旧队列', 'claude', e.get('model') or 'claude-opus-5-5', [], False, 0)
                    self.enqueue(e['gap'], bundle if bundle.is_absolute() else ROOT / bundle, c['session'] if c else '旧队列',
                                 bool(e.get('replace')), 'refute' if e.get('kind') == 'refute' else 'prove')
            except RateLimited:
                raise
            except ValueError:
                if self.clock() - p.stat().st_mtime < 30:
                    continue  # still being written
                self.emit('submit_failed', None, f'旧队列里的 {p.name} 不是有效的 JSON，没有导入', ['旧队列'])
            except HubError as ex:
                self.emit('closed' if ex.code == 3 else 'submit_failed', e['gap'], f"旧队列里的 {p.name} 没有导入：{ex}", self._watchers(e['gap']) or ['旧队列'])
            seen[p.name] = stamp
            self.set_kv('old_seen', seen)
        self.set_kv('old_seen', seen)
        self.ok('旧队列导入')

    def ordered(self, desk=None):
        """Queued entries, best first: pinned, rival being verified, high value, points, first come."""
        rows = self.q("""SELECT q.*,t.status tstatus,t.points tpoints,t.points_base,t.opened_at,(SELECT COUNT(*) FROM subs s WHERE
            s.task_id=q.task_id AND s.handle<>? AND s.state NOT IN ('accepted','rejected','superseded')) rival FROM queue q
            LEFT JOIN tasks t ON t.id=q.task_id WHERE q.state='queued'""" + (' AND q.desk=?' if desk else ''),
                      self.handle, *([desk] if desk else []))
        lines = {}
        for r in rows:
            r['pts'] = self.points({'status': r['tstatus'] or 'open', 'points': r['tpoints'], 'points_base': r['points_base'],
                                    'opened_at': r['opened_at']})
            r['high'] = r['pts'] >= lines.setdefault(r['desk'], self.high_line(r['desk']))
        rows.sort(key=lambda r: (-r['urgent'], -r['pinned'], -bool(r['rival']), -r['high'], -r['pts'], r['id']))
        return rows

    def pick(self, busy=()):
        """Next uploadable entry for a desk that is not busy, or None. Normal tasks leave `reserve` slots for high ones.

        The hourly quota is only inferred from past 429s, so a desk that looks full is still tried: a 429 costs nothing
        and pauses that desk for PROBE seconds, while waiting for a wrong estimate loses finished proofs.
        """
        now, quota, reserve = self.clock(), self.setting('quota'), self.setting('reserve')
        used = {}
        for r in self.ordered():
            d = r['desk']
            if r['urgent'] or d in busy or self.desk_wait.get(d, 0) > now or r['next_try'] > now:
                continue
            n = used.setdefault(d, len(self.usage(d)))
            if n >= quota or n < (quota if r['high'] or r['pinned'] else max(1, quota - reserve)):
                return r
        return None

    def next_slot(self, desk):
        u = self.usage(desk)
        q = self.setting('quota')
        return 0 if len(u) < q else max(0, u[len(u) - q] + WINDOW - self.clock())

    def upload(self, e):
        """Upload one picked entry. The state is written before the call, so a crash never causes a blind resend."""
        if not self.setting('submit_enabled'):
            return 'disabled'
        with self.lock:
            n = self.x("UPDATE queue SET state='uploading', started=?, tries=tries+1 WHERE id=? AND state='queued'",
                       self.clock(), e['id']).rowcount
        if not n:
            return 'gone'
        self.bump()

        def back(state, reason, wait=0):
            # The feed may already have recorded the receipt or even the verdict; never overwrite that.
            self.x("UPDATE queue SET state=?, reason=?, next_try=? WHERE id=? AND state='uploading'", state, reason[:400],
                   self.clock() + wait, e['id'])
            self.bump()
            return state
        # No prepare call here: submit-gap fetches the task itself and refuses a closed one, and each request can take 20 s.
        try:
            maybe = False  # an earlier try may have arrived, whatever the last one says
            for wait in (*RESEND, None):
                rc, out, err = self.gw.submit(e['snap'], e['task_id'], e['desk'], e['kind'], e['model'], e['harness'], e['replace_'])
                txt = out + err
                # Sending the same snapshot again is safe: the official command keeps its receipt next to it, and the platform
                # answers `already_received`. Only a replacement gets a new receipt, so that is repeated only if nothing was sent.
                if (not rc or wait is None or not TRANSIENT.search(txt) or '429' in txt or 'task_closed' in txt
                        or e['replace_'] and not NOT_SENT.search(txt)):
                    break
                maybe = maybe or not NOT_SENT.search(txt)
                self.x("UPDATE queue SET reason=? WHERE id=? AND state='uploading'", f'平台出错，{wait} 秒后再试：{txt.strip()[-200:]}', e['id'])
                self.bump()
                if self.closing.wait(wait) or not self.setting('submit_enabled') or not self.one(
                        "SELECT 1 FROM queue WHERE id=? AND state='uploading'", e['id']):  # the feed already shows it
                    break
        except Exception as ex:  # timeout or killed: it may have arrived
            self.x('UPDATE queue SET polls=0 WHERE id=?', e['id'])
            return back('uncertain', f'上传没有返回结果，正在核对：{ex}')
        if rc and maybe:
            self.x('UPDATE queue SET polls=0 WHERE id=?', e['id'])
            return back('uncertain', '上传出错，正在核对是否已收下：' + txt.strip()[-400:])
        if 'network_submission_limit' in txt or (rc and '429' in txt):
            self.desk_wait[e['desk']] = self.clock() + PROBE
            self.x('UPDATE queue SET tries=tries-1 WHERE id=?', e['id'])  # a full quota is not a failed attempt
            return back('queued', f'平台说名额已满（429），每 {PROBE} 秒再试', 10 if e['urgent'] else 0)
        if rc and 'task_closed' in txt:
            self.emit('closed', e['task_id'], f"{e['task_id']} 上传时已关闭，没有收下", [e['session']])
            return back('closed', '上传时题目已关闭')
        if rc:
            tail = txt.strip()[-400:]
            if TRANSIENT.search(txt) and NOT_SENT.search(txt):
                return back('queued', '平台一直出错，证明还没发出去，10 秒后再试：' + tail, 10)
            if TRANSIENT.search(txt):
                self.x('UPDATE queue SET polls=0 WHERE id=?', e['id'])
                return back('uncertain', '上传出错，正在核对是否已收下：' + tail)
            if e['wait_for'] and 'allowed' in txt and e['tries'] < 45:  # not listed yet; a refused upload costs no quota
                return back('queued', '平台还没认出刚合并的模块，10 秒后再试：' + tail, 10)
            if e['urgent'] and e['tries'] < 5:  # right after a merge the platform may not know the module yet
                return back('queued', '平台没有收下，5 秒后再试：' + tail, 5)
            self.emit('submit_failed', e['task_id'], f"{e['task_id']} 上传失败：{tail}", [e['session']])
            return back('failed', tail)
        self.x('UPDATE queue SET uploaded=COALESCE(uploaded,?) WHERE id=?', self.clock(), e['id'])
        return back('uploaded', '')

    def reconcile_quietly(self):
        """An uncertain upload that three later feed polls do not show was not received: queue it again."""
        for e in self.q("SELECT * FROM queue WHERE state='uncertain' AND polls>=3 AND started<?", self.clock() - 90):
            r = self.one('SELECT * FROM subs WHERE handle=? AND task_id=? AND created_at>=?', self.handle, e['task_id'], e['started'] - 60)
            if r:
                self._own_sub(self._feed_row(r), quiet=False)
            else:
                self.x("UPDATE queue SET state='queued', reason='核对后确认平台没有收到，重新排队' WHERE id=?", e['id'])

    @staticmethod
    def _feed_row(r):
        return dict(r, points_awarded=r['points'])

    # ---- views
    def where(self, cond):
        """SQL for one condition on any platform field, such as T>=80, program=bsd-port or hard_flag.label~超难."""
        m = re.fullmatch(r'\s*([A-Za-z_][\w.]*)\s*(>=|<=|!=|=|>|<|~)\s*(.*?)\s*', cond)
        if not m:
            raise HubError(f'看不懂条件：{cond}。写法如 "T>=80"、"program=bsd-port"、"source~openai"，要加引号')
        name, op, v = m.groups()
        path = ALIAS.get(name, name)
        top = path.split('.')[0]
        known = {r['key'] for r in self.q('SELECT DISTINCT j.key FROM (SELECT raw FROM tasks WHERE raw IS NOT NULL ORDER BY opened_at DESC LIMIT 200) t, json_each(t.raw) j')}
        if known and top not in known:
            raise HubError(f'没有字段 {top}。可用的：' + '、'.join(sorted(known | set(ALIAS))))
        f = f"json_extract(raw,'$.{path}')"
        if op == '~':
            return f'{f} LIKE ?', '%' + v + '%'
        try:
            return f'CAST({f} AS REAL){op}? AND {f} IS NOT NULL', float(v)
        except ValueError:
            pass
        if op not in ('=', '!='):
            raise HubError(f'{op} 后面要填数字：{cond}')
        if v.lower() in ('true', 'false'):
            return f'{f}{op}?', int(v.lower() == 'true')
        return f"COALESCE({f},''){op}? COLLATE NOCASE", v

    def find(self, words, desk=None, min_points=0, untried=False, status='open', limit=20, rarity=(), where=(), sort='points'):
        sql, a = 'SELECT * FROM tasks WHERE 1=1', []
        for w in words:
            sql += ' AND (id LIKE ? OR statement LIKE ? OR plain LIKE ? OR brief LIKE ?)'
            a += ['%' + w + '%'] * 4
        if status != 'all':
            sql += ' AND status=?'
            a.append(status)
        if desk:
            sql += ' AND desk=?'
            a.append(desk)
        rarity = [r.upper() for r in rarity or ()]
        if set(rarity) - set(RARITY):
            raise HubError('等级只有 ' + '、'.join(RARITY))
        if rarity:
            sql += f" AND json_extract(raw,'$.battle_rating.rarity') IN ({','.join('?' * len(rarity))})"
            a += rarity
        for c in where or ():
            s, v = self.where(c)
            sql += f' AND ({s})'
            a.append(v)
        if sort not in SORTS:
            raise HubError('排序只能是 ' + '、'.join(SORTS))
        if untried:
            sql += ' AND id NOT IN (SELECT task_id FROM notes) AND id NOT IN (SELECT task_id FROM claims)'
        rows = [t for t in self.q(sql, *a)]
        for t in rows:
            t['pts'] = self.points(t)
        rows = sorted((t for t in rows if t['pts'] >= min_points), key=SORTS[sort])
        return rows[:limit], len(rows)

    def rising(self, hours=24):
        """Open tasks that started below MARK: those that grew past it in the last hours, and those that will in the next. `at` is when."""
        now, out, ratio = self.clock(), [], functools.lru_cache(None)(self.ratio)
        rivals = {r['task_id'] for r in self.q("SELECT task_id FROM subs WHERE handle<>? AND state NOT IN ('accepted','rejected','superseded')", self.handle)}
        claims = {c['task_id']: c['session'] for c in self.q('SELECT task_id,session FROM claims')}
        for t in self.q("""SELECT *, opened_at+(?-points_base)*? at FROM tasks WHERE status='open' AND opened_at>0 AND points_base<?
                AND opened_at+(?-points_base)*? BETWEEN ? AND ? ORDER BY at""", MARK, GROW, MARK, MARK, GROW, now - hours * 3600, now + hours * 3600):
            p = self.points(t)
            out.append(dict(id=t['id'], desk=t['desk'], points=p, expect=int(p * ratio(t['desk'])), at=t['at'], plain=t['plain'][:300],
                            rarity=rating(t).get('rarity'), power=rating(t).get('power'),
                            claim=claims.get(t['id']), rival=t['id'] in rivals))
        return [x for x in out if x['at'] <= now][::-1], [x for x in out if x['at'] > now]

    def state(self):
        """Everything the window shows."""
        now = self.clock()
        cut = now - 7200
        # A claim outlives its closed task by 10 minutes so the agent can finish its notes; nobody is working on it any more.
        claims = {c['task_id']: c for c in self.q("""SELECT * FROM claims WHERE task_id NOT IN
            (SELECT id FROM tasks WHERE status<>'open')""")}
        ratio = functools.lru_cache(None)(self.ratio)
        if not 0 <= now - self._rising[0] < 30:  # the lists change slowly and the window asks all the time
            self._rising = (now, self.rising())
        new = []
        for t in self.q('SELECT * FROM tasks WHERE opened_at>? AND full=1 ORDER BY opened_at DESC LIMIT 300', cut):
            p = self.points(t)
            r = ratio(t['desk'])
            new.append(dict(id=t['id'], desk=t['desk'], status=t['status'], points=p, expect=int(p * r), opened=t['opened_at'],
                            claim=claims.get(t['id'], {}).get('session'), author=t['author'], plain=t['plain'][:300],
                            rarity=rating(t).get('rarity'), power=rating(t).get('power')))
        subs = self.q('SELECT * FROM subs WHERE created_at>? OR finished_at>? ORDER BY created_at DESC LIMIT 800', cut, cut)
        for s in subs:
            s['ours'] = s['handle'] == self.handle
            s['watched'] = s['task_id'] in claims
        sc = self.q('SELECT * FROM scores ORDER BY ts DESC LIMIT 1')
        base = self.one('SELECT * FROM scores WHERE ts>=? ORDER BY ts LIMIT 1', self.started)
        gained = self.one("SELECT COALESCE(SUM(points),0) p, COUNT(*) n FROM subs WHERE handle=? AND state='accepted' AND finished_at>=?",
                          self.handle, self.started)
        q = self.ordered()
        for i, r in enumerate(q, 1):
            r['pos'] = i
        for r in self.q("SELECT q.*,t.points tpoints,t.points_base,t.opened_at FROM queue q LEFT JOIN tasks t ON t.id=q.task_id WHERE q.state='armed'"):
            q.append(dict(r, pos='等', rival=0, high=False, pts=self.points(
                {'status': 'open', 'points': r['tpoints'], 'points_base': r['points_base'], 'opened_at': r['opened_at']})))
        busy = self.q("SELECT * FROM queue WHERE state NOT IN ('queued','armed','replaced') AND created>? ORDER BY id DESC LIMIT 100", now - 86400)
        for c in claims.values():
            t = self.one('SELECT * FROM tasks WHERE id=?', c['task_id']) or {}
            c.update(desk=t.get('desk') or '', rarity=rating(t).get('rarity'), power=rating(t).get('power'), pts=self.points(t) if t else 0)
        desks = sorted({r['desk'] for r in q} | {c['desk'] for c in claims.values() if c['desk']} | {r['desk'] for r in self.q(
            'SELECT DISTINCT desk FROM subs WHERE handle=? AND created_at>?', self.handle, now - WINDOW)})
        bank = self.one("SELECT COUNT(*) total, SUM(status='open') open, SUM(status='open' AND full) ready FROM tasks")
        return dict(now=now, rev=self.rev, started=self.started, handle=self.handle,
                    settings={k: self.setting(k) for k in DEFAULTS}, health=self.health, sync=self.kv('sync'),
                    beat=self.kv('beat'), subs_gap=self.kv('subs_gap'), score=sc[0] if sc else None,
                    gained=dict(points=gained['p'], n=gained['n'], impact=(sc[0]['impact'] - base['impact']) if sc and base else 0),
                    new=new, rising=self._rising[1], pending=[s for s in subs if s['state'] not in FINAL],
                    done=sorted((s for s in subs if s['state'] in FINAL), key=lambda s: -(s['finished_at'] or 0))[:300],
                    queue=q, recent=busy, bank=bank,
                    quota=[dict(desk=d, used=len(self.usage(d)), next=self.next_slot(d), ratio=self.ratio(d)) for d in desks],
                    sessions=self.q('SELECT * FROM sessions ORDER BY last_seen DESC'),
                    claims=[dict(c, note=(self.one('SELECT text FROM notes WHERE task_id=? ORDER BY id DESC LIMIT 1', k) or {}).get('text'))
                            for k, c in claims.items()],
                    messages=self.messages(),
                    events=self.q("SELECT * FROM events WHERE type<>'message' ORDER BY id DESC LIMIT 60"))


def validate_bundle(prep, bundle):
    r = subprocess.run([sys.executable, '-I', str(Path(__file__).with_name('val.py')), str(prep), str(bundle)], capture_output=True, text=True,
                       encoding='utf-8', errors='replace', timeout=120, env=dict(os.environ, PYTHONUTF8='1'),
                       creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    out = (r.stdout + r.stderr).strip()
    return r.returncode == 0 and 'VALID' in r.stdout, out[-1500:]
