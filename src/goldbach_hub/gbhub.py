"""gbhub: command line for the local Goldbach hub. Standard library only.

Exit codes: 0 ok, 1 proof has errors, 2 usage or request error, 3 task closed, 4 hub not running, 5 imports still being built.
"""
import argparse, http.client, json, os, re, shutil, subprocess, sys, time

SRC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, SRC)  # bin/gbhub starts Python isolated from the folder of this file
HUB = os.path.dirname(SRC)
ROOT = os.path.dirname(HUB)
R = ROOT.replace('\\', '/')
DOWN = 'GDHub 未运行。请让用户双击 hub/GDHub.vbs 启动，或运行 python hub/src/goldbach_hub/app.py'


class Down(Exception):
    pass


def call(cmd, timeout=130, /, **a):
    port = int(os.environ.get('GBHUB_PORT') or json.load(open(os.path.join(HUB, 'config.json'), encoding='utf-8'))['port'])
    c = http.client.HTTPConnection('127.0.0.1', port, timeout=timeout)
    end = time.time() + float(os.environ.get('GBHUB_PATIENCE') or 15)  # a restarting hub is back within seconds
    while True:
        try:
            c.connect()
            break
        except OSError:
            if time.time() > end:
                raise Down
            time.sleep(0.5)
    try:
        c.request('POST', '/api/' + cmd, json.dumps(a), {'X-Gbhub': '1', 'Content-Type': 'application/json'})
        return json.loads(c.getresponse().read())
    except (OSError, http.client.HTTPException, ValueError) as e:
        return {'code': 2, 'text': f'和 GDHub 的连接中断，不确定命令是否已执行：{e}', 'data': None, 'lost': True}
    finally:
        c.close()


def show(r):
    if r['text']:
        print(r['text'], flush=True)
    return r['code']


def listen(a, forever):
    down = None
    while True:
        try:
            r = call('poll', 90, name=a.name, timeout=50)
        except Down:
            r = {'lost': True}
        if r.get('lost'):  # a restart of the hub must not lose the waiter
            down = down or time.time()
            if time.time() - down > 120:
                print(DOWN)
                return 4
            time.sleep(3)
            continue
        down = None
        if r['code']:
            return show(r)
        if r['text']:
            print(r['text'], flush=True)
            if not forever:
                print(f'处理完后重新在后台运行：gbhub wait {a.name}')
                return 0


def bash():
    for p in (r'C:\Program Files\Git\bin\bash.exe', shutil.which('bash') or ''):
        if os.path.exists(p):
            return p
    sys.exit('找不到 Git Bash')


def concise(out, limit=60):
    """Errors with their context, without the warnings."""
    keep, on, n = [], False, 0
    for l in out.splitlines():
        if re.search(r': (error|warning|info)(\([^)]*\))?:', l) or re.match(r'(error|warning)', l):
            on = 'error' in l.split(': ', 2)[1] if ': ' in l else l.startswith('error')
            n += on
        if on:
            keep.append(l)
    more = len(keep) - limit
    return n, '\n'.join(keep[:limit]) + (f'\n（还有 {more} 行，见完整日志）' if more > 0 else '')


def wait_deps(f, base, kind):
    """Wait a little for platform modules that are still being built. False: not ready yet."""
    from goldbach_hub import leanrun
    mods = [m for m in leanrun.imports_of(open(f, encoding='utf-8', errors='replace').read())
            if not os.path.exists(os.path.join(base, 'lean', *m.split('.')) + '.lean')
            and not os.path.exists(os.path.join(base, 'olean', *m.split('.')) + '.olean')]
    end, said = time.time() + 90, False
    while True:
        st = call('deps', mods=mods, kind=kind)['data'] or {}
        todo = [m for m, s in st.items() if s in ('waiting', 'building')]
        if not todo:
            return True
        if time.time() > end:
            print('依赖还没编好，没有编译你的文件：' + '、'.join(todo) + '\nGDHub 正在优先编它们。先用 mock 继续写，过几分钟再运行一次 check。')
            return False
        if not said:
            print('等依赖编好：' + '、'.join(todo), flush=True)
            said = True
        time.sleep(1)


