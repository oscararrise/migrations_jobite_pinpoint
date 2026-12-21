import argparse
import json
from datetime import date
from pathlib import Path

from .plan import plan


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


parser = argparse.ArgumentParser(description="Offline snapshot preflight")
parser.add_argument("snapshot")
parser.add_argument("rules")
parser.add_argument("--as-of", type=date.fromisoformat, required=True)
args = parser.parse_args()
print(json.dumps(plan(read(args.snapshot), read(args.rules), args.as_of), indent=2))
