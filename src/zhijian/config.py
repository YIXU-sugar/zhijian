"""项目路径统一配置，路径与当前工作目录无关。"""

import os
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
PACKAGE_DIR = Path(__file__).resolve().parent
WEB_DIR = PACKAGE_DIR / "web"
DATA_DIR = (
    Path(os.environ.get("PAPER_DATA_DIR", str(PROJECT_ROOT / "data/private")))
    .expanduser()
    .resolve()
)
BABEL_PYTHON = Path(os.environ.get("BABEL_PYTHON", sys.executable)).expanduser().resolve()
