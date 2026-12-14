"""隔离进程中执行 BabelDOC；扫描文字层由GLM预处理生成。"""

import asyncio
import atexit
import json
import os
import sys
import threading
import time
from pathlib import Path


def _babeldoc_home() -> Path | None:
    """BabelDOC 在导入时就在 ~/.cache/babeldoc 建缓存库。

    受沙箱或受限账户影响，用户主目录可能不可写；此时把 HOME 指到项目目录，
    保证缓存库落在可写位置，避免 "unable to open database file"。
    """
    cache = Path.home() / ".cache" / "babeldoc"
    try:
        cache.mkdir(parents=True, exist_ok=True)
        probe = cache / ".write-probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return None
    except OSError:
        fallback = Path(__file__).resolve().parents[2] / ".babeldoc-home"
        fallback.mkdir(parents=True, exist_ok=True)
        return fallback


_fallback_home = _babeldoc_home()
if _fallback_home is not None:
    os.environ["USERPROFILE"] = str(_fallback_home)
    os.environ["HOME"] = str(_fallback_home)

from babeldoc.main import main  # noqa: E402 - 依赖上面的 HOME 回退，必须晚于它导入


def install_timing(output):
    from babeldoc.progress_monitor import ProgressMonitor

    starts = {}
    records = []
    guard = threading.Lock()
    start = ProgressMonitor.stage_start
    done = ProgressMonitor.stage_done

    def stage_start(self, stage_name, total):
        with guard:
            starts[(id(self), stage_name)] = time.monotonic()
        return start(self, stage_name, total)

    def stage_done(self, stage):
        result = done(self, stage)
        with guard:
            began = starts.pop((id(self), stage.name), None)
            if began is not None:
                records.append({"stage": stage.name, "seconds": round(time.monotonic() - began, 3)})
        return result

    ProgressMonitor.stage_start = stage_start
    ProgressMonitor.stage_done = stage_done

    def flush():
        output.mkdir(parents=True, exist_ok=True)
        (output / "stage-timings.json").write_text(
            json.dumps(
                {"records": records, "note": "各阶段墙钟耗时，重叠阶段不可直接相加"},
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

    atexit.register(flush)


if __name__ == "__main__":
    source = Path(sys.argv[sys.argv.index("--files") + 1])
    install_timing(Path(sys.argv[sys.argv.index("--output") + 1]))
    if (source.parent / "glm-ocr-report.json").exists():
        sys.argv.append("--ocr-workaround")
    sys.argv.extend(["--openai-api-key", os.environ["DEEPSEEK_API_KEY"]])
    asyncio.run(main())
