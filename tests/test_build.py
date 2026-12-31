"""python -m unittest test_build   (temporary git repository; the compiler is a stand-in except in Limits)"""
import json, os, subprocess, sys, tempfile, threading, time, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from goldbach_hub import build, leanrun  # noqa: E402
from test_hub import Base as HubBase  # noqa: E402
ME = os.getpid()


class SlotTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.gb, self.commit, self.dead = 60, 999, set()
        self.s = self.make()

    def make(self, n=5):
        return build.Slots(self.tmp.name, free=lambda: (self.gb, self.commit), alive=lambda p: p not in self.dead, n=n)

    def get(self, kind, pid, stop=None):
        return self.s.acquire(kind, pid, f'{kind}{pid}', 0, stop)

    def test_two_slots_stay_free_for_snipes(self):
        self.s.max_prebuild = 9
        self.assertEqual([bool(self.get('prebuild', 10 + i)) for i in range(4)], [True] * 3 + [False])
        self.s.wait.clear()
        self.assertTrue(self.get('snipe', 1) and self.get('snipe', 2))
        self.assertIsNone(self.get('snipe', 3))

    def test_long_gets_its_two_even_when_snipes_fill_the_machine(self):
        for i in range(3):
            self.get('snipe', i + 1)
        self.assertTrue(self.get('long', 10) and self.get('long', 11))

    def test_waiting_snipe_stops_the_youngest_prebuild_and_gets_its_slot(self):
        old, young = threading.Event(), threading.Event()
        a = self.get('prebuild', ME, old)
        self.s.held[a]['at'] -= 100
        b = self.get('prebuild', ME + 1, young)
        for i in range(3):
            self.get('snipe', i + 1)
        got = []
        t = threading.Thread(target=lambda: got.append(self.s.acquire('snipe', 9, 'x', 5)))
        t.start()
        self.assertTrue(young.wait(3))
        self.assertFalse(old.is_set())
        self.s.release(b, ME + 1)
        t.join(5)
        self.assertEqual(got, [b])

    def test_switching_off_stops_running_prebuilds_only(self):
        a, b = threading.Event(), threading.Event()
        self.get('prebuild', ME, a)
        self.get('snipe', ME + 1, b)
        self.s.stop_prebuilds()
        self.assertEqual((a.is_set(), b.is_set()), (True, False))

    def test_prebuild_waits_behind_agents(self):
        for i in range(5):
            self.get('snipe', i + 1)
        self.get('long', 20)
        self.s.release(1, 1), self.s.release(2, 2), self.s.release(3, 3)
        self.assertIsNone(self.get('prebuild', 30))
        self.assertTrue(self.get('long', 20))

    def test_low_memory_blocks_and_counts_fresh_compiles(self):
        self.gb = 5
        self.assertIsNone(self.get('snipe', 1))
        self.gb = 10
        self.assertTrue(self.get('snipe', 1))
        self.assertIsNone(self.get('long', 2) and self.get('long', 3))

    def test_commit_left_is_reserved_for_starting_compiles(self):
        self.commit = 19
        self.assertTrue(self.get('snipe', 1))
        self.assertIsNone(self.get('snipe', 2))

    def test_dead_program_loses_its_slot(self):
        a = self.get('snipe', 77)
        self.dead.add(77)
        self.s.reap()
        self.assertFalse((self.s.dir / f'slot{a}').exists())

    def test_hub_restart_keeps_live_compiles_and_frees_the_rest(self):
        a, b, c = self.get('snipe', 50), self.get('snipe', 51), self.get('prebuild', ME)
        self.dead.add(51)
        self.s = self.make()
        self.assertEqual(set(self.s.held), {a})
        self.assertFalse((self.s.dir / f'slot{b}').exists() or (self.s.dir / f'slot{c}').exists())

    def test_shares_slots_with_tcheck_script(self):
        for i in (1, 2):
            d = self.s.dir / f'slot{i}'
            d.mkdir()
            (d / 'pid').write_text('1')
        self.assertEqual(self.get('snipe', 5), 3)
        self.assertEqual(self.s.state()['free'], 2)
        self.s.release(3, 6)  # someone else's pid must not free it
        self.assertEqual(self.s.state()['free'], 2)


