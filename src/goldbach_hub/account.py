"""Sign-in for the window. Runs the official `gh` and `goldbach-cli auth`, and shows the codes they print.

Both programs keep their own credentials. Nothing here reads, stores or returns a token or a pass.
"""
import json, os, re, shutil, subprocess, threading, time
from pathlib import Path

from . import leanrun
from .paths import ROOT

DEVICE = 'https://github.com/login/device'
CODE = re.compile(r'\b[A-Z0-9]{4}-[A-Z0-9]{4}\b')
TOOLS = {'gh': 'https://cli.github.com', 'goldbach-cli': 'https://github.com/Goldbach-Proofs/goldbach-proofs-cli',
         'git': 'https://git-scm.com/downloads', 'lean': 'https://lean-lang.org/install/'}
FOLDERS = {'goldbach-proofs-cli': ('goldbach-proofs-cli/goldbach_cli', 'https://github.com/Goldbach-Proofs/goldbach-proofs-cli'),
           'goldbach-work': ('goldbach-work/lean', 'https://github.com/CGandGameEngineLearner/goldbach-proofs'),
           'Mathlib': ('goldbach-work/lean/.lake/packages/mathlib/.lake/build/lib/lean/Mathlib', 'https://github.com/jiazhenz026/goldbach-hub#安装')}
FLAGS = getattr(subprocess, 'CREATE_NO_WINDOW', 0)


def run(cmd, timeout=40):
    exe = shutil.which(cmd[0])
    if not exe:
        raise FileNotFoundError(cmd[0])
    r = subprocess.run([exe, *cmd[1:]], stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding='utf-8', errors='replace',
                       timeout=timeout, creationflags=FLAGS)
    return r.returncode, r.stdout, r.stderr


class Flow:
    """One running sign-in command. Its whole process tree ends with it."""
    def __init__(self, cmd):
        env = dict(os.environ, GH_PROMPT_DISABLED='1', NO_COLOR='1', PYTHONUTF8='1', PYTHONUNBUFFERED='1')
        self.p = subprocess.Popen([shutil.which(cmd[0]) or cmd[0], *cmd[1:]], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                  stderr=subprocess.STDOUT, text=True, encoding='utf-8', errors='replace', env=env, creationflags=FLAGS)
        self.job = leanrun._job(4)
        leanrun.k32.AssignProcessToJobObject(self.job, int(self.p._handle))

    def lines(self):
        return self.p.stdout

    def end(self):
        rc = self.p.wait()
        leanrun.k32.CloseHandle(self.job)
        self.p.stdout.close()
        return rc

    def kill(self):
        leanrun.k32.TerminateJobObject(self.job, 1)


class Account:
    def __init__(self, hub, conf, run=run, flow=Flow, which=shutil.which, root=ROOT):
        self.hub, self.conf, self.run, self.new_flow, self.which = hub, Path(conf), run, flow, which
        self.root = Path(root)
        self.lock = threading.Lock()
        self.tools, self.github, self.platform = {}, None, None  # None: not known yet, or could not be checked
        self.flow, self.proc, self.stale = None, None, 0

    def ready(self):
        """False only when something is known to be missing, so an unreachable GitHub does not stop the hub."""
        return bool(self.hub.handle) and self.github != '' and self.platform is not False and not self.other()

    def other(self):
        return bool(self.github and self.hub.handle and self.github.casefold() != self.hub.handle.casefold())

    def missing(self):
        """Folders the hub expects next to its own. The name differs from the program's, so both can be missing at once."""
        return [dict(name=n + ' 文件夹', ok=False, url=url) for n, (d, url) in FOLDERS.items() if not (self.root / d).is_dir()]

    def state(self):
        return dict(ready=self.ready(), handle=self.hub.handle, github=self.github, platform=self.platform, other=self.other(),
                    tools=[dict(name=n, ok=ok, url=TOOLS[n]) for n, ok in self.tools.items()] + (self.missing() if self.tools else []), flow=self.flow)

    def check(self):
        before = json.dumps(self.state(), sort_keys=True)
        self.tools = {n: bool(self.which(n)) for n in TOOLS}
        if self.tools['gh']:
            try:
                rc, out, err = self.run(['gh', 'api', 'user', '--jq', '.login'])
                if not rc:
                    self.github = out.strip()
                elif 'gh auth login' in err or 'HTTP 401' in err:
                    self.github = ''
            except (OSError, subprocess.TimeoutExpired):
                pass
        if self.tools['goldbach-cli']:
            try:
                rc, out, _ = self.run(['goldbach-cli', 'doctor', '--json'])
                if not rc:
                    c = json.loads(out)['local_credentials_unverified']
                    # An official command that asked for a new sign-in knows better than the offline check.
                    self.platform = bool(c.get('contributor_pass') or c.get('v3_token_for_desk')) and time.time() > self.stale
            except (OSError, ValueError, KeyError, subprocess.TimeoutExpired):
                pass
        if self.github and not self.hub.handle:
            self.use(self.github)
        self.hub.ok('账号')
        if json.dumps(self.state(), sort_keys=True) != before:
            self.hub.bump()

    def expired(self):
        """An official command tried to start a sign-in of its own, which nobody would have seen."""
        self.stale, self.platform = time.time() + 3600, False
        self.hub.bump()

    def use(self, handle):
        if not re.fullmatch(r'[A-Za-z0-9-]{1,39}', handle):
            raise ValueError('GitHub 返回的用户名不对')
        c = json.loads(self.conf.read_text(encoding='utf-8')) if self.conf.exists() else {}
        c['handle'] = handle
        t = self.conf.with_suffix('.tmp')
        t.write_text(json.dumps(c, ensure_ascii=False, indent=1), encoding='utf-8')
        os.replace(t, self.conf)
        self.hub.handle = handle
        self.hub.bump()

    def start(self, step):
        cmd = {'github': ['gh', 'auth', 'login', '--hostname', 'github.com', '--git-protocol', 'https', '--skip-ssh-key', '--web'],
               'platform': ['goldbach-cli', 'auth', '--refresh']}[step]
        with self.lock:
            if self.proc:
                return False
            self.proc = self.new_flow(cmd)
            self.flow = f = dict(step=step, code=None, url=DEVICE, error=None)
        self.hub.bump()
        threading.Thread(target=self._follow, args=(step, self.proc, f), daemon=True, name='signin').start()
        return True

    def _follow(self, step, proc, f):
        said = []
        for line in proc.lines():
            said = (said + [line.strip()])[-6:]
            m = CODE.search(line)
            if m and not f['code']:
                f['code'] = m[0]
                said = []  # never show the code again as part of an error
                self.hub.bump()
        rc = proc.end()
        with self.lock:
            self.proc = None
            cancelled = self.flow is not f
        if cancelled:
            return
        if rc:
            f.update(code=None, error='\n'.join(x for x in said if x)[-400:] or '没有完成')
            self.hub.bump()
            return
        if step == 'platform':
            self.stale = 0
        self.flow = None
        self.check()
        self.hub.bump()
        if step == 'github' and self.platform is not True and not self.other():
            self.start('platform')

    def cancel(self):
        with self.lock:
            p, self.flow = self.proc, None
        if p:
            p.kill()
        self.hub.bump()