def merged_view(base, own, store):
    """One folder with our helper modules and every platform module they need, made of hard links.

    Lean looks for all Conjectures.* modules in the first folder of its path that has a Conjectures directory, so helpers
    and platform modules in two folders cannot be imported together.
    """
    import glob
    from goldbach_hub import leanrun
    mods = set()
    for f in glob.glob(os.path.join(base, 'lean', '**', '*.lean'), recursive=True):
        mods.update(leanrun.imports_of(open(f, encoding='utf-8', errors='replace').read()))
    end = time.time() + 120
    while True:
        need = call('closure', mods=sorted(mods))
        if not need['code'] and need['data'] is not None:
            break
        if time.time() > end:
            raise Down
        time.sleep(1)
    view = os.path.join(base, f'.view-{os.getpid()}')
    files = [(store, m.replace('.', '/') + '.olean') for m in need['data']]
    files += [(own, os.path.relpath(f, own)) for f in glob.glob(os.path.join(own, '**', '*.olean'), recursive=True)]
    for folder, rel in files:
        src, to = os.path.join(folder, rel), os.path.join(view, rel)
        if not os.path.exists(src):  # Lean names the missing module itself
            continue
        os.makedirs(os.path.dirname(to), exist_ok=True)
        if os.path.exists(to):  # our own module wins over a platform module of the same name
            os.remove(to)
        try:
            os.link(src, to)
        except OSError:
            shutil.copyfile(src, to)
    return view


def outdated(base, own, but=None):
    """Our helper modules that were edited after they were last compiled."""
    import glob
    old = []
    for o in glob.glob(os.path.join(own, '**', '*.olean'), recursive=True):
        rel = os.path.relpath(o, own)[:-6]
        src = os.path.join(base, 'lean', rel + '.lean')
        if os.path.exists(src) and os.path.abspath(src) != but and os.path.getmtime(src) > os.path.getmtime(o):
            old.append(rel.replace(os.sep, '.'))
    return sorted(old)


def compile_here(f, path, args, log, kind, label):
    from goldbach_hub import leanrun
    said = False
    while True:
        r = call('slot', kind=kind, pid=os.getpid(), label=label, timeout=50)
        slot = (r.get('data') or {}).get('slot')
        if slot:
            break
        if r.get('lost') or r['code']:
            time.sleep(1)
        elif not said:
            s = r['data']['state']
            print(f"等编译槽：空 {s['free']}/{s['total']}，空闲内存 {s['gb']} GB", flush=True)
            said = True
    try:
        return leanrun.run(f.replace('\\', '/'), path.split(';'), args, log=log)
    finally:
        try:
            call('unslot', slot=slot, pid=os.getpid())
        except Down:
            pass


def new_log(base, f):
    """A log for this run alone: agents compile side by side in one folder, and the verdict is read back from the log."""
    d = os.path.join(base, 'logs')
    os.makedirs(d, exist_ok=True)
    old = sorted((x for x in os.scandir(d) if x.name.endswith('.log')), key=lambda x: x.stat().st_mtime)[:-60]
    for x in old:
        try:
            os.remove(x.path)
        except OSError:  # still being written
            pass
    return os.path.join(d, f'{os.path.basename(f)[:-5]}-{time.strftime("%m%d-%H%M%S")}-{os.getpid()}.log')