def git(d, *a):
    return subprocess.run(['git', '-C', d, '-c', 'user.name=t', '-c', 'user.email=t@t', *a], check=True, capture_output=True, text=True).stdout


class FakeRepo(build.Repo):
    def fetch(self):
        pass

    def rev(self):
        return self.git('rev-parse', 'HEAD').strip()


class Read(build.Builder):
    """Has read every file as soon as it follows main; the partial clone test covers the rest."""
    def sync(self):
        super().sync()
        self.warm(self.tree, list(self.tree))


class Build(HubBase):
    def setUp(self):
        super().setUp()
        self.r = self.tmp.name.replace('\\', '/') + '/repo'
        os.makedirs(self.r)
        git(self.r, 'init', '-q', '-b', 'main')
        self.legacy = Path(self.tmp.name) / 'legacy'
        self.log, self.bad, self.gate = [], set(), None
        self.hub.x("INSERT INTO kv VALUES('set.prebuild','1')")
        self.commit(A='import Mathlib', B='/- import Conjectures.No -/\nimport Conjectures.A', C='import Conjectures.B', D='import Mathlib')
        self.b = self.builder()
        self.b.merged = {m: self.now for m in self.b.tree}

    def builder(self):
        slots = build.Slots(self.tmp.name + '/slots', free=lambda: (60, 999))
        b = Read(self.hub, slots, self.tmp.name + '/store', FakeRepo(self.r), self.compile, self.tmp.name + '/base', {self.legacy: Path(self.r) / 'lean'})
        self.addCleanup(lambda: b.repo.cat and (b.repo.cat.kill(), b.repo.cat.wait(), b.repo.cat.stdin.close(), b.repo.cat.stdout.close()))
        b.sync()
        return b

    def commit(self, **mods):
        for m, text in mods.items():
            f = Path(self.r) / 'lean/Conjectures' / f'{m}.lean'
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(text + '\n', encoding='utf-8')
        git(self.r, 'add', '.')
        git(self.r, 'commit', '-qm', 'x')

    def compile(self, file, path, args, log, low, stop):
        m = Path(file).stem
        self.log.append(m)
        if self.gate:
            self.gate(m, stop)
        if stop.is_set():
            return 1, '', 'stopped'
        if m in self.bad:
            return 1, 'error: broken', ''
        Path(args[1]).write_text(Path(file).read_text())
        return 0, '', ''

    def drain(self, b=None):
        b, out = b or self.b, []
        while job := b.next():
            out.append((job[0][-1], b.work(*job)))
        return out

    def test_missing_files_are_downloaded_together_and_outside_the_lock(self):
        for k in ('uploadpack.allowFilter', 'uploadpack.allowAnySHA1InWant'):
            git(self.r, 'config', k, 'true')
        part = self.r + '-partial'
        git(self.r, 'clone', '-q', '--no-checkout', '--filter=blob:none', 'file:///' + self.r, part)
        slots = build.Slots(self.tmp.name + '/slots2', free=lambda: (60, 999))
        b = build.Builder(self.hub, slots, self.tmp.name + '/store2', FakeRepo(part), self.compile, self.tmp.name + '/base', {})
        self.addCleanup(lambda: b.repo.cat and (b.repo.cat.kill(), b.repo.cat.wait(), b.repo.cat.stdin.close(), b.repo.cat.stdout.close()))
        self.hub.x('DELETE FROM blob_imports')
        b.sync()
        got, real = [], b.repo.download

        def download(shas):
            free = []
            th = threading.Thread(target=lambda: free.append(b.lock.acquire(timeout=0.2)) or free[0] and b.lock.release())
            th.start(), th.join()
            got.append((len(shas), free[0]))
            real(shas)
        b.repo.download = download
        self.assertEqual(b.ask(['Conjectures.C']), {'Conjectures.C': 'waiting'})
        self.assertIsNone(b.next())
        self.assertEqual(got, [])  # nothing is downloaded while the lock is held
        b.warm()
        self.assertEqual(got, [(3, True)])  # C, B and A in one download; D has the same text as A
        self.assertEqual([m[-1] for m, _ in self.drain(b)][:3], ['A', 'B', 'C'])
        self.assertEqual(b.ask(['Conjectures.C']), {'Conjectures.C': 'ready'})
        self.assertFalse(b.cold)

    def test_a_busy_builder_holds_nobody_up(self):
        self.b.state()
        go, held = threading.Event(), threading.Event()
        th = threading.Thread(target=lambda: self.b.lock.acquire() and (held.set(), go.wait(20), self.b.lock.release()))
        th.start(), held.wait(5)
        t = time.time()
        try:
            self.assertEqual(self.b.state()['rev'], self.b.rev[:9])
            with self.assertRaises(TimeoutError):
                self.b.missing(['Conjectures.C'])
        finally:
            go.set(), th.join()
        self.assertLess(time.time() - t, 5)

    def test_dependencies_first_then_only_what_changed(self):
        self.assertEqual(self.b.ask(['Conjectures.C']), {'Conjectures.C': 'waiting'})
        self.drain()
        self.assertEqual(self.log[:3], ['A', 'B', 'C'])
        tree, self.b.tree = self.b.tree, {}
        self.assertEqual(self.b.ask(['Conjectures.C']), {'Conjectures.C': 'waiting'})  # main has not been read yet
        self.b.tree = tree
        self.assertEqual(self.b.ask(['Conjectures.C', 'Conjectures.Zz']), {'Conjectures.C': 'ready', 'Conjectures.Zz': 'unknown'})
        self.log.clear()
        self.commit(B='import Conjectures.A\n-- new')
        self.b.sync()
        self.assertFalse(self.b.path('Conjectures.C').exists())  # stale dependents go at once
        self.assertTrue(self.b.path('Conjectures.A').exists())
        self.drain()
        self.assertEqual(self.log, ['B', 'C'])
        self.log.clear()
        self.drain(self.builder())  # a restart keeps everything
        self.assertEqual(self.log, [])

    def test_two_failures_then_wait_for_a_change(self):
        self.bad.add('A')
        self.b.ask(['Conjectures.B'])
        self.drain()
        self.assertEqual(self.log.count('A'), 2)
        self.assertNotIn('B', self.log)
        self.assertEqual(self.b.ask(['Conjectures.B'])['Conjectures.B'], 'failed')
        self.bad.clear()
        self.commit(A='import Mathlib\n-- fixed')
        self.b.sync()
        self.b.ask(['Conjectures.B'])
        self.drain()
        self.assertIn('B', self.log)

    def test_aborted_prebuild_is_requeued_and_not_a_failure(self):
        self.gate = lambda m, stop: stop.set() if self.log.count(m) == 1 else None
        res = self.drain()
        self.assertEqual([r for m, r in res if m == 'A'], ['aborted', 'ok'])
        self.assertEqual(self.b.mods['Conjectures.A']['tries'], 1)

    def test_change_during_a_compile_is_not_stored(self):
        def gate(m, stop):
            if m == 'A' and self.log.count('A') == 1:
                self.commit(A='import Mathlib\n-- v2')
                self.b.sync()
        self.gate = gate
        res = self.drain()
        self.assertEqual([r for m, r in res if m == 'A'], ['changed', 'ok'])
        self.assertIn('v2', self.b.path('Conjectures.A').read_text())

    def test_order_agent_then_new_tasks_then_merged(self):
        self.commit(E='import Mathlib', F='import Mathlib', G='import Mathlib')
        self.b.sync()
        self.b.merged = {'Conjectures.G': self.now}
        self.task(1, imports=['Conjectures.F'])
        self.hub.poll_tasks()
        self.b.ask(['Conjectures.E'])
        self.drain()
        self.assertEqual(self.log[:3], ['E', 'F', 'G'])

    def test_adopts_only_fresh_old_output(self):
        for m, t in (('A', 3600), ('B', 7200), ('D', -3600)):
            f = self.legacy / 'Conjectures' / f'{m}.olean'
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text('old')
            os.utime(f, (time.time() - 90,) * 2)
        self.b.ctime = {'Conjectures.A': time.time() - 9000, 'Conjectures.B': time.time() - 9000, 'Conjectures.C': 0, 'Conjectures.D': time.time() - 60}
        self.b._fresh.clear()
        os.utime(Path(self.r) / 'lean/Conjectures/A.lean', (time.time() - 600,) * 2)  # same text: this time counts
        for m in 'BCD':  # different text: fall back to the commit time
            (Path(self.r) / f'lean/Conjectures/{m}.lean').write_text('other')
        self.assertEqual(dict(self.drain()), {'A': 'adopted', 'B': 'adopted', 'C': 'ok', 'D': 'ok'})

    def test_shallow_history_does_not_look_freshly_merged(self):
        self.commit(E='import Mathlib')
        real = self.b.repo.times
        self.b.repo.times = lambda rev: {m: self.now - (10 if m.endswith('E') else 500) for m in real(rev)}
        self.b.tree, self.b.rev = {}, None
        self.b.sync()
        self.assertEqual(set(self.b.merged), {'Conjectures.E'})

    def test_merge_check_on_a_real_repository(self):
        up, down = Path(self.tmp.name) / 'up', Path(self.tmp.name) / 'down'
        git = lambda d, *a: subprocess.run(['git', '-C', str(d), '-c', 'user.name=t', '-c', 'user.email=t', *a], check=True, capture_output=True)  # noqa: E731
        up.mkdir()
        git(up, 'init', '-q', '-b', 'main')
        git(up, 'commit', '-q', '--allow-empty', '-m', 'x')
        subprocess.run(['git', 'clone', '-q', str(up), str(down)], check=True, capture_output=True)
        r = build.Repo(down)
        self.assertEqual(r.merged(r.remote_head(), {'Conjectures.A'}), set())
        (up / 'lean/Conjectures').mkdir(parents=True)
        (up / 'lean/Conjectures/A.lean').write_text('x')
        git(up, 'add', '.')
        git(up, 'commit', '-q', '-m', 'y')
        self.assertEqual(r.merged(r.remote_head(), {'Conjectures.A', 'Conjectures.B'}), {'Conjectures.A'})

    def test_new_task_notice_says_whether_imports_are_built(self):
        self.hub.builder = self.b
        t = lambda *m: {'imports': json.dumps(m)}  # noqa: E731
        self.assertIn('缺 3 个', self.hub.deps_note(t('Conjectures.C')))
        self.drain()
        self.assertIn('已编好', self.hub.deps_note(t('Conjectures.C', 'Mathlib')))
        self.assertIn('缺 1 个', self.hub.deps_note(t('Conjectures.Nope')))
        self.assertEqual(self.hub.deps_note(t('Mathlib')), '')
        self.assertEqual(self.hub.deps_note({'imports': 'broken'}), '')

    def test_modules_named_in_a_brief_are_built_first(self):
        self.commit(ShortSigned='import Mathlib', **{'Goldbach/AtgBudget': 'import Mathlib', 'Goldbach/AtgShort': 'import Mathlib', 'Goldbach/Mine': 'import Mathlib'})
        self.b.sync()
        self.b.merged = {}
        t = dict(imports='[]', module='Conjectures.Goldbach.Mine', brief='import Conjectures.Goldbach.AtgBudget\n优先复用AtgShort、AtgNope 和 Mine。Use ShortSigned.')
        self.assertEqual(self.b.named(t), ['Conjectures.Goldbach.AtgBudget', 'Conjectures.Goldbach.AtgShort'])
        self.hub.builder = self.b
        self.assertIn('缺 2 个', self.hub.deps_note(t))
        self.hub.x("INSERT INTO tasks(id,desk,status,full,opened_at,imports,brief,module) VALUES('L-x','goldbach','open',1,?,?,?,?)", self.now, '[]', t['brief'], t['module'])
        self.b.dirty = True
        self.assertEqual({m.split('.')[-1] for m, n in self.b.plan() if n == 1}, {'AtgBudget', 'AtgShort'})

    def test_prebuilds_leave_threads_for_agents(self):
        self.commit(**{f'P{i}': 'import Mathlib' for i in range(6)})
        self.b.sync()
        self.b.merged = {m: self.now for m in self.b.tree}
        got = [self.b.next() for _ in range(5)]
        self.assertEqual(sum(g is not None for g in got), 3)
        free = next(m for m in self.b.tree if m.split('.')[-1][0] == 'P' and m not in self.b.busy)
        self.b.ask([free])
        self.assertEqual(self.b.next(), (free, 'snipe'))

    def test_switched_off_still_serves_agents(self):
        self.hub.set_setting('prebuild', 0)
        self.assertEqual(self.drain(), [])
        self.b.ask(['Conjectures.B'])
        self.drain()
        self.assertEqual(self.log, ['A', 'B'])

    LAKE = '''name = "conjectures"
[[lean_lib]]
name = "Conjectures"
globs = ["Conjectures.+"]

[[lean_lib]]
name = "Gln"
srcDir = "Migrated/x/gln"
roots = []
globs = ["Alpha.Core.+", "Alpha.Top"]
leanOptions = [{name = "autoImplicit", value = false}, {name = "maxSynthPendingDepth", value = %d}]
'''

    def lake(self, depth=3, **files):
        (Path(self.r) / 'lean').mkdir(exist_ok=True)
        (Path(self.r) / 'lean/lakefile.toml').write_text(self.LAKE % depth, encoding='utf-8')
        for rel, text in files.items():
            f = Path(self.r) / 'lean' / rel
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(text + '\n', encoding='utf-8')
        git(self.r, 'add', '.')
        git(self.r, 'commit', '-qm', 'x')

    def test_src_dir_libraries_get_their_import_names_and_options(self):
        self.args = {}
        run = self.compile
        self.b.run = lambda file, path, args, log, low, stop: (self.args.__setitem__(Path(file).stem, args[4:]), run(file, path, args, log, low, stop))[1]
        g = 'Migrated/x/gln/'
        self.lake(**{g + 'Alpha/Core/One.lean': 'import Mathlib', g + 'Alpha/Core/Deep/Two.lean': 'import Alpha.Core.One',
                     g + 'Alpha/Top.lean': 'import Alpha.Core.Deep.Two', g + 'Alpha/Stray.lean': 'import Mathlib',
                     'Conjectures/E.lean': 'import Alpha.Top\nimport Conjectures.A'})
        self.b.sync()
        self.b.merged = {}
        self.assertIn('Alpha.Core.Deep.Two', self.b.tree)
        self.assertNotIn('Alpha.Stray', self.b.tree)  # no glob of the library takes it, so Lean cannot import it
        self.assertEqual(self.b.ask(['Conjectures.E']), {'Conjectures.E': 'waiting'})
        self.drain()
        self.assertEqual(sorted(self.log), ['A', 'E', 'One', 'Top', 'Two'])
        self.assertTrue(self.log.index('One') < self.log.index('Two') < self.log.index('Top') < self.log.index('E'))
        opt = ['-DautoImplicit=false', '-DmaxSynthPendingDepth=3']
        self.assertEqual((self.args['One'], self.args['Top'], self.args['E'], self.args['A']), (opt, opt, [], []))
        self.assertTrue(self.b.path('Alpha.Core.Deep.Two').exists())
        self.assertEqual(self.b.ask(['Conjectures.E']), {'Conjectures.E': 'ready'})
        self.log.clear()
        self.lake(depth=4)  # new options: the library and what imports it are rebuilt, nothing else
        self.b.sync()
        self.b.ask(['Conjectures.E'])
        self.drain()
        self.assertEqual(sorted(self.log), ['E', 'One', 'Top', 'Two'])
        self.assertEqual(self.args['Two'], ['-DautoImplicit=false', '-DmaxSynthPendingDepth=4'])

    def test_a_broken_lakefile_leaves_the_old_names(self):
        self.lake(**{'lakefile.toml': 'not [ toml', 'Migrated/x/gln/Alpha/Top.lean': 'import Mathlib'})
        self.b.sync()
        self.assertIn('Migrated.x.gln.Alpha.Top', self.b.tree)
        self.assertNotIn('Alpha.Top', self.b.tree)
        self.assertIn('Conjectures.C', self.b.tree)


