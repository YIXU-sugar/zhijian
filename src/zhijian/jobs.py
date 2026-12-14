"""单人论文任务、证据问答与阅读接口。"""

import hashlib
import json
import threading
import time
from pathlib import Path
from uuid import uuid4

import pymupdf as fitz
from fastapi import APIRouter, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from . import evidence, store
from .config import DATA_DIR
from .models import complete

router = APIRouter(prefix="/api/jobs")

ROOT = DATA_DIR / "uploads"
ROOT.mkdir(parents=True, exist_ok=True)
lock = threading.RLock()


def folder(job_id):
    if len(job_id) != 32 or any(c not in "0123456789abcdef" for c in job_id):
        raise HTTPException(404, "任务不存在")
    path = ROOT / job_id
    if not (path / "state.json").exists():
        raise HTTPException(404, "任务不存在")
    with store.connect() as database:
        row = database.execute("SELECT state FROM documents WHERE id=?", (job_id,)).fetchone()
        if row and json.loads(row[0]).get("deleted"):
            raise HTTPException(404, "论文已删除")
    return path


def save(path, state):
    with lock:
        temp = path / "state.tmp"
        temp.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
        temp.replace(path / "state.json")
        store.put_state(path.name, state)


def read(path):
    with store.connect() as c:
        row = c.execute("SELECT state FROM documents WHERE id=?", (path.name,)).fetchone()
        if row:
            return json.loads(row[0])
    with lock:
        return json.loads((path / "state.json").read_text(encoding="utf-8"))


def run(job_id):
    path = folder(job_id)
    state = read(path)
    # 已删除 / 已取消的任务永不执行（防止旧队列残留被重新领取）
    if state.get("deleted") or state.get("status") == "cancelled":
        return
    try:
        state["status"] = "running"
        save(path, state)
        if state.get("engine") == "babeldoc":
            evidence.index(job_id, path)
            from .babel_engine import translate

            result = translate(path / "source.pdf", path / "babel-output")
            state["translated_pdf"] = str(Path(result["pdf"]).relative_to(path))
            state["engine_result"] = result
            state["status"] = "done"
            return

    except Exception as exc:
        state["status"] = "failed"
        state["error"] = (
            str(exc) if isinstance(exc, ValueError) else "PDF 处理失败，请检查文件并重试"
        )
    finally:
        save(path, state)


def schedule(job_id):
    store.enqueue(job_id)


@router.post("")
async def upload(file: UploadFile, engine: str = Form("babeldoc")):
    if engine != "babeldoc":
        raise HTTPException(400, "当前仅支持 BabelDOC 翻译")
    data = await file.read(20 * 1024 * 1024 + 1)
    await file.close()
    if len(data) > 20 * 1024 * 1024:
        raise HTTPException(413, "PDF 最大支持 20 MB")
    try:
        with fitz.open(stream=data, filetype="pdf") as pdf:
            if pdf.needs_pass or not 1 <= len(pdf) <= 30:
                raise ValueError()
            count = len(pdf)
    except Exception:
        raise HTTPException(400, "请上传未加密、1–30 页的有效 PDF") from None
    fingerprint = hashlib.sha256(data).hexdigest()
    cache_key = f"{fingerprint}:{engine}:deepseek-flash:babeldoc-0.6.4:zh:glm-5.3-flash:pipeline-3"
    for candidate in ROOT.glob("*/state.json"):
        previous = read(candidate.parent)
        if previous.get("deleted"):
            continue
        if previous.get("cache_key") == cache_key and previous.get("status") == "done":
            if (
                engine != "babeldoc"
                or (candidate.parent / previous.get("translated_pdf", "__missing__")).is_file()
            ):
                return {"id": previous["id"], "cached": True}
    job_id = uuid4().hex
    path = ROOT / job_id
    path.mkdir()
    (path / "source.pdf").write_bytes(data)
    save(
        path,
        {
            "id": job_id,
            "title": file.filename or "论文.pdf",
            "total": count,
            "status": "queued",
            "pages": [],
            "engine": engine,
            "cache_key": cache_key,
        },
    )
    schedule(job_id)
    return {"id": job_id}


@router.get("")
def history():
    items = []
    for entry in sorted(ROOT.glob("*/state.json"), key=lambda p: p.stat().st_mtime, reverse=True):
        state = read(entry.parent)
        if state.get("deleted"):
            continue
        if state.get("engine") == "babeldoc":
            items.append({k: state.get(k) for k in ("id", "title", "status", "total")})
    return {"items": items[:50]}


@router.delete("/{job_id}")
def delete_paper(job_id: str):
    path = folder(job_id)
    with store.connect() as database:
        database.execute("BEGIN IMMEDIATE")
        task = database.execute("SELECT status,lease FROM queue WHERE job=?", (job_id,)).fetchone()
        if task and task["status"] == "running":
            raise HTTPException(409, "论文正在处理，请完成后再删除")
        row = database.execute("SELECT state FROM documents WHERE id=?", (job_id,)).fetchone()
        state = json.loads(row[0]) if row else read(path)
        state["deleted"] = True
        state["status"] = "cancelled"
        database.execute(
            "UPDATE documents SET state=? WHERE id=?",
            (json.dumps(state, ensure_ascii=False), job_id),
        )
        database.execute("UPDATE queue SET status='cancelled',lease=0 WHERE job=?", (job_id,))
    # 删除与取消标记同步写入 state.json：即使数据库重建，启动时也不会把该任务重新带入
    with lock:
        temp = path / "state.tmp"
        temp.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
        temp.replace(path / "state.json")
    return {"deleted": True, "recoverable": True}


