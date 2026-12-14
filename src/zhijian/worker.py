"""独立 worker：python -m zhijian worker。SQLite lease 支持异常退出后重领任务。"""

import logging
import threading
import time

from . import store
from .jobs import run

log = logging.getLogger("zhijian.worker")


def heartbeat(job, stop):
    while not stop.wait(20):
        try:
            with store.connect() as c:
                c.execute(
                    "UPDATE queue SET lease=? WHERE job=? AND status='running'",
                    (time.time() + 120, job),
                )
        except Exception:  # noqa: BLE001 - 续租失败不能杀掉 heartbeat 线程
            log.warning("heartbeat 续租失败，将在下一次重试", exc_info=True)


def main():
    # 只把已成功的和排队中的任务带进本次启动；中断残留标记为“已中断”，不自动继续
    store.recover()
    print("Paper worker ready", flush=True)
    while True:
        job = store.claim()
        if not job:
            time.sleep(1)
            continue
        stop = threading.Event()
        thread = threading.Thread(target=heartbeat, args=(job, stop), daemon=True)
        thread.start()
        try:
            run(job)
            with store.connect() as c:
                row = c.execute("SELECT state FROM documents WHERE id=?", (job,)).fetchone()
                import json

                status = json.loads(row[0])["status"] if row else "failed"
                c.execute(
                    "UPDATE queue SET status=?,lease=0 WHERE job=? AND status='running'",
                    (status, job),
                )
        except Exception:
            with store.connect() as c:
                c.execute(
                    "UPDATE queue SET status='failed',lease=0,error='worker failed' "
                    "WHERE job=? AND status='running'",
                    (job,),
                )
        finally:
            stop.set()
            thread.join(timeout=1)


if __name__ == "__main__":
    main()
