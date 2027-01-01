"""Goldbach hub daemon: one process that polls the platform, stores everything and serves gbhub and the window.

Usage: python hubd.py            (listens on 127.0.0.1 only; a second copy exits at once)
"""
import gzip, json, os, subprocess, sys, threading, time, traceback, urllib.parse
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from goldbach_hub import account, build, phone  # noqa: E402
from goldbach_hub.core import DEFAULTS, FINAL, MARK, Gateway, Hub, HubError, RateLimited, ago, rating  # noqa: E402
from goldbach_hub.paths import HUB, ROOT, config  # noqa: E402

STATE_WORD = {'queued': '排队中', 'armed': '等合并', 'uploading': '上传中', 'uncertain': '核对中', 'uploaded': '核验中', 'accepted': '已通过',
              'rejected': '被拒', 'superseded': '被抢先', 'closed': '题已关闭', 'failed': '上传失败', 'cancelled': '已取消'}


# These use the account. The rest reads public pages only.
NEEDS_LOGIN = {'新题', '题库同步', '心跳', '自己的提交', '排行榜'}


class Runner:
    """Background loops. A 429 pauses only the loops that share that endpoint; the bank sync backs off longest."""
    def __init__(self, hub):
        self.hub, self.stop = hub, threading.Event()
        self.quiet, self.backoff = {}, {}
        self.pool = ThreadPoolExecutor(4, thread_name_prefix='upload')
        self.fast, self.flying = ThreadPoolExecutor(4, thread_name_prefix='urgent'), set()  # never waits behind normal uploads
        self.busy = set()
        self.log_lock = threading.Lock()

    def log(self, msg):
        try:
            with self.log_lock, open(self.hub.data / 'hub.log', 'a', encoding='utf-8') as f:
                f.write(time.strftime('%Y-%m-%d %H:%M:%S ') + msg + '\n')
        except (OSError, MemoryError):
            pass  # most callers are reporting an error already; a full disk or memory must not end their thread

    def loop(self, name, fn, interval):
        """Keeps one job going for as long as the hub runs, whatever goes wrong around it."""
        while not self.stop.is_set():
            try:
                self._loop(name, fn, interval)
            except Exception as e:
                self.hub.ok(name, e)
                self.log(f'{name}: loop restarted after {e!r}')
                self.stop.wait(5)

    def _loop(self, name, fn, interval):
        """interval: seconds, or a function returning them (re-read every second so changes apply at once)."""
        get = interval if callable(interval) else (lambda: interval)
        fails = 0
        group = 'tasks' if name in ('新题', '题库同步') else name
        while not self.stop.is_set():
            if name in NEEDS_LOGIN and not self.signed_in():
                self.hub.health.pop(name, None)  # the account page says what to do
                self.stop.wait(1)
                continue
            wait = max(self.quiet.get(group, 0), self.quiet.get(name, 0)) - time.time()
            if wait > 0:
                self.stop.wait(min(wait, 5))
                continue
            began = time.monotonic()
            override = None
            try:
                override = fn()
                fails = 0
                self.backoff[group] = max(15, self.backoff.get(group, 15) * 0.8)
            except RateLimited:
                pause = self.backoff.get(group, 15)
                self.quiet[group] = time.time() + pause
                if group == 'tasks':
                    self.quiet['题库同步'] = time.time() + 300
                self.hub.ok(name, f'平台限流（429），{int(pause)} 秒后再试')
                self.log(f'{name}: 429, pause {int(pause)}s')
                self.backoff[group] = min(pause * 2, 300)
            except Exception as e:
                fails = 0 if isinstance(e, subprocess.TimeoutExpired) else fails + 1  # retry a stuck call at once
                self.hub.ok(name, e)
                self.log(f'{name}: {traceback.format_exc()[-1500:]}')
            took = time.monotonic() - began
            if took > 12 and name in ('新题', '提交', '心跳'):
                self.log(f'{name}: slow, {took:.0f}s')
            while not self.stop.is_set():
                base = override if isinstance(override, (int, float)) else get()
                left = began + base + min(fails * 5, 120) - time.monotonic()
                if left <= 0:
                    break
                self.stop.wait(min(left, 1))

    def signed_in(self):
        return not self.hub.account or self.hub.account.ready()

    def queue_loop(self):
        h = self.hub
        while not self.stop.is_set():
            h.wake_queue.wait(5)
            h.wake_queue.clear()
            try:
                h.reconcile_quietly()
                for e in h.urgent() if h.setting('submit_enabled') and self.signed_in() else []:
                    if e['id'] not in self.flying:
                        self.flying.add(e['id'])
                        self.fast.submit(self._upload_urgent, e)
                while h.setting('submit_enabled') and self.signed_in() and len(self.busy) < 4:
                    e = h.pick(self.busy)
                    if not e:
                        break
                    self.busy.add(e['desk'])
                    self.pool.submit(self._upload, e)
            except Exception:
                self.log('queue: ' + traceback.format_exc()[-1500:])

    def _upload_urgent(self, e):
        t = time.monotonic()
        try:
            r = self.hub.upload(e)
            self.log(f"urgent upload {e['task_id']} -> {r}, {time.monotonic() - t:.1f}s")
        except Exception:
            self.log(f"urgent upload {e['task_id']}: " + traceback.format_exc()[-1500:])
        finally:
            self.flying.discard(e['id'])
            self.hub.wake_queue.set()

    def merge_loop(self):
        h = self.hub
        while not self.stop.is_set():
            try:
                wait = h.watch_main() or 3
            except Exception as e:
                h.ok('合并监视', e)
                self.log('merge watch: ' + traceback.format_exc()[-800:])
                wait = 3
            h.arm_event.wait(wait)
            h.arm_event.clear()

    def _upload(self, e):
        t = time.monotonic()
        try:
            r = self.hub.upload(e)
            self.log(f"upload {e['task_id']} -> {r}, {time.monotonic() - t:.1f}s")
        except Exception:
            self.log(f"upload {e['task_id']}: " + traceback.format_exc()[-1500:])
        finally:
            self.busy.discard(e['desk'])
            self.hub.wake_queue.set()

    def start(self):
        h = self.hub

        def startup():
            h.poll_own()
            return 900
        jobs = [('新题', h.poll_tasks, lambda: h.setting('tasks_interval')),
                ('提交', h.poll_subs, lambda: h.setting('subs_interval')),
                ('排行榜', h.poll_rank, 120), ('题库同步', h.sync_step, 60), ('自己的提交', startup, 900),
                ('认领', h.expire_claims, 60), ('认领核对', h.check_claimed, 3), ('备份', h.backup, 3600), ('心跳', h.heartbeat, 5),
                ('旧队列导入', lambda: h.import_old(ROOT / 'scratch/monitor/other/submit-queue'), 5)]
        if h.account:
            jobs.insert(0, ('账号', h.account.check, 600))
        for n, f, i in jobs:
            threading.Thread(target=self.loop, args=(n, f, i), daemon=True, name=n).start()
        if h.repo:
            threading.Thread(target=self.merge_loop, daemon=True, name='merge').start()
        if h.builder:
            def reap():
                h.slots.reap()
                h.ok('编译槽')  # also clears an earlier error from the display
            jobs = [('主干', h.builder.sync, 60), ('依赖文件', h.builder.warm, 5), ('编译槽', reap, 5)]
            for n, f, i in jobs:
                threading.Thread(target=self.loop, args=(n, f, i), daemon=True, name=n).start()
            for i in range(build.WORKERS):
                threading.Thread(target=h.builder.loop, args=(self.log,), daemon=True, name=f'build{i}').start()
        threading.Thread(target=self.queue_loop, daemon=True, name='queue').start()


