"""Where things live. Standard library only; imported by every entry point."""
import json
import shutil
from pathlib import Path

HUB = Path(__file__).resolve().parents[2]  # this repository: config.json, data/, olean/, web/, skill/
ROOT = HUB.parent  # the project folder that also holds goldbach-work and goldbach-proofs-cli


def config(hub=HUB):
    """The settings file, made from the example on the first start."""
    f = hub / 'config.json'
    if not f.exists():
        shutil.copyfile(hub / 'config.example.json', f)
    return json.loads(f.read_text(encoding='utf-8'))
