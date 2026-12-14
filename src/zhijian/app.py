"""纸间：本地 BabelDOC 对照阅读与论文问答。"""

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import store
from .bilingual.api import router as bilingual_router
from .config import DATA_DIR, WEB_DIR
from .jobs import router

app = FastAPI(title="纸间 · 论文阅读")
app.include_router(router)
app.include_router(bilingual_router)


@app.middleware("http")
async def access_control(request: Request, call_next):
    if request.url.path.startswith("/api/") and request.method != "GET":
        origin = request.headers.get("origin")
        if origin and origin != str(request.base_url).rstrip("/"):
            return JSONResponse({"detail": "来源校验失败"}, status_code=403)
    return await call_next(request)


# 单人模式：导入尚未登记的旧数据，不覆盖数据库中的现有记录。
def import_local_data():
    import json

    from .jobs import ROOT as uploads

    with store.connect() as database:
        for file in uploads.glob("*/state.json"):
            try:
                state = json.loads(file.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue  # 单个 state.json 损坏不应拖垮整个服务启动
            # 启动只读取已成功与排队中的论文；中断 / 失败 / 已取消的残留一律不载入
            if state.get("deleted") or state.get("status") not in ("done", "queued"):
                continue
            database.execute(
                "INSERT OR IGNORE INTO documents(id,owner,state) VALUES(?,NULL,?)",
                (file.parent.name, json.dumps(state, ensure_ascii=False)),
            )
            if state.get("status") == "queued":
                # 等待中的论文重新排队；已有队列记录（尤其是 cancelled）保持不变
                database.execute(
                    "INSERT OR IGNORE INTO queue(job,status) VALUES(?,'queued')",
                    (file.parent.name,),
                )
            chat = file.parent / "chat.json"
            try:
                if chat.exists():
                    database.execute(
                        "INSERT OR IGNORE INTO chats VALUES(?,?)",
                        (file.parent.name, chat.read_text(encoding="utf-8")),
                    )
            except (OSError, ValueError):
                pass
            for archive in file.parent.glob("chat-*.json"):
                try:
                    body = archive.read_text(encoding="utf-8")
                except OSError:
                    continue
                database.execute(
                    "INSERT OR IGNORE INTO chat_archives VALUES(?,?,?)",
                    (archive.stem, file.parent.name, body),
                )


store.recover()
import_local_data()
app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")


@app.get("/healthz")
def healthz():
    """服务自检：数据库可读、数据目录可写。"""
    try:
        with store.connect() as database:
            database.execute("SELECT 1").fetchone()
        probe = DATA_DIR / ".health"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink(missing_ok=True)
    except Exception:
        return JSONResponse({"ok": False, "detail": "数据库或数据目录不可用"}, status_code=503)
    return {"ok": True, "data_dir": str(DATA_DIR), "static": (WEB_DIR / "index.html").is_file()}


@app.get("/")
def index():
    return FileResponse(WEB_DIR / "index.html")


@app.get("/bilingual")
def bilingual():
    page = WEB_DIR / "bilingual.html"
    if not page.is_file():
        raise HTTPException(404, "双语对照页面尚未就绪")
    return FileResponse(page)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=8002)
