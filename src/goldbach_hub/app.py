"""Desktop window and tray icon for the hub. Starts the hub if needed and restarts it after a crash."""
import ctypes, http.client, json, os, re, shutil, subprocess, sys, threading, time
from pathlib import Path

FROZEN = getattr(sys, 'frozen', False)
# The installed program holds only the window; app.json next to it says where the hub itself lives.
HUB = Path(json.loads((Path(sys.executable).parent / 'app.json').read_text(encoding='utf-8-sig'))['hub']) if FROZEN else Path(__file__).resolve().parents[2]
if not (HUB / 'config.json').exists():  # first start
    shutil.copyfile(HUB / 'config.example.json', HUB / 'config.json')
CONF = json.loads((HUB / 'config.json').read_text(encoding='utf-8'))
PORT = int(os.environ.get('GBHUB_PORT') or CONF['port'])
SINCE = time.time()
URL = f'http://127.0.0.1:{PORT}/'
NOTIFY = {'verdict_accepted': '得分', 'verdict_rejected': '提交被拒', 'rival_accepted': '对手已通过', 'submit_failed': '上传失败', 'to_user': 'agent 找你'}


def req(method, path, body=None, timeout=20):
    c = http.client.HTTPConnection('127.0.0.1', PORT, timeout=timeout)
    try:
        c.request(method, path, body, {'X-Gbhub': '1'})
        return json.loads(c.getresponse().read())
    finally:
        c.close()


def alive():
    try:
        return req('GET', '/api/ping', timeout=3).get('hub') == 'goldbach'
    except Exception:
        return False


def find_python():
    """A real python.exe: the one from the settings, on PATH, or registered by the python.org installer (which leaves PATH alone by default)."""
    import winreg
    if CONF.get('python'):
        return CONF['python']
    for d in os.environ.get('PATH', '').split(os.pathsep):
        f = Path(d) / 'python.exe'
        try:
            if d and f.stat().st_size:  # the empty file in WindowsApps only opens the store
                return f
        except OSError:
            pass
    for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(root, r'Software\Python\PythonCore') as k:
                names = [winreg.EnumKey(k, i) for i in range(winreg.QueryInfoKey(k)[0])]
            for n in sorted((n for n in names if re.fullmatch(r'3\.\d+', n)), key=lambda n: -int(n[2:])):
                with winreg.OpenKey(root, rf'Software\Python\PythonCore\{n}\InstallPath') as k:
                    f = Path(winreg.QueryValue(k, None)) / 'python.exe'
                if f.exists():
                    return f
        except OSError:
            pass


def start_hub():
    (HUB / 'data').mkdir(exist_ok=True)
    log = open(HUB / 'data' / 'daemon.log', 'a', encoding='utf-8')
    exe = find_python() if FROZEN else Path(sys.base_prefix) / 'python.exe'  # standard library only
    env = {k: v for k, v in os.environ.items() if not k.startswith(('_PYI', '_MEI'))}
    if FROZEN:
        ctypes.windll.kernel32.SetDllDirectoryW(None)  # child processes would otherwise load our bundled DLLs
    flags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
    return subprocess.Popen([str(exe), str(HUB / 'src/goldbach_hub/hubd.py')], cwd=HUB, stdin=subprocess.DEVNULL, stdout=log, stderr=log, creationflags=flags,
                     env=dict(env, PYTHONUTF8='1', GBHUB_SINCE=str(SINCE)))


