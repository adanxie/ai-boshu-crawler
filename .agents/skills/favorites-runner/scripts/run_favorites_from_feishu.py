import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT))

from download_favorites_from_feishu import parse_args, run


if __name__ == "__main__":
    run(parse_args())