DIMS = {'M': '数学难度', 'L': 'Lean 负担', 'I': '研究影响', 'E': '核验成熟', 'T': '近期可攻'}  # the site's own names


class Commands:
    """Each method is one gbhub command: takes the request dict, returns (exit code, text, extra data)."""
    def __init__(self, hub):
        self.h = hub

    def signin(self, a):
        self.h.signin(a['name'], a.get('client') or 'claude', a.get('model'), a.get('desks'), a.get('chain'),
                      a.get('min') or 0, a.get('harness'), a.get('min_expected') or 0)
        return 0, f"已登录：{a['name']}，订阅 {'、'.join(a.get('desks') or []) or '无（只收自己认领题的动态）'}" + (f"，标价至少 {a['min']:g} 分" if a.get('min') else '') + (f"，预计实得至少 {a['min_expected']:g} 分" if a.get('min_expected') else '') + "。\n下一步：" + ('直接结束本轮，有事件时会自动叫你' if a.get('client') in ('codex', 'antigravity') else f"在后台运行 gbhub wait {a['name']}"), None

    def who(self, a):
        s = self.h.one('SELECT client FROM sessions WHERE name=?', a['name'])
        return (0, '', s['client']) if s else (2, '没有登录过', None)

    def signout(self, a):
        self.h.session(a['name'])
        n = self.h.signout(a['name'])
        return 0, f"已退出：{a['name']}" + (f'，放弃了 {n} 道认领' if n else ''), None

    def poll(self, a):
        self.h.session(a['name'])
        ev = self.h.take_events(a['name'], min(float(a.get('timeout') or 50), 55))
        return 0, '\n'.join(f"[{e['type']}] {e['text']}" for e in ev), {'n': len(ev)}

    def _row(self, t):
        h, p = self.h, self.h.points(t)
        c = h.one('SELECT session FROM claims WHERE task_id=?', t['id'])
        exp = int(p * h.ratio(t['desk']))
        g = rating(t)
        return (f"{t['id']}  {p} 分" + (f"  {g['rarity']} {g.get('power')}" if g.get('rarity') else '') + (f'（预计 {exp}）' if exp < p else '') + ('' if t['status'] == 'open' else '  已关闭')
                + (f"  认领：{c['session']}" if c else ''))

    def new(self, a):
        rows = self.h.q('SELECT * FROM tasks WHERE opened_at>? AND full=1 ORDER BY opened_at DESC', self.h.clock() - 7200)
        if a.get('desks'):
            rows = [t for t in rows if t['desk'] in a['desks']]
        n = len(rows)
        lines = [f"{ago(t['opened_at'], self.h.clock())}前  " + self._row(t) for t in rows[:40]]
        return 0, f'最近 2 小时 {n} 道新题' + ('，显示最新 40 道' if n > 40 else '') + '\n' + '\n'.join(lines), None

    def rising(self, a):
        now, hours = self.h.clock(), max(1, min(float(a.get('hours') or 24), 240))
        out = []
        for name, rows, when in zip((f'最近 {hours:g} 小时涨过 {MARK} 分', f'{hours:g} 小时内将到 {MARK} 分'), self.h.rising(hours),
                                    (lambda x: ago(x['at'], now) + '前', lambda x: ago(now, x["at"]) + "后"), strict=True):
            rows = [x for x in rows if not a.get('desks') or x['desk'] in a['desks']]
            out.append(f'{name}：{len(rows)} 道' + ('，显示前 60 道' if len(rows) > 60 else ''))
            out += [f"  {when(x)}  {x['id']}  {x['points']} 分  {x['rarity'] or ''} {x['power'] or ''}" + (f"  {x['claim']} 在做" if x['claim'] else '')
                    + ('  对手核验中' if x['rival'] else '') for x in rows[:60]]
        return 0, '\n'.join(out), None

    def find(self, a):
        rows, n = self.h.find(a.get('words') or [], a.get('desk'), a.get('min') or 0, a.get('untried'),
                              'all' if a.get('all') else 'open', a.get('limit') or 20, a.get('rarity'), a.get('where'), a.get('sort') or 'points')
        s = self.h.kv('sync') or {}
        tip = '' if s.get('phase') == 'idle' else '\n（题库正在同步，等级等字段可能还没补全）'
        return 0, f'找到 {n} 道' + (f'，显示前 {len(rows)} 道' if n > len(rows) else '') + '\n' + '\n'.join(map(self._row, rows)) + tip, None

    def show(self, a):
        if a.get('json'):
            out = []
            for i in a['ids']:
                t = self._fresh(i)
                raw = json.loads(t.pop('raw') or '{}')
                out.append(dict({**raw, **t}, points_now=self.h.points(t), imports=json.loads(t['imports'] or '[]'), depends=json.loads(t['depends'] or '[]'),
                                claim=self.h.one('SELECT * FROM claims WHERE task_id=?', t['id']),
                                subs=self.h.q('SELECT * FROM subs WHERE task_id=? ORDER BY created_at', t['id'])))
            return 0, json.dumps(out, ensure_ascii=False), None
        return 0, '\n\n'.join(self._show(self._fresh(x)['id']) for x in a['ids']), None

    def _fresh(self, tid):
        """The stored task; one stored before it was closed or without all fields is read again."""
        t = self.h.get_task(tid)
        raw = json.loads(t['raw'] or '{}')
        if not raw or raw.get('status') == 'open' != t['status']:
            try:
                self.h.ingest_tasks([self.h.gw.task(t['id'])], announce=False)
                t = self.h.get_task(t['id'])
            except Exception:  # what is stored is still useful
                pass
        return t

    def _show(self, tid):
        h = self.h
        t = h.get_task(tid)
        out = [self._row(t), h.rival_line(t['id'])]
        n = h.author_note(t['author'])
        out.append(f"台 {t['desk']}；作者 {t['author'] or '未知'}" + (f'（{n}）' if n else '') + f"；路线 {t['route'] or '无'}")
        raw, g = json.loads(t['raw'] or '{}'), rating(t)
        if g:
            d = g.get('dims') or {}
            out.append(f"等级 {g.get('rarity')}，战力 {g.get('power')}（当前态 {g.get('live_rarity')} {g.get('live_power')}）；"
                       + '，'.join(f'{n} {d[k]}' for k, n in DIMS.items() if d.get(k) is not None))
        if raw.get('hard_flag'):
            out.append(f"平台标记：{raw['hard_flag'].get('label')}，{raw['hard_flag'].get('reason_short') or '没写原因'}")
        more = [f'{n} {raw[k]}' for k, n in (('program', '项目'), ('role', '角色'), ('source', '出处'), ('resolved_module', '解出模块')) if raw.get(k)]
        if more:
            out.append('；'.join(more))
        out.append(f"文件 {t['file']}")
        for k, label in (('imports', 'import'), ('depends', '依赖题')):
            v = json.loads(t[k] or '[]')
            if v:
                out.append(f'{label}：' + '、'.join(v))
        out.append('命题：\n' + (t['statement'] or ''))
        for k, label in (('plain', '说明'), ('brief', '简介')):
            v = t[k]
            try:
                d = json.loads(v)
                v = d.get('zh') or d.get('en') or '' if isinstance(d, dict) else v
            except Exception:
                pass
            if v and v != t['id']:
                out.append(f'{label}：{v[:2500]}')
        for x in reversed(h.q('SELECT * FROM notes WHERE task_id=? ORDER BY id DESC LIMIT 10', t['id'])):
            out.append(f"笔记 {time.strftime('%m-%d %H:%M', time.localtime(x['ts']))} {x['session']} [{x['kind']}]：{x['text']}")
        c = h.one('SELECT * FROM claims WHERE task_id=?', t['id'])
        if c:
            out.append(f"工作目录：{c['dir']}")
        return '\n'.join(out)

    def quota_line(self, desk):
        h = self.h
        used, wait = len(h.usage(desk)), h.next_slot(desk)
        ahead = len(h.ordered(desk))
        return (f"[配额] {desk} 近一小时已交 {used}/{h.setting('quota')}，队列里还有 {ahead} 条"
                + (f'，下一个名额 {int(wait // 60) + 1} 分钟后' if wait else ''))

    def take(self, a):
        t, wd, entry = self.h.take(a['id'], a['session'], a.get('long'), a.get('force'), a.get('refute'), a.get('bare'))
        if a.get('bare'):
            return 0, f"已认领 {t['id']}（没有建目录）\n{self.h.rival_line(t['id'])}", {'id': t['id'], 'dir': str(wd), 'entry': None}
        plan = '\n攻关题：先在工作目录写 PLAN.md，每完成一个模块用 gbhub note 记一次。' if a.get('long') else ''
        text = (f"已认领 {t['id']}\n工作目录：{wd}\n证明文件：{entry}\n{self.quota_line(t['desk'])}\n\n{self._show(t['id'])}{plan}"
                + (f"\n\n写完后运行：gbhub check {t['id']} --submit" if self.h.setting('submit_enabled') else
                   f"\n\n写完后运行：gbhub check {t['id']} --submit\nGDHub 现在暂停了上传：提交会留在队列里，恢复后自动上传"))
        return 0, text, {'id': t['id'], 'dir': str(wd), 'entry': str(entry)}

    def where(self, a):
        """Facts gbhub check needs before compiling. It never blocks a compile because of a rival."""
        t = self.h.get_task(a['id'])
        c = self.h.one('SELECT * FROM claims WHERE task_id=?', t['id'])
        self.h.touch(t['id'])
        kind = 'refute' if c and Path(c['dir']).name == 'refute' else 'prove'
        entry = None
        f = self.h.data / 'prep' / f"{t['id']}.{kind}.json"
        if c and c['dir'] and f.exists():
            entry = str(Path(c['dir']) / json.loads(f.read_text(encoding='utf-8'))['gap']['file'])
        return 0, self.h.rival_line(t['id']), {'id': t['id'], 'desk': t['desk'], 'dir': c and c['dir'], 'entry': entry,
                                               'kind': c['kind'] if c else 'snipe', 'store': str(self.h.builder.live_dir) if self.h.builder else None}

    def deps(self, a):
        """State of the platform modules a file imports; missing ones are put at the head of the build queue."""
        if not self.h.builder or not self.h.builder.tree:
            return 0, '', {m: 'unknown' for m in a['mods']}
        return 0, '', self.h.builder.ask(a['mods'], a.get('kind') or 'snipe')

    def closure(self, a):
        """Every platform module these need, themselves included. No data while a fresh hub has not read main yet."""
        b = self.h.builder
        if not b or not b.tree:
            return 0, '', None
        with b.lock:
            try:
                return 0, '', b.closure(a['mods'])
            except build.Cold:
                b.cold.update(a['mods'])
                return 1, '依赖文件还在下载，一分钟后再试', None

    def build(self, a):
        st = self.deps(a)[2]
        word = {'ready': '已编好', 'building': '正在编', 'waiting': '已排队', 'failed': '编译失败', 'unknown': '主干上没有这个模块'}
        lines = []
        for m, s in st.items():
            lines.append(f'{m}  {word[s]}')
            if s == 'failed':
                bad = [x for x in self.h.builder.closure([m]) if self.h.builder.failed(x)]
                lines += [f"  {x}：{self.h.builder.mods[x]['err'][:400]}" for x in bad[:3]]
        if a.get('retry'):
            for m in a['mods']:
                if m in self.h.builder.cold:
                    continue
                for x in self.h.builder.closure([m]):
                    if self.h.builder.failed(x):
                        self.h.builder.mods[x]['tries'] = 0
        return 0, '\n'.join(lines), st

    def slot(self, a):
        n = self.h.slots.acquire(a['kind'], int(a['pid']), a.get('label') or '', min(float(a.get('timeout') or 50), 55))
        return 0, '', {'slot': n, 'state': None if n else self.h.slots.state()}

    def unslot(self, a):
        self.h.slots.release(int(a['slot']), int(a['pid']))
        return 0, '', None

    def built(self, a):
        self.h.x('INSERT INTO builds(task_id,ts,secs,ok,file) VALUES(?,?,?,?,?)', a['id'], self.h.clock(), a['secs'], int(a['ok']), a['file'])
        self.h.touch(a['id'])
        return 0, self.h.rival_line(a['id']) + self.h.unread(task=a['id']), None

    def submit(self, a):
        qid = self.h.enqueue(a['id'], a.get('bundle'), a.get('session'), a.get('replace'), a.get('kind'),
                             bool(a.get('now')), a.get('when'))
        e = self.h.one('SELECT * FROM queue WHERE id=?', qid)
        pos = next((i for i, r in enumerate(self.h.ordered(e['desk']), 1) if r['id'] == qid), 0)
        text = f"校验通过，已入队。{e['desk']} 台排第 {pos}。\n{self.quota_line(e['desk'])}\n{self.h.rival_line(e['task_id'])}"
        if e['state'] == 'armed':
            text = f"校验通过，已备好。{e['reason']}，一合并就立刻上传，不排队。\n{self.h.rival_line(e['task_id'])}"
            odd = [m for m in json.loads(e['wait_for']) if not self.h.one('SELECT 1 a FROM tasks WHERE module=?', m)]
            if odd:
                text += '\n注意：题库里没有题叫这个模块名，请核对拼写：' + '、'.join(odd)
        elif e['urgent']:
            text = f"校验通过，不排队，正在上传。\n{self.h.rival_line(e['task_id'])}"
        if not self.h.setting('submit_enabled'):
            text += '\n注意：GDHub 现在暂停了上传，这条会留在队列里，恢复后自动上传。'
        text += self.h.unread(a.get('session'), e['task_id'])
        return 0, text, {'queue_id': qid}

    def status(self, a):
        h = self.h
        if a.get('id'):
            t = h.get_task(a['id'])
            rows = h.q('SELECT * FROM queue WHERE task_id=? ORDER BY id DESC LIMIT 5', t['id'])
            head = [self._row(t), h.rival_line(t['id'])]
        else:
            rows = h.q("SELECT * FROM queue WHERE (?='' OR session=?) ORDER BY id DESC LIMIT 25", a.get('session') or '', a.get('session') or '')
            cl = h.q("SELECT * FROM claims WHERE (?='' OR session=?) ORDER BY created DESC", a.get('session') or '', a.get('session') or '')
            b = (h.kv('beat') or {}).get('task') if (h.kv('beat') or {}).get('on') else None
            y = h.kv('sync') or {}
            sync = f"题库：正在首次或例行同步 {y.get('off')}/{y.get('total')}" if y.get('phase', 'idle') != 'idle' else '题库：已同步完'
            head = [h.beat_line(), sync, f"认领 {len(cl)} 道"] + [f"  {c['task_id']}  {c['session']}  {ago(c['active'], h.clock())}前有活动" + ('  挂着心跳' if c['task_id'] == b else '') for c in cl]
        lines = [f"  #{r['id']} {r['task_id']} {STATE_WORD.get(r['state'], r['state'])}"
                 + (f" {int(r['awarded'] or 0)} 分" if r['state'] == 'accepted' else '') + (f"：{r['reason'].removeprefix('等合并：')}" if r['reason'] else '') for r in rows]
        tail = ['GDHub 队列：'] + lines if lines else ['GDHub 队列里没有提交']
        mine = h.q("SELECT * FROM subs WHERE handle=? AND (?='' OR task_id=?) AND (?<>'' OR created_at>?) ORDER BY created_at DESC LIMIT 15",
                   h.handle, *[t['id'] if a.get('id') else ''] * 3, h.clock() - 86400)
        if mine and not a.get('session'):
            tail += ['我们账号在平台上的提交（包括走旧队列的）：'] + [
                f"  {ago(r['created_at'], h.clock())}前 {r['task_id']} {STATE_WORD.get(r['state'], r['state'])}"
                + (f" {int(r['points'] or 0)} 分" if r['state'] == 'accepted' else '') for r in mine]
        return 0, '\n'.join(head + tail), None

    def note(self, a):
        t = self.h.get_task(a['id'])
        self.h.note(t['id'], a['text'], a.get('session'))
        return 0, '已记录。' + self.h.rival_line(t['id']) + self.h.unread(a.get('session'), t['id']), None

    def say(self, a):
        woke = self.h.say(a['text'], a['session'], a.get('task'))
        return 0, ('已发出，叫醒了：' + '、'.join(woke) if woke else '已发出。没有 @ 到在线的 session，别人下次有事件时才会看到') + self.h.unread(a['session']), None

    def user_say(self, a):
        """From the window or the phone only: agents are told that this is the user speaking."""
        self.h.say(a['text'], None, a.get('task'))
        return 0, '', None

    def chat(self, a):
        rows = self.h.messages(a.get('task'), max(1, min(int(a.get('limit') or 30), 200)))
        return 0, '\n'.join(f"{time.strftime('%m-%d %H:%M', time.localtime(m['ts']))} " + (f"{m['task_id']} " if m['task_id'] else '')
                            + ('用户' if m['user'] else f"agent {m['who']}") + '：' + m['text'].replace('\n', '\n    ') for m in rows) or '还没有消息', None

    def drop(self, a):
        return 0, f"已放弃 {self.h.drop(a['id'], a.get('why'), a.get('session'))}，原因已记入题库", None

    def subs(self, a):
        h = self.h
        rows = h.q('SELECT * FROM subs ORDER BY created_at DESC LIMIT 400')
        rows = [r for r in rows if (not a.get('desk') or r['desk'] == a['desk']) and (not a.get('pending') or r['state'] not in FINAL)][:30]
        return 0, '\n'.join(f"{ago(r['created_at'], h.clock())}前  {r['task_id']}  {r['handle']}  {r['state']}  {int(r['points'] or 0)} 分" for r in rows) or '没有', None

    def cancel(self, a):
        t = self.h.get_task(a['id'])
        e = self.h.one("SELECT * FROM queue WHERE task_id=? AND state<>'replaced' ORDER BY id DESC LIMIT 1", t['id'])
        if not e:
            raise HubError(f"{t['id']} 没有在排队")
        self.queue_action({'queue_id': e['id'], 'action': 'cancel'})
        return 0, f"已取消 {t['id']} 的排队，认领还在", None

    def queue_action(self, a):
        e = self.h.one('SELECT * FROM queue WHERE id=?', a['queue_id'])
        act = a['action']
        if not e:
            raise HubError('没有这条提交')
        if act == 'cancel' and e['state'] in ('queued', 'armed'):
            n = self.h.x("UPDATE queue SET state='cancelled' WHERE id=? AND state IN ('queued','armed')", e['id']).rowcount
        elif act == 'pin' and e['state'] == 'queued':
            n = self.h.x("UPDATE queue SET pinned=1-pinned WHERE id=? AND state='queued'", e['id']).rowcount
        elif act == 'retry' and e['state'] in ('failed', 'cancelled'):
            n = self.h.x("UPDATE queue SET state='queued',tries=0,next_try=0,reason='' WHERE id=? AND state IN ('failed','cancelled')", e['id']).rowcount
        else:
            n = 0
        if not n:
            raise HubError(f"这条现在是“{STATE_WORD.get(e['state'], e['state'])}”，不能这样操作")
        self.h.wake_queue.set()
        self.h.bump()
        return 0, '好了', None

    def account(self, a):
        x, act = self.h.account, a.get('action')
        if act in ('github', 'platform'):
            tool = {'github': 'gh', 'platform': 'goldbach-cli'}[act]
            if x.tools.get(tool) is False:
                raise HubError(f'还没有安装 {tool}，装好后点“重新检查”')
            if act == 'platform' and not x.github:
                raise HubError('请先登录 GitHub')
            if not x.start(act):
                raise HubError('已经有一个登录在进行中')
        elif act == 'use':
            if not x.other():
                raise HubError('不需要切换')
            busy = self.h.q("SELECT id FROM queue WHERE state IN ('queued','armed','uploading','uncertain','uploaded')")
            if busy:
                raise HubError(f'还有 {len(busy)} 条提交属于 {self.h.handle}，处理完或取消后再切换账号')
            x.use(x.github)
        elif act == 'cancel':
            x.cancel()
        elif act == 'check':
            x.check()
        else:
            raise HubError('没有这个操作')
        return 0, '好了', None

    def phone(self, a):
        """The window's page about the phone. Not reachable from the phone itself."""
        try:
            if a.get('action') in ('on', 'off'):
                phone.switch(a['action'] == 'on')
            return 0, '', phone.state()
        except phone.PhoneError as e:
            raise HubError(str(e))

    def setting(self, a):
        if a.get('key') == 'submit_enabled' and float(a.get('value') or 0) and old_queue_running():
            raise HubError('旧提交队列 tools/other-submit-queue.py 还在运行。两个队列同时开会重复提交，请先停掉旧的。')
        if a.get('key'):
            self.h.set_setting(a['key'], a.get('value'))
            if a['key'] == 'prebuild' and not self.h.setting('prebuild') and self.h.slots:
                self.h.slots.stop_prebuilds()
        return 0, '\n'.join(f'{k} = {self.h.setting(k)}' for k in DEFAULTS), None