def main():
    k = ctypes.WinDLL('kernel32', use_last_error=True)
    k.CreateEventW.restype = ctypes.c_void_p
    k.CreateEventW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_wchar_p]
    k.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint]
    k.SetEvent.argtypes = [ctypes.c_void_p]
    again = k.CreateEventW(None, 0, 0, f'Local\\goldbach-hub-show-{PORT}')
    if ctypes.get_last_error() == 183:  # already open: bring that window up instead
        k.SetEvent(again)
        return
    k.CreateMutexW(None, 0, 'goldbach-hub-app')  # the installer looks for this name
    import pystray, webview
    from PIL import Image, ImageDraw
    quitting = threading.Event()
    hub = [None]  # the hub process, when this window started it

    def supervise():
        tries, last, bad = 0, 0, 0
        while not quitting.is_set():
            bad = 0 if alive() else bad + 1
            p = hub[0]
            if bad >= 5 and p and p.poll() is None:  # it runs but has not answered for about 40 seconds
                p.kill()
                p.wait(10)
            if bad and not quitting.is_set() and not (p and p.poll() is None):
                tries = tries + 1 if time.time() - last < 300 else 1
                last = time.time()
                hub[0] = start_hub()
                bad = 0
                quitting.wait(min(5 * tries, 60))
            quitting.wait(5)

    if not alive():
        if FROZEN and not find_python():
            ctypes.windll.user32.MessageBoxW(None, '没有找到 Python。\n\n请先从 python.org 安装 Python 3.11 或更新的版本，安装时勾选“Add python.exe to PATH”，再重新打开 GDHub。',
                                             'GDHub', 0x50030)
            return
        hub[0] = start_hub()
        for _ in range(60):
            if alive():
                break
            time.sleep(0.25)
    win = webview.create_window('GDHub', URL, width=1280, height=860, min_size=(760, 520))

    def closing():
        if not quitting.is_set():
            win.hide()
            return False
    win.events.closing += closing

    im = Image.new('RGBA', (64, 64), (0, 0, 0, 0))
    ImageDraw.Draw(im).ellipse((4, 4, 60, 60), fill='#2563c9')
    ImageDraw.Draw(im).text((22, 12), 'G', fill='white', font_size=34)

    def show(*_):
        win.show()
        win.restore()

    asking = threading.Lock()

    def leave(icon, _):
        # A second dialog opened from the tray would nest inside the first, and then neither can be closed.
        if asking.acquire(blocking=False):
            threading.Thread(target=confirm, args=(icon,), daemon=True).start()

    def confirm(icon):
        try:  # 1 + 0x20 + 0x10000 + 0x40000: OK/Cancel, question icon, to the front, always on top
            if ctypes.windll.user32.MessageBoxW(None, '退出后，监视、通知和提交都会停止。确定退出？', '退出 GDHub', 0x50021) != 1:
                return
        finally:
            asking.release()
        quitting.set()
        end = threading.Timer(8, os._exit, (0,))  # leaves even if a window refuses to close
        end.daemon = True
        end.start()
        try:
            req('POST', '/api/quit', '{}', timeout=5)
        except Exception:
            pass
        icon.stop()
        win.destroy()
    icon = pystray.Icon('goldbach-hub', im, 'GDHub', pystray.Menu(
        pystray.MenuItem('打开', show, default=True), pystray.MenuItem('退出 GDHub', leave)))

    def toast():
        seen = None
        while not quitting.is_set():
            try:
                st = req('GET', '/api/state')
                ev = st['events']
                if seen is not None and st['settings']['notify']:
                    for e in reversed(ev):
                        if e['id'] > seen and e['type'] in NOTIFY:
                            icon.notify(e['text'][:250], NOTIFY[e['type']])
                seen = max([seen or 0] + [e['id'] for e in ev])
            except Exception:
                pass
            quitting.wait(5)
    def reopened():
        while not quitting.is_set():
            if k.WaitForSingleObject(again, 1000) == 0:
                show()
    threading.Thread(target=reopened, daemon=True).start()
    threading.Thread(target=supervise, daemon=True).start()
    threading.Thread(target=toast, daemon=True).start()
    icon.run_detached()
    webview.start()


if __name__ == '__main__':
    if sys.stderr is None:  # pythonw has no console, so a crash would otherwise leave no trace
        (HUB / 'data').mkdir(exist_ok=True)
        sys.stdout = sys.stderr = open(HUB / 'data' / 'app.log', 'a', encoding='utf-8', buffering=1)
    main()
