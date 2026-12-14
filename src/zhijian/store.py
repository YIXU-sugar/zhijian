"""SQLite 单人数据管理与持久任务队列。"""

import json
import sqlite3
import time
from contextlib import contextmanager

from .config import DATA_DIR

DB = DATA_DIR / "paper.db"


@contextmanager
def connect():
    DB.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(DB, timeout=30)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("PRAGMA foreign_keys=ON")
    try:
        with c:
            yield c
    finally:
        c.close()


def init():
    with connect() as c:
        c.executescript("""CREATE TABLE IF NOT EXISTS documents(id TEXT PRIMARY KEY,owner TEXT,state TEXT);
CREATE TABLE IF NOT EXISTS chats(job TEXT PRIMARY KEY,data TEXT);
CREATE TABLE IF NOT EXISTS chat_archives(id TEXT PRIMARY KEY,job TEXT,data TEXT);
CREATE TABLE IF NOT EXISTS queue(job TEXT PRIMARY KEY,status TEXT,lease REAL DEFAULT 0,error TEXT);
CREATE TABLE IF NOT EXISTS evidence(job TEXT,id TEXT,page INTEGER,kind TEXT,bbox TEXT,text TEXT,PRIMARY KEY(job,id));""")


def put_state(job, state):
    with connect() as c:
        c.execute(
            "INSERT INTO documents(id,owner,state) VALUES(?,?,?) ON CONFLICT(id) DO UPDATE SET state=excluded.state",
            (job, None, json.dumps(state, ensure_ascii=False)),
        )


def enqueue(job):
    with connect() as c:
        row = c.execute("SELECT status,lease FROM queue WHERE job=?", (job,)).fetchone()
        if row and row["status"] == "running" and row["lease"] > time.time():
            return
        c.execute(
            "INSERT INTO queue(job,status) VALUES(?,'queued') ON CONFLICT(job) DO UPDATE SET status='queued',lease=0",
            (job,),
        )


def claim():
    with connect() as c:
        c.execute("BEGIN IMMEDIATE")
        # 只领取明确排队中的任务：中断 / 已取消 / 失败的残留一律不自动重跑，
        # 需要继续时由用户点击重试重新入队。
        row = c.execute("SELECT job FROM queue WHERE status='queued' LIMIT 1").fetchone()
        if row:
            c.execute(
                "UPDATE queue SET status='running',lease=? WHERE job=? AND status='queued'",
                (time.time() + 120, row[0]),
            )
        return row[0] if row else None


def recover():
    """启动时清理上次异常退出留下的 running 残留：标记中断，等待手动重试。

    只处理租约已过期（没有心跳）的任务；仍在运行的任务不受影响。
    不重新入队，避免重启后自动继续已取消或已中断的任务。
    """
    now = time.time()
    with connect() as c:
        rows = c.execute(
            "SELECT job FROM queue WHERE status='running' AND lease<?", (now,)
        ).fetchall()
        for row in rows:
            job = row["job"]
            c.execute(
                "UPDATE queue SET status='interrupted',lease=0 WHERE job=? AND status='running'",
                (job,),
            )
            stored = c.execute("SELECT state FROM documents WHERE id=?", (job,)).fetchone()
            if not stored:
                continue
            try:
                state = json.loads(stored["state"])
            except ValueError:
                continue
            if state.get("deleted") or state.get("status") not in ("queued", "running"):
                continue
            state["status"] = "interrupted"
            state["error"] = "上次运行中断，未自动继续；需要时请点击重试"
            c.execute(
                "UPDATE documents SET state=? WHERE id=?",
                (json.dumps(state, ensure_ascii=False), job),
            )


init()