def old_queue_running():
    import subprocess
    r = subprocess.run(['powershell', '-NoProfile', '-Command',
                        "(Get-CimInstance Win32_Process -Filter \"Name like 'python%'\").CommandLine"],
                       capture_output=True, text=True, errors='replace', timeout=30, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    if r.returncode:
        raise HubError('没能确认旧提交队列是否已停，没有开启提交')
    return 'other-submit-queue.py' in r.stdout


def lite(d):
    """Cut the state down to what the phone page shows."""
    d['counts'] = dict(new=len(d['new']), pending=len(d['pending']), done=len(d['done']))
    for x in d['new']:
        x['plain'] = x['plain'][:140]
    ours = lambda x: x['ours'] or x['watched']  # noqa: E731
    d['new'] = d['new'][:60]
    d['pending'] = sorted(d['pending'], key=lambda x: not ours(x))[:40]
    d['done'] = [x for x in d['done'] if ours(x)][:30] + [x for x in d['done'] if not ours(x)][:30]
    d['events'] = d['events'][:40]
    d['messages'] = d['messages'][-50:]
    d.pop('account', None)  # signing in happens at the computer only
    d.pop('rising', None)
    if d.get('build'):
        d['build']['failed'] = len(d['build']['failed'])


STATIC = {'icon.png': 'image/png', 'manifest.json': 'application/manifest+json', 'index.css': 'text/css; charset=utf-8',
          'index.js': 'text/javascript; charset=utf-8', 'phone.css': 'text/css; charset=utf-8', 'phone.js': 'text/javascript; charset=utf-8'}


def make_server(hub, port, on_quit=lambda: None):
    cmds = Commands(hub)

    class Handler(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'

        def log_message(self, *a):
            pass

        def reply(self, code, body, ctype='application/json; charset=utf-8'):
            b = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode()
            small = len(b) > 2000 and 'gzip' in self.headers.get('Accept-Encoding', '') and ctype != 'image/png'
            if small:
                b = gzip.compress(b, 5)
            self.send_response(code)
            if small:
                self.send_header('Content-Encoding', 'gzip')
            self.send_header('Content-Type', ctype)
            self.send_header('Content-Length', str(len(b)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Content-Security-Policy', "default-src 'self' 'unsafe-inline'; frame-ancestors 'none'")
            self.end_headers()
            self.wfile.write(b)

        def host_ok(self):
            """Local programs, or the owner's own devices through `tailscale serve`, which sets the login header itself."""
            self.remote = False
            host = self.headers.get('Host')
            if host in (f'127.0.0.1:{self.server.server_port}', f'localhost:{self.server.server_port}'):
                return 'Tailscale-User-Login' not in self.headers and 'X-Forwarded-For' not in self.headers
            try:
                p = json.loads((HUB / 'config.json').read_text(encoding='utf-8')).get('phone') or {}
            except (OSError, ValueError):
                return False
            self.remote = bool(p.get('host') and p.get('login') and host == p['host'] and self.headers.get('Tailscale-User-Login') == p['login'])
            return self.remote

        def do_GET(self):
            if not self.host_ok():
                return self.reply(403, {'error': 'host'})
            u = urllib.parse.urlparse(self.path)
            if u.path == '/m' or u.path == '/' and self.remote:
                return self.reply(200, (HUB / 'web/phone.html').read_bytes(), 'text/html; charset=utf-8')
            if u.path[1:] in STATIC:
                return self.reply(200, (HUB / 'web' / u.path[1:]).read_bytes(), STATIC[u.path[1:]])
            if u.path == '/':
                return self.reply(200, (HUB / 'web/index.html').read_bytes(), 'text/html; charset=utf-8')
            if u.path == '/api/ping':
                return self.reply(200, {'hub': 'goldbach', 'pid': os.getpid()})
            if u.path == '/api/state':
                since = int(urllib.parse.parse_qs(u.query).get('since', ['-1'])[0])
                with hub.cv:
                    if since == hub.rev:
                        hub.cv.wait(15)
                d = hub.state()
                if hub.builder:
                    d['slots'], d['build'] = hub.slots.state(), hub.builder.state()
                if hub.account:
                    d['account'] = hub.account.state()
                if 'lite' in u.query:
                    lite(d)
                return self.reply(200, d)
            self.reply(404, {'error': 'not found'})

        def refuse(self, why):
            self.close_connection = True
            self.connection.settimeout(5)
            self.rfile.read(min(int(self.headers.get('Content-Length') or 0), 1 << 20))  # closing on unread data drops the answer
            self.reply(403, {'error': why})

        def do_POST(self):
            # A web page cannot set this header cross-origin without a preflight, which this server never grants.
            if not self.host_ok() or self.headers.get('X-Gbhub') != '1':
                return self.refuse('forbidden')
            if self.remote and self.path not in ('/api/setting', '/api/queue_action', '/api/user_say'):
                return self.refuse('not from the phone')
            n = int(self.headers.get('Content-Length') or 0)
            if n > 1 << 20:
                return self.reply(413, {'error': 'too large'})
            name = self.path.removeprefix('/api/')
            try:
                a = json.loads(self.rfile.read(n) or b'{}')
                if name == 'quit':
                    self.reply(200, {'code': 0, 'text': 'GDHub 正在退出'})
                    return on_quit()
                fn = getattr(cmds, name, None)
                if name.startswith('_') or not callable(fn):
                    return self.reply(404, {'code': 2, 'text': f'没有这个命令：{name}'})
                code, text, data = fn(a)
            except HubError as e:
                code, text, data = e.code, str(e), None
            except RateLimited:
                code, text, data = 2, '平台正在限流（429），稍后再试', None
            except KeyError as e:
                code, text, data = 2, f'缺少参数：{e}', None
            except Exception as e:
                code, text, data = 2, f'GDHub 内部错误：{e}', None
                traceback.print_exc()
            try:
                self.reply(200, {'code': code, 'text': text, 'data': data})
            except OSError:
                pass

    class Server(ThreadingHTTPServer):
        allow_reuse_address = False  # on Windows, True would let a second hub share the port
        daemon_threads = True

        def handle_error(self, request, client_address):
            if not isinstance(sys.exc_info()[1], ConnectionError):  # a client that went away is normal
                super().handle_error(request, client_address)
    return Server(('127.0.0.1', port), Handler)


def main():
    cfg = config()
    port = int(os.environ.get('GBHUB_PORT') or cfg['port'])
    data = os.environ.get('GBHUB_DATA') or HUB / 'data'
    done = threading.Event()
    box = {}
    try:  # take the port before opening the database, so a second copy changes nothing
        import socket
        probe = socket.socket()
        probe.bind(('127.0.0.1', port))
        probe.close()
    except OSError:
        print('GDHub 已经在运行')
        return 3
    hub = Hub(data, Gateway(), cfg.get('handle') or '')
    hub.account = account.Account(hub, HUB / 'config.json')
    hub.gw.on_expired = hub.account.expired
    hub.slots, hub.repo = build.Slots(), build.Repo()
    hub.builder = build.Builder(hub, hub.slots, HUB / 'olean')
    srv = make_server(hub, port, done.set)
    box['run'] = Runner(hub)
    box['run'].start()
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    print(f'GDHub 已启动：http://127.0.0.1:{port}', flush=True)
    try:
        while not done.wait(1):
            pass
    except KeyboardInterrupt:
        pass
    box['run'].stop.set()
    hub.closing.set()
    hub.builder.closing.set()
    for s in list(hub.slots.held.values()):
        if s['stop']:
            s['stop'].set()
    box['run'].pool.shutdown(wait=True)  # let a running upload finish recording its result
    srv.shutdown()
    return 0


if __name__ == '__main__':
    sys.exit(main())