class Lakefile(unittest.TestCase):
    def test_options_and_globs_as_lake_reads_them(self):
        libs = build.lake_libs('''
[[lean_lib]]
name = "ResearchSupport"

[[lean_lib]]
name = "GRH"
srcDir = "Migrated/l/src"
globs = ["Lib.+", "New.*", "Main"]
roots = ["Main", "Statements"]
moreLeanArgs = ["--tstack=400000"]

[lean_lib.leanOptions]
autoImplicit = false
pp.unicode.fun = true
maxHeartbeats = 4000000
''')
        rs, grh = libs
        self.assertEqual((rs.src, grh.src), ('', 'Migrated/l/src'))
        self.assertTrue(rs.owns('ResearchSupport.GRHSource') and not rs.owns('ResearchSupportX'))
        self.assertEqual([grh.owns(m) for m in ('Lib', 'Lib.A.B', 'New', 'New.A', 'Main', 'Main.X', 'Statements.Y', 'Other')],
                         [False, True, True, True, True, True, True, False])
        self.assertEqual(grh.args, ['-DautoImplicit=false', '-Dpp.unicode.fun=true', '-DmaxHeartbeats=4000000', '--tstack=400000'])

    def test_platform_lakefile(self):
        """The real lakefile, when this computer has the platform repository."""
        try:
            libs = build.lake_libs(build.Repo().git('show', 'origin/main:lean/lakefile.toml'))
        except Exception as e:
            self.skipTest(f'no platform repository: {e}')
        gln = [x for x in libs if x.src == 'Migrated/constantterm/gln']
        if not gln:
            self.skipTest('the platform no longer has the GL(n) libraries')
        self.assertTrue(any(x.owns('AutomorphicForms.GeneralLinear.Background.X') for x in gln))
        self.assertTrue(all('-DautoImplicit=false' in x.args for x in gln))


