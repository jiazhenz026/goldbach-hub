"""Stop hook for Codex and Antigravity: when a turn ends, wait for hub events and hand them back as the next prompt.

usage: python hook.py codex|antigravity      (hook payload as JSON on stdin)
Only conversations that ran `gbhub signin <name>` themselves are held; every other conversation ends as usual.
"""
import json, os, re, sys, time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from goldbach_hub.gbhub import Down, call  # noqa: E402

HOLD = float(os.environ.get('GBHUB_HOLD') or 21000)  # the installed hook timeout is 21600 s
SIGNIN = re.compile(rb'gbhub(?:\.\w+)?[\\"\']*\s+signin\s+[\\"\']*((?:[\w.\-]|[\x80-\xff])+)')


def session_of(path, client):
    """Name of the last hub session this conversation signed in as."""
    names = []
    try:
        with open(path, 'rb') as f:
            for line in f:
                names += SIGNIN.findall(line)
    except (OSError, TypeError):
        return None
    for n in dict.fromkeys(reversed([n.decode('utf-8', 'replace') for n in names])):
        r = call('who', name=n)
        if r['code'] == 0 and r['data'] == client:
            return n
    return None


def main(client):
    d = json.load(sys.stdin.buffer)
    if d.get('terminationReason', 'NO_TOOL_CALL') != 'NO_TOOL_CALL':
        return None  # cancelled by the user, out of budget, error: let it stop
    name = session_of(d.get('transcript_path') or d.get('transcriptPath'), client)
    if not name:
        return None
    end, down = time.time() + HOLD, None
    while time.time() < end:
        try:
            r = call('poll', 90, name=name, timeout=min(50, max(1, end - time.time())))
        except Down:
            r = {'lost': True}
        if r.get('lost'):
            down = down or time.time()
            if time.time() - down > 120:
                return None
            time.sleep(3)
            continue
        down = None
        if r['code']:  # signed out while waiting
            return None
        if r['text']:
            return f'Goldbach 中心台的事件（session {name}）：\n{r["text"]}\n\n处理完后直接结束本轮。有新事件时中心台会再叫你，不用运行 gbhub wait。'
    return f'Goldbach 中心台：session {name} 这段时间没有新事件。不用做任何事，直接结束本轮，就会继续等。'


if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8')
    client = sys.argv[1]
    try:
        text = main(client)
    except Exception as e:  # a broken hook must never trap a conversation
        print(repr(e), file=sys.stderr)
        text = None
    if text:
        print(json.dumps({'decision': 'continue' if client == 'antigravity' else 'block', 'reason': text}, ensure_ascii=client != 'antigravity'))
    elif client == 'antigravity':
        print('{"decision": ""}')
