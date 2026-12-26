"""Show the hub on the owner's own devices through Tailscale (never on the public internet).

usage: python src/goldbach_hub/phone.py on|off|status
"""
import json, os, re, shutil, subprocess, sys
from pathlib import Path

CONF = Path(__file__).resolve().parents[2] / 'config.json'


class PhoneError(Exception):
    """A message for the user."""


def exe():
    p = shutil.which('tailscale') or r'C:\Program Files\Tailscale\tailscale.exe'
    return p if os.path.exists(p) else None


def ts(*a, timeout=40):
    if not exe():
        raise PhoneError('还没有安装 Tailscale')
    try:
        r = subprocess.run([exe(), *a], stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding='utf-8', errors='replace',
                           timeout=timeout, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    except subprocess.TimeoutExpired as e:  # without HTTPS in the tailnet, `serve` prints a link and waits
        said = b''.join(x if isinstance(x, bytes) else x.encode() for x in (e.stdout, e.stderr) if x).decode('utf-8', 'replace')
        link = re.search(r'https://login\.tailscale\.com/\S+', said)
        raise PhoneError(f'Tailscale 要先允许这项功能，打开这个网址点同意，再试一次：{link[0]}' if link else 'Tailscale 没有响应，稍后再试')
    if r.returncode:
        raise PhoneError('Tailscale 出错：' + (r.stderr.strip() or r.stdout.strip())[-400:])
    return r.stdout


def state():
    """What the window's page about the phone needs to know."""
    p = json.loads(CONF.read_text(encoding='utf-8')).get('phone')
    d = dict(installed=bool(exe()), signed_in=False, on=bool(p), url='https://' + p['host'] if p else None)
    if d['installed']:
        try:
            d['signed_in'] = json.loads(ts('status', '--json', timeout=10)).get('BackendState') == 'Running'
        except (PhoneError, ValueError):
            pass
    return d


def switch(on):
    c = json.loads(CONF.read_text(encoding='utf-8'))
    if on:
        d = json.loads(ts('status', '--json'))
        if d.get('BackendState') != 'Running':
            raise PhoneError('电脑上的 Tailscale 还没有登录或没有连接')
        host = d['Self']['DNSName'].rstrip('.')
        now = json.loads(ts('serve', 'status', '--json') or '{}')
        if (now.get('Web') or {}).get(host + ':443') and not c.get('phone'):
            raise PhoneError('443 端口已经有别的 tailscale serve 在用，没有改动')
        ts('serve', '--bg', '--https=443', f"http://127.0.0.1:{c['port']}")
        c['phone'] = {'host': host, 'login': d['User'][str(d['Self']['UserID'])]['LoginName']}
    elif c.get('phone'):
        ts('serve', '--https=443', 'off')
        del c['phone']
    t = CONF.with_suffix('.tmp')
    t.write_text(json.dumps(c, ensure_ascii=False, indent=1), encoding='utf-8')
    os.replace(t, CONF)


def main(what):
    sys.stdout.reconfigure(encoding='utf-8')
    try:
        if what != 'status':
            switch(what == 'on')
        d = state()
    except PhoneError as e:
        raise SystemExit(str(e))
    print('已开启，手机浏览器打开：' + d['url'] if d['on'] else '没有开启')


if __name__ == '__main__':
    if len(sys.argv) != 2 or sys.argv[1] not in ('on', 'off', 'status'):
        raise SystemExit(__doc__)
    main(sys.argv[1])
