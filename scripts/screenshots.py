"""Take the README screenshots from made-up data. Nothing here touches the real hub.

usage: python scripts/screenshots.py      (needs Microsoft Edge and Pillow)
"""
import json, shutil, subprocess, tempfile, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from PIL import Image

HUB = Path(__file__).resolve().parents[1]
OUT = HUB / 'docs/images'
EDGE = shutil.which('msedge') or r'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe'
TYPES = {'.html': 'text/html', '.css': 'text/css', '.js': 'text/javascript', '.png': 'image/png', '.json': 'application/json'}
SHOTS = [('overview', 'index', '总览', 1360, 860), ('chat', 'index', '聊天', 1280, 800), ('account', 'index', '账号', 1280, 560), ('phone', 'phone', '我们', 390, 844)]


def demo():
    now = time.time()

    def task(desk, name):
        return f'L-{desk}-{name}'

    def new(desk, name, rarity, power, points, age, claim=None, status='open'):
        return dict(id=task(desk, name), desk=desk, status=status, points=points, expect=points, opened=now - age, claim=claim, plain='', rarity=rarity, power=power)

    def sub(desk, name, who, age, state='uploaded', points=0, ours=False):
        return dict(task_id=task(desk, name), desk=desk, handle=who, state=state, points=points, created_at=now - age, finished_at=now - age, ours=ours, watched=False)

    def item(n, desk, name, who, points, reason='', **k):
        return dict(dict(id=n, pos=str(n), desk=desk, task_id=task(desk, name), session=who, pts=points, reason=reason, pinned=0, high=False, rival=0, state='queued', awarded=0), **k)

    def claim(desk, name, who, kind, rarity, power, points, age, note):
        return dict(task_id=task(desk, name), desk=desk, session=who, kind=kind, rarity=rarity, power=power, pts=points, active=now - age, created=now - 9 * age, note=note, dir='')

    def says(n, who, age, text, user=0, on=None):
        return dict(id=n, who=who, ts=now - age, text=text, user=user, task_id=on, woke='')

    names = [('claude-1', 'claude'), ('claude-2', 'claude'), ('codex-1', 'codex'), ('gemini-1', 'antigravity'), ('kimi-1', 'kimi')]
    d = dict(
        now=now, rev=1, started=now - 9000, handle='you', subs_gap=None, sync=dict(phase='idle'),
        settings=dict(tasks_interval=10, subs_interval=10, submit_enabled=1, quota=12, reserve=3, high_quantile=.75, heartbeat=1, prebuild=1, notify=1),
        health={k: dict(ok=now - 5, err=None) for k in ('新题', '提交', '编译槽')},
        beat=dict(on=True, task=task('demo-graphs', 'path-cover-bound'), elapsed=8200, hours=2),
        score=dict(ts=now, points=12345, impact=1200, rank=42, accepted=64), gained=dict(points=310, n=6, impact=24),
        new=[new('demo-numbers', 'sum-of-two-squares-step', 'SR', 57, 180, 25), new('demo-graphs', 'matching-upper-bound', 'SSR', 63, 640, 70, 'claude-1'),
             new('demo-sequences', 'recurrence-mod-seven', 'R', 48, 45, 190, 'kimi-1'), new('demo-algebra', 'finite-kernel-lemma', 'SR', 55, 120, 420),
             new('demo-graphs', 'tree-leaf-count', 'R', 44, 30, 660, status='proved'), new('demo-numbers', 'gcd-lattice-index', 'SR', 58, 210, 900, 'codex-1'),
             new('demo-sequences', 'growth-lower-bound', 'UR', 71, 1500, 1500)],
        pending=[sub('demo-algebra', 'unit-group-order', 'user-07', 40), sub('demo-numbers', 'gcd-lattice-index', 'user-12', 130), sub('demo-graphs', 'cycle-parity', 'you', 200, ours=True),
                 sub('demo-sequences', 'periodic-tail', 'user-03', 380)],
        done=[sub('demo-graphs', 'tree-leaf-count', 'you', 60, 'accepted', 30, True), sub('demo-algebra', 'ideal-chain-stop', 'user-07', 150, 'accepted', 95),
              sub('demo-numbers', 'residue-count', 'user-21', 420, 'rejected'), sub('demo-sequences', 'initial-terms', 'you', 800, 'accepted', 60, True),
              sub('demo-graphs', 'star-subgraph', 'user-12', 1300, 'superseded')],
        queue=[item(1, 'demo-algebra', 'finite-index-transfer', 'claude-2', 820, high=True, pinned=1), item(2, 'demo-numbers', 'carry-propagation', 'codex-1', 140, rival=1),
               item(3, 'demo-sequences', 'tail-bound-transfer', 'gemini-1', 260, '等合并：TailBase', state='armed', pos='等')],
        recent=[item(9, 'demo-graphs', 'tree-leaf-count', 'kimi-1', 30, state='accepted', awarded=30), item(8, 'demo-graphs', 'cycle-parity', 'claude-1', 75, state='uploaded'),
                item(7, 'demo-sequences', 'initial-terms', 'codex-1', 60, state='accepted', awarded=60), item(6, 'demo-numbers', 'digit-sum-bound', 'claude-2', 90, '网络中断，可以重试', state='failed')],
        rising=[[], []],
        bank=dict(total=20000, open=3100, ready=3100),
        quota=[dict(desk='demo-algebra', used=3, next=0, ratio=1), dict(desk='demo-graphs', used=12, next=540, ratio=.92), dict(desk='demo-numbers', used=7, next=0, ratio=.8), dict(desk='demo-sequences', used=1, next=0, ratio=1)],
        sessions=[dict(name=n, client=c, model='', desks='["demo-graphs"]', chain=0, last_seen=now - 20) for n, c in names],
        claims=[claim('demo-graphs', 'path-cover-bound', 'claude-1', 'long', 'SSR', 66, 1800, 95, '完成 4 个模块，还剩 2 个'), claim('demo-sequences', 'recurrence-mod-seven', 'kimi-1', 'snipe', 'R', 48, 45, 30, '')],
        messages=[says(1, '用户', 1500, '@claude-1 先做 path-cover-bound，分高', 1), says(2, 'claude-1', 1470, '收到，已认领，先拆模块。', on=task('demo-graphs', 'path-cover-bound')),
                  says(3, 'codex-1', 900, '@claude-2 carry-propagation 要用的引理我已经证好了，在我的工作目录里，你可以直接用。', on=task('demo-numbers', 'carry-propagation')),
                  says(4, 'claude-2', 860, '@codex-1 谢谢，我改用你的版本。', on=task('demo-numbers', 'carry-propagation')), says(5, 'kimi-1', 300, 'tree-leaf-count 通过了，30 分。', on=task('demo-graphs', 'tree-leaf-count')),
                  says(6, '用户', 60, '@all 今晚优先做 500 分以上的题', 1)],
        events=[], slots=dict(total=14, free=11, gb=30, commit=100, running=[], waiting=[]), build=dict(live=7000, want=7000, todo=0, rev='', busy=[], failed=[]),
        account=dict(ready=True, handle='you', github='you', platform=True, other=False, tools=[dict(name=n, ok=True, url='') for n in ('gh', 'goldbach-cli', 'git', 'lean')], flow=None))
    d['counts'] = {k: len(d[k]) for k in ('new', 'pending', 'done')}
    return d


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        u = urlparse(self.path)
        if u.path == '/api/state':
            body, kind = json.dumps(demo()).encode(), 'application/json'
        elif u.path == '/shot':  # Edge windows cannot be as narrow as a phone, so the page goes in a frame
            q = {k: v[0] for k, v in parse_qs(u.query).items()}
            self.server.tab = q['tab']
            body, kind = f'<body style="margin:0"><iframe src="/{q["page"]}.html" style="border:0;width:{q["w"]}px;height:{q["h"]}px;display:block">'.encode(), 'text/html'
        else:
            f = HUB / 'web' / Path(u.path).name
            if not f.is_file():
                return self.send_error(404)
            body, kind = f.read_bytes(), TYPES[f.suffix]
            if f.suffix == '.js':
                body = body.replace("tab='总览'".encode(), f"tab='{self.server.tab}'".encode())
        self.send_response(200)
        self.send_header('Content-Type', kind + '; charset=utf-8')
        self.end_headers()
        self.wfile.write(body)


def main():
    srv = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    for name, page, tab, w, h in SHOTS:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as t:
            png = Path(t) / 'shot.png'
            subprocess.run([EDGE, '--headless', '--disable-gpu', '--hide-scrollbars', '--force-device-scale-factor=2', f'--user-data-dir={t}/profile',
                            f'--window-size={max(w, 600)},{h}', '--virtual-time-budget=4000', f'--screenshot={png}',
                            f'http://127.0.0.1:{srv.server_port}/shot?page={page}&tab={tab}&w={w}&h={h}'], check=True, capture_output=True, timeout=60)
            Image.open(png).convert('RGB').crop((0, 0, 2 * w, 2 * h)).quantize(128).save(OUT / f'{name}.png', optimize=True)
        print(name)


if __name__ == '__main__':
    main()
