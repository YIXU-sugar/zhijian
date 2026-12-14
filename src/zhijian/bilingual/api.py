# -*- coding: utf-8 -*-
"""段落级双语翻译 API。

任务目录：``DATA_DIR/bilingual/<id>/``，内含 source.pdf、state.json、
blocks.json、translations.json、metrics.json、formulas/ 与 ``*_译文_v4.md``。
不建数据库，列表靠扫描 ``*/state.json``。
"""
import json
import re
import shutil
import threading
import time
from pathlib import Path
from uuid import uuid4

import pymupdf as fitz
from fastapi import APIRouter, HTTPException, UploadFile
from fastapi.responses import FileResponse

from ..config import DATA_DIR
from . import pipeline, render

router = APIRouter(prefix="/api/bilingual")

ROOT = DATA_DIR / "bilingual"
ROOT.mkdir(parents=True, exist_ok=True)
lock = threading.RLock()

MAX_BYTES = 20 * 1024 * 1024
ID_RE = re.compile(r"^[0-9a-f]{32}$")
IMAGE_RE = re.compile(r"^(?:EQ\d+|M\d+)\.png$")


# ==================== 任务目录 ====================
def _folder(job_id):
    """校验任务 id 并返回目录；id 非法或任务不存在一律 404。"""
    if not job_id or not ID_RE.match(job_id):
        raise HTTPException(404, "任务不存在")
    path = ROOT / job_id
    if not (path / "state.json").is_file():
        raise HTTPException(404, "任务不存在")
    return path


def _read(path):
    try:
        return json.loads((path / "state.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise HTTPException(404, "任务不存在") from None


def _write(path, state):
    """原子替换 state.json（临时文件 + replace，避免前端读到半个 JSON）。"""
    with lock:
        temp = path / "state.tmp"
        temp.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
        temp.replace(path / "state.json")


# ==================== 后台流水线 ====================
def _recover():
    """服务重启后把残留的排队/运行中任务标记为中断，避免永久转圈。

    翻译缓存仍在，用户点「重试」会复用已完成的段落。
    """
    for entry in ROOT.glob("*/state.json"):
        try:
            state = json.loads(entry.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if state.get("status") not in ("queued", "running"):
            continue
        state["status"] = "failed"
        state["progress"] = "已中断"
        state["error"] = "服务重启导致任务中断，请重试（已翻译段落会走缓存）"
        try:
            _write(entry.parent, state)
        except OSError:
            pass


_recover()


def _run(job_id):
    path = ROOT / job_id
    try:
        state = _read(path)
    except HTTPException:
        return

    def report(text):
        state["progress"] = text
        try:
            _write(path, state)
        except OSError:
            pass    # 任务目录被删除时静默放弃进度更新

    try:
        state["status"] = "running"
        state["progress"] = "准备中"
        _write(path, state)
        result = pipeline.run(str(path / "source.pdf"), str(path), progress=report)
        state["status"] = "done"
        state["progress"] = "完成"
        state["metrics"] = result.get("metrics") or {}
        state["duration"] = result.get("duration")
        state["md"] = Path(result["md"]).name if result.get("md") else ""
    except Exception as exc:  # noqa: BLE001 - 任务失败要落盘给前端展示
        state["status"] = "failed"
        state["progress"] = "失败"
        state["error"] = str(exc)[:300]
    finally:
        try:
            _write(path, state)
        except OSError:
            pass


# ==================== 接口 ====================
@router.post("")
async def upload(file: UploadFile):
    data = await file.read(MAX_BYTES + 1)
    await file.close()
    if len(data) > MAX_BYTES:
        raise HTTPException(413, "PDF 最大支持 20 MB")
    try:
        with fitz.open(stream=data, filetype="pdf") as pdf:
            if pdf.needs_pass or not 1 <= len(pdf) <= 30:
                raise ValueError()
            total = len(pdf)
    except Exception:
        raise HTTPException(400, "请上传未加密、1–30 页的有效 PDF") from None

    job_id = uuid4().hex
    path = ROOT / job_id
    path.mkdir()
    (path / "source.pdf").write_bytes(data)
    _write(path, {
        "id": job_id,
        "title": file.filename or "论文.pdf",
        "status": "queued",
        "total": total,
        "created": time.time(),
        "progress": "排队中",
    })
    threading.Thread(target=_run, args=(job_id,), daemon=True).start()
    return {"id": job_id}


@router.get("")
def history():
    items = []
    for entry in ROOT.glob("*/state.json"):
        try:
            state = json.loads(entry.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        items.append({
            key: state.get(key)
            for key in ("id", "title", "status", "total", "created", "progress", "metrics")
        })
    items.sort(key=lambda item: item.get("created") or 0, reverse=True)
    return {"items": items[:50]}


@router.post("/{job_id}/retry")
def retry(job_id: str):
    path = _folder(job_id)
    state = _read(path)
    if state.get("status") in ("queued", "running"):
        raise HTTPException(409, "任务正在进行中，请等待完成")
    state.update({"status": "queued", "progress": "排队中"})
    state.pop("error", None)
    _write(path, state)
    threading.Thread(target=_run, args=(job_id,), daemon=True).start()
    return {"id": job_id, "retried": True}


@router.get("/{job_id}")
def detail(job_id: str):
    return _read(_folder(job_id))


@router.get("/{job_id}/html")
def html(job_id: str):
    path = _folder(job_id)
    state = _read(path)
    blocks_file, trans_file = path / "blocks.json", path / "translations.json"
    if not blocks_file.is_file() or not trans_file.is_file():
        raise HTTPException(404, "译文尚未生成")
    blocks = json.loads(blocks_file.read_text(encoding="utf-8"))
    raw = json.loads(trans_file.read_text(encoding="utf-8"))
    translations = {}
    for key, value in (raw or {}).items():
        try:
            translations[int(key)] = value
        except (TypeError, ValueError):
            continue
    page = render.render_html(blocks, translations, str(path / "source.pdf"), str(path), scale=3)
    # render_html 生成的是相对路径 src="formulas/EQ1.png"，改成图片接口的绝对地址，
    # 这样前端把 html 塞进 iframe / srcdoc 也能直接显示公式
    page = page.replace('src="formulas/', f'src="/api/bilingual/{job_id}/image/')
    return {"html": page, "title": state.get("title") or "", "metrics": state.get("metrics") or {}}


@router.get("/{job_id}/image/{name}")
def image(job_id: str, name: str):
    path = _folder(job_id)
    if not IMAGE_RE.match(name):
        raise HTTPException(404, "图片不存在")
    target = path / "formulas" / name
    if not target.is_file():
        raise HTTPException(404, "图片不存在")
    return FileResponse(target, media_type="image/png")


@router.get("/{job_id}/markdown")
def markdown(job_id: str):
    path = _folder(job_id)
    candidates = sorted(path.glob("*_译文_v4.md"))
    if not candidates:
        raise HTTPException(404, "译文尚未生成")
    return FileResponse(candidates[0], media_type="text/markdown; charset=utf-8")


@router.delete("/{job_id}")
def delete(job_id: str):
    path = _folder(job_id)
    # 运行中的任务正在写 state.json，直接删目录会让后台线程继续消耗模型调用
    if _read(path).get("status") == "running":
        raise HTTPException(409, "任务正在翻译，请完成后再删除")
    shutil.rmtree(path, ignore_errors=True)
    return {"deleted": True}