class Limits(unittest.TestCase):
    """The real runner, with Python standing in for the compiler."""
    def go(self, code, **k):
        with tempfile.TemporaryDirectory() as d:
            f = d + '/x.py'
            Path(f).write_text('import sys,time\n' + code)
            real = subprocess.Popen
            try:
                subprocess.Popen = lambda cmd, **kw: real([sys.executable, cmd[-1]], **kw)
                return leanrun.run(f, [], **k)
            finally:
                subprocess.Popen = real

    def test_output_and_exit_code(self):
        self.assertEqual(self.go('print("hi"); sys.exit(3)')[::2], (3, ''))

    def test_memory_limit(self):
        rc, out, why = self.go('x=bytearray(400*2**20)\nprint("sur"+"vived")', mem_gb=0.2)
        self.assertNotIn('survived', out)
        self.assertTrue(rc)

    def test_time_limit(self):
        self.assertEqual(self.go('time.sleep(30)', minutes=0.01)[2], 'timeout')

    def test_stop(self):
        e = threading.Event()
        threading.Timer(0.5, e.set).start()
        self.assertEqual(self.go('time.sleep(30)', stop=e)[2], 'stopped')

    def test_imports(self):
        self.assertEqual(leanrun.imports_of('/- a /- b -/ import No -/\nmodule\npublic import A.B -- c\nimport C\n\nopen X\nimport Late'), ['A.B', 'C'])


if __name__ == '__main__':
    unittest.main()
