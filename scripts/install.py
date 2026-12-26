"""Install the gbhub command, the goldbach-hub skill and the wake-up hooks.

usage: python scripts/install.py [cli] [claude] [codex] [antigravity] [--remove] [--home DIR]
Files that belong to someone else are never overwritten; settings files are backed up next to themselves first.
"""
import json, os, shutil, sys, time
from pathlib import Path

HUB = Path(__file__).resolve().parents[1]
PY = Path(sys.base_prefix) / 'python.exe'
MARK = '.goldbach-hub'
SKILLS = {'claude': '.claude/skills', 'codex': '.codex/skills', 'antigravity': '.gemini/config/skills'}
HOOKS = {'codex': '.codex/hooks.json', 'antigravity': '.gemini/config/hooks.json'}


def load(f):
    return json.loads(f.read_text(encoding='utf-8-sig')) if f.exists() and f.read_text(encoding='utf-8-sig').strip() else {}


def save(f, d):
    f.parent.mkdir(parents=True, exist_ok=True)
    if f.exists():
        shutil.copy2(f, f.with_name(f.name + time.strftime('.bak-%Y%m%d-%H%M%S')))
    t = f.with_name(f.name + '.tmp')
    t.write_text(json.dumps(d, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    os.replace(t, f)


def hook(home, client, remove):
    f = home / HOOKS[client]
    d = load(f)
    old = json.dumps(d, sort_keys=True)
    # cmd /c drops the outer quotes of a line that starts with one, so quote only where a space forces it.
    parts = [f'"{p}"' if ' ' in str(p) else str(p) for p in (PY, HUB / 'src/goldbach_hub/hook.py')]
    cmd = ('call ' if parts[0][0] == '"' else '') + f'{parts[0]} {parts[1]} {client}'
    if client == 'codex':
        ours = lambda g: any('hook.py' in h.get('command', '') and 'goldbach' in h.get('command', '') for h in g.get('hooks', []))  # noqa: E731
        stop = [g for g in d.setdefault('hooks', {}).get('Stop', []) if not ours(g)]
        if not remove:
            stop.append({'hooks': [{'type': 'command', 'command': cmd, 'timeout': 21600, 'statusMessage': '等 Goldbach 中心台的事件'}]})
        d['hooks']['Stop'] = stop
        if not stop:
            del d['hooks']['Stop']
    else:
        d.pop('goldbach-hub', None)
        if not remove:
            d['goldbach-hub'] = {'Stop': [{'type': 'command', 'command': cmd, 'timeout': 21600}]}
    if json.dumps(d, sort_keys=True) != old:
        save(f, d)
        print(('已移除钩子：' if remove else '已安装钩子：') + str(f))


def skill(home, client, remove):
    to = home / SKILLS[client] / 'goldbach-hub'
    if to.exists():
        if not (to / MARK).exists():
            print(f'跳过，不是本程序装的：{to}')
            return
        shutil.rmtree(to)
    if not remove:
        shutil.copytree(HUB / 'skill', to)
        for f in to.glob('*.md'):
            f.write_text(f.read_text(encoding='utf-8').replace('<项目目录>', HUB.parent.as_posix()), encoding='utf-8')
        (to / MARK).write_text('installed by hub/scripts/install.py\n', encoding='utf-8')
    print(('已移除 skill：' if remove else '已安装 skill：') + str(to))


def cli(home, remove):
    d = home / '.local/bin'
    for name, text in (('gbhub', f'#!/usr/bin/env bash\nexec "{HUB.as_posix()}/bin/gbhub" "$@"\n'),
                       ('gbhub.cmd', f'@"{HUB}\\bin\\gbhub.cmd" %*\r\n')):
        f = d / name
        if f.exists() and str(HUB).replace('\\', '/') not in f.read_text(encoding='utf-8').replace('\\', '/'):
            print(f'跳过，不是本程序装的：{f}')
        elif remove:
            f.unlink(missing_ok=True)
        else:
            d.mkdir(parents=True, exist_ok=True)
            f.write_bytes(text.encode())
    print(('已移除命令：' if remove else '已安装命令：') + str(d / 'gbhub'))


def main(args):
    sys.stdout.reconfigure(encoding='utf-8')
    home = Path(args[args.index('--home') + 1]) if '--home' in args else Path.home()
    remove = '--remove' in args
    what = [a for a in args if a in ('cli', 'claude', 'codex', 'antigravity')] or ['cli', 'claude']
    for w in what:
        if w == 'cli':
            cli(home, remove)
            continue
        skill(home, w, remove)
        if w in HOOKS:
            hook(home, w, remove)
    if 'codex' in what and not remove:
        print('Codex 桌面版还要手动信任一次：设置 > Hooks，查看并信任 goldbach 的 Stop 钩子')


if __name__ == '__main__':
    main(sys.argv[1:])
