import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT))

from favorite_link_extractor import main_for_platform


if __name__ == "__main__":
    main_for_platform("xiaohongshu")