class PaperQuestion(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    page: int = Field(default=1, ge=1, le=30)
    mode: str = Field(default="auto", pattern="^(auto|text|paper|general|web|vision)$")
    selected_ids: list[str] = Field(default_factory=list, max_length=12)


chat_busy = set()


def read_chat(path):
    with store.connect() as c:
        row = c.execute("SELECT data FROM chats WHERE job=?", (path.name,)).fetchone()
        if row:
            return json.loads(row[0])
    return {"id": uuid4().hex, "messages": []}


def save_chat(path, chat):
    with store.connect() as c:
        c.execute(
            "INSERT INTO chats VALUES(?,?) ON CONFLICT(job) DO UPDATE SET data=excluded.data",
            (path.name, json.dumps(chat, ensure_ascii=False)),
        )


@router.get("/{job_id}/chat")
def get_chat(job_id: str):
    with lock:
        path = folder(job_id)
        chat = read_chat(path)
        save_chat(path, chat)
        return chat


@router.post("/{job_id}/chat/new")
def new_chat(job_id: str):
    with lock:
        path = folder(job_id)
        if job_id in chat_busy:
            raise HTTPException(409, "回答生成中，请稍后新建对话")
        old = read_chat(path)
        if old["messages"]:
            with store.connect() as c:
                c.execute(
                    "INSERT OR IGNORE INTO chat_archives VALUES(?,?,?)",
                    (old["id"], path.name, json.dumps(old, ensure_ascii=False)),
                )
        chat = {"id": uuid4().hex, "messages": []}
        save_chat(path, chat)
        return chat


@router.post("/{job_id}/ask")
def ask_paper(job_id: str, task: PaperQuestion):
    path = folder(job_id)
    if not task.question.strip():
        raise HTTPException(400, "请输入问题")
    with lock:
        if job_id in chat_busy:
            raise HTTPException(409, "当前论文正在生成回答，请稍后再发送")
        chat_busy.add(job_id)
        chat = read_chat(path)
    try:
        recent = []
        length = 0
        for message in reversed(chat["messages"][-20:]):
            length += len(message["content"])
            if length > 24000:
                break
            recent.insert(0, {"role": message["role"], "content": message["content"]})
        while recent and recent[0]["role"] != "user":
            recent.pop(0)
        from .chat_engine import answer

        result = answer(job_id, path, task, recent, complete)
        with lock:
            chat["messages"].extend(
                [
                    {
                        "role": "user",
                        "content": task.question,
                        "mode": task.mode,
                        "page": task.page,
                    },
                    {"role": "assistant", **result},
                ]
            )
            save_chat(path, chat)
        result["chat"] = chat
        return result
    except ValueError as exc:
        raise HTTPException(502, str(exc)) from None
    except Exception:
        raise HTTPException(502, "模型请求失败，请检查网络、模型权限或稍后重试") from None
    finally:
        with lock:
            chat_busy.discard(job_id)


@router.get("/{job_id}")
def status(job_id: str):
    state = read(folder(job_id))
    with store.connect() as c:
        queued = c.execute("SELECT status,lease FROM queue WHERE job=?", (job_id,)).fetchone()
    if state["status"] in ("running", "queued") and queued:
        state["status"] = queued["status"]
        # 仍标 running 但心跳已停（租约过期）：视为中断，避免前台永久转圈
        if state["status"] == "running" and (queued["lease"] or 0) < time.time():
            state["status"] = "interrupted"
    elif state["status"] == "running":
        state["status"] = "interrupted"
    return state


@router.post("/{job_id}/retry")
def retry(job_id: str):
    folder(job_id)
    schedule(job_id)
    return {"id": job_id}


@router.get("/{job_id}/pdf")
def pdf(job_id: str):
    return FileResponse(folder(job_id) / "source.pdf", media_type="application/pdf")


@router.get("/{job_id}/translated-pdf")
def translated_pdf(job_id: str):
    path = folder(job_id)
    state = read(path)
    if state.get("status") != "done" or not state.get("translated_pdf"):
        raise HTTPException(404, "译文 PDF 尚未生成")
    target = (path / state["translated_pdf"]).resolve()
    if not target.is_relative_to(path.resolve()) or not target.is_file():
        raise HTTPException(404, "译文文件不存在")
    return FileResponse(target, media_type="application/pdf")


@router.get("/{job_id}/evidence")
def document_evidence(job_id: str):
    path = folder(job_id)
    with fitz.open(path / "source.pdf") as pdf:
        pages = [
            {"page": i + 1, "width": p.rect.width, "height": p.rect.height}
            for i, p in enumerate(pdf)
        ]
    return {"pages": pages, "items": evidence.all_evidence(job_id, path)}


@router.get("/{job_id}/render/{page}")
def render_page(job_id: str, page: int):
    from fastapi.responses import Response

    path = folder(job_id)
    with fitz.open(path / "source.pdf") as pdf:
        if not 1 <= page <= len(pdf):
            raise HTTPException(404, "页码不存在")
        return Response(
            pdf[page - 1].get_pixmap(matrix=fitz.Matrix(1.3, 1.3)).tobytes("png"),
            media_type="image/png",
        )