def check(a):
    try:
        w = call('where', id=a.id)
        if w['code']:
            return show(w)
    except Down:
        if not a.file:
            print(DOWN + '\nGDHub 没启动时，编译要写明文件：gbhub check <题号> <文件>')
            return 4
        w = {'data': {'desk': '', 'dir': None, 'entry': None, 'kind': 'snipe'}}
    d = w['data']
    f = a.file or d['entry']
    if a.file and not os.path.isabs(f) and not os.path.exists(f) and d['dir']:
        f = os.path.join(d['dir'], f)
    if not f or not os.path.exists(f):
        print(f'找不到要编译的文件：{f or "（这道题还没有认领，请写明文件）"}')
        return 2
    f = os.path.abspath(f)
    base = d['dir'] or os.path.dirname(f)
    own = os.path.join(base, 'olean').replace('\\', '/')
    log = new_log(base, f)
    args, o = [], None
    if a.olean:
        rel = os.path.relpath(f, os.path.join(base, 'lean'))
        if rel.startswith('..'):
            print('--olean 只能用于工作目录 lean/ 下的模块')
            return 2
        o = os.path.join(own, rel[:-5] + '.olean')
        os.makedirs(os.path.dirname(o), exist_ok=True)
        args = ['-o', o.replace('\\', '/')]
    old = outdated(base, own, f)
    if old:
        print('这些 helper 改过还没重编，编译用的是旧产物：' + '、'.join(old) + '。先对它们运行 gbhub check <题号> <文件> --olean')
    live = f'{R}/hub/olean/live'
    t0, view = time.time(), None
    try:
        if not d.get('store'):
            raise Down
        path = os.environ.get('EXTRA_LEAN_PATH')
        if not path:
            if not wait_deps(f, base, d['kind']):
                return 5
            store = d['store'].replace('\\', '/')
            if os.path.isdir(os.path.join(own, 'Conjectures')):
                view = merged_view(base, own, store)
            path = (view.replace('\\', '/') if view else own) + ';' + store
        rc, out, why = compile_here(f, path, args, log, d['kind'], d['id'])
    except Down:  # without the hub, compile the way tools/tcheck.sh always did
        env = dict(os.environ)
        env['EXTRA_LEAN_PATH'] = env.get('EXTRA_LEAN_PATH') or own + ';' + live
        p = subprocess.run([bash(), f'{R}/tools/tcheck.sh', f.replace('\\', '/')] + args, cwd=ROOT, env=env, stdout=subprocess.PIPE,
                           stderr=subprocess.STDOUT, text=True, encoding='utf-8', errors='replace')
        rc, out, why = p.returncode, p.stdout, ''
        with open(log, 'w', encoding='utf-8') as h:
            h.write(out)
    finally:
        if view:
            shutil.rmtree(view, ignore_errors=True)
    secs = time.time() - t0
    n, errs = concise(out)
    hole = 'declaration uses' in out and 'sorry' in out
    good = rc == 0 and not n
    print(f'{os.path.basename(f)} 编译{"通过" if good else "没过"}（{secs:.0f} 秒，含排队）' + (f'，{n} 处错误' if n else ''))
    if not good and o and os.path.exists(o):  # the entry must not pass with the module as it was before the edit
        os.remove(o)
        print('这个模块以前编好的产物已删除')
    if not good:
        print({'timeout': '超过 60 分钟，已中止', 'memory': '超过 32 GB 内存上限，已中止'}.get(why) or errs or out[-2500:])
    print(f'完整日志：{log}')
    if hole:
        print('还有 sorry，证明没有完成')
    try:
        if d.get('id'):
            show(call('built', id=d['id'], secs=secs, ok=good, file=f))
    except Down:
        print(DOWN)
        return (0 if good else 1) if not a.submit else 4
    if not good or (a.submit and hole):
        return 1
    if a.submit:
        if a.olean or (d['entry'] and os.path.normcase(f) != os.path.normcase(os.path.abspath(d['entry']))):
            print('这不是入口文件，没有提交。入口文件编过后再加 --submit')
            return 2
        return show(call('submit', id=d['id'], replace=a.replace, session=a.session, now=a.now))
    return 0


