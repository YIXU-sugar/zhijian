"""检查依赖、路径和密钥存在状态，不输出密钥。"""

import importlib.metadata

from zhijian.config import BABEL_PYTHON, DATA_DIR, PROJECT_ROOT
from zhijian.models import secret

print("Project:", PROJECT_ROOT)
print("Data:", DATA_DIR)
print("Babel interpreter:", BABEL_PYTHON)
for name in ("zhijian", "fastapi", "uvicorn", "httpx", "PyMuPDF", "babeldoc", "bitstring"):
    try:
        print(name, importlib.metadata.version(name))
    except importlib.metadata.PackageNotFoundError:
        print(name, "MISSING")
for key in ("DEEPSEEK_API_KEY", "GLM_API_KEY"):
    try:
        secret(key)
        print(key, "configured")
    except ValueError:
        print(key, "MISSING")