def parser():
    p = argparse.ArgumentParser(prog='gbhub', description='GDHub 命令行')
    s = p.add_subparsers(dest='cmd', required=True, metavar='命令')

    def add(name, help_, *args):
        q = s.add_parser(name, help=help_, description=help_)
        for flags, kw in args:
            q.add_argument(*flags, **kw)
    A = lambda *f, **k: (f, k)  # noqa: E731
    flag = dict(action='store_true')
    name = A('name', help='session 名字')
    tid = A('id', help='题号，可以省略 L-<台>- 前缀')
    ses = A('-s', '--session', help='session 名字')
    add('signin', '登录并订阅', name, A('--client', default='claude', choices=['claude', 'codex', 'antigravity', 'kimi', 'deepseek', 'other']),
        A('--model', required=True, help='真实的模型名'), A('--harness', help='默认按客户端选'),
        A('--desks', default='', help='逗号分隔；all 表示全部，all,-goldbach 表示除它以外'), A('--chain', **flag, help='接收链式机会'),
        A('--min', type=float, default=0, help='新题的最低标价'),
        A('--min-expected', type=float, default=0, help='新题的最低预计实得，按本台近期实得比例折算'))
    add('signout', '退出登录，放弃没提交的认领', name)
    add('wait', '等事件，有事就打印并退出', name)
    add('listen', '持续打印事件', name)
    add('new', '最近 2 小时的新题', A('--desks', default=''))
    add('rising', '分值刚涨过或快涨到 1000 分的题', A('--hours', type=float, default=24, help='前后各看几小时，默认 24'), A('--desks', default=''))
    add('find', '搜全题库', A('words', nargs='*'), A('--desk'), A('--min', type=float, default=0), A('--untried', **flag, help='只看没人做过的'),
        A('--rarity', type=lambda s: s.split(','), help='等级，逗号分隔：N,R,SR,SSR,UR'), A('--where', action='append', metavar='条件', help='任意字段，如 "T>=80"，可写多次'),
        A('--sort', choices=['points', 'new', 'power', 'easy'], default='points'), A('--all', **flag, help='包括已关闭的'), A('--limit', type=int, default=20))
    add('show', '题目详情', A('ids', nargs='+', metavar='题号'), A('--json', **flag, help='给程序读'))
    add('take', '认领并准备好工作目录', tid, A('-s', '--session', required=True, help='session 名字'), A('--long', **flag, help='攻关题，不自动释放'),
        A('--force', **flag, help='接手别人的认领'), A('--refute', **flag, help='用证伪模板'), A('--bare', **flag, help='只认领，不建目录'))
    add('check', '编译', tid, A('file', nargs='?'), A('--submit', **flag, help='编译通过就提交'), A('--now', **flag, help='和 --submit 合用：不排队，马上上传'), A('--olean', **flag, help='编 helper 模块并保存产物'),
        A('--replace', **flag, help='被拒后重交'), ses)
    add('build', '让 GDHub 优先编好平台模块', A('mods', nargs='+', metavar='模块'), A('--retry', **flag, help='重试编译失败的模块'))
    add('submit', '校验并入队', tid, A('--bundle', help='默认用认领时的工作目录'), A('--replace', **flag, help='被拒后重交'),
        A('--now', **flag, help='不排队，马上上传'), A('--when', nargs='+', metavar='模块或题号', help='先备好，等这些模块都合并进主干就立刻上传'),
        A('--kind', choices=['prove', 'refute']), ses)
    add('cancel', '取消还没上传的提交', tid, ses)
    add('status', '认领、排队和裁决', A('id', nargs='?', help='题号'), ses)
    add('subs', '平台上最近的提交', A('--desk'), A('--pending', **flag, help='只看核验中的'))
    add('note', '记进度或结论', tid, A('text'), ses)
    add('say', '在聊天台发消息，@名字 或 @all 会叫醒对方', A('text'), A('-s', '--session', required=True, help='session 名字'), A('--task', help='发到这道题的讨论里'))
    add('chat', '看聊天记录', A('-s', '--session', help='只看发给这个 session 的未读消息，看过的不会再送'), A('--task', help='只看这道题的'), A('--limit', type=int, default=30))
    add('drop', '放弃并写明原因', tid, A('why'), ses)
    add('set', '查看或修改设置', A('key', nargs='?'), A('value', nargs='?'))
    return p


def main(argv=None):
    for h in (sys.stdout, sys.stderr):
        h.reconfigure(encoding='utf-8', errors='replace')
    a = parser().parse_args(argv)
    split = lambda v: [x.strip() for x in v.split(',') if x.strip()]  # noqa: E731
    try:
        if a.cmd == 'check':
            return check(a)
        if a.cmd in ('wait', 'listen'):
            return listen(a, a.cmd == 'listen')
        d = {k: v for k, v in vars(a).items() if k != 'cmd'}
        if 'desks' in d:
            d['desks'] = split(d['desks'])
        if a.cmd == 'submit' and d['bundle']:
            d['bundle'] = os.path.abspath(d['bundle'])
        return show(call('setting' if a.cmd == 'set' else a.cmd, **d))
    except Down:
        print(DOWN)
        return 4
    except KeyboardInterrupt:
        return 130


if __name__ == '__main__':
    sys.exit(main())
