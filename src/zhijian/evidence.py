"""基于程序坐标的段落和图片索引；公式属于候选类型，不保证语义识别。"""

import json
import re

import pymupdf as fitz

from . import store


def index(job, path):
    with store.connect() as c:
        if c.execute("SELECT 1 FROM evidence WHERE job=? LIMIT 1", (job,)).fetchone():
            return
        with fitz.open(path / "source.pdf") as pdf:
            rows = []
            for n, page in enumerate(pdf, 1):
                for i, block in enumerate(page.get_text("blocks"), 1):
                    if block[6] != 0:
                        continue
                    text = block[4].strip()
                    if not text:
                        continue
                    kind = (
                        "formula_candidate"
                        if sum(ch in "=∑∫≤≥∂" for ch in text) > 0
                        else "paragraph"
                    )
                    rows.append((job, f"E{n}_{i}", n, kind, json.dumps(list(block[:4])), text))
                for i, info in enumerate(page.get_image_info(), 1):
                    rect = fitz.Rect(info["bbox"]) & page.rect
                    if rect.is_empty or rect.width < 40 or rect.height < 40:
                        continue
                    # 图片的邻近原文用于检索，坐标始终来自 PDF。
                    near = fitz.Rect(
                        0,
                        max(0, rect.y0 - 60),
                        page.rect.width,
                        min(page.rect.height, rect.y1 + 100),
                    )
                    rows.append(
                        (
                            job,
                            f"IMG{n}_{i}",
                            n,
                            "image",
                            json.dumps(list(rect)),
                            page.get_textbox(near)[:1500] or f"Image page {n}",
                        )
                    )
                if hasattr(page, "cluster_drawings"):
                    for i, bounds in enumerate(
                        page.cluster_drawings(x_tolerance=12, y_tolerance=12), 1
                    ):
                        rect = fitz.Rect(bounds) & page.rect
                        if (
                            rect.is_empty
                            or rect.width < 100
                            or rect.height < 70
                            or rect.get_area() / page.rect.get_area() > 0.75
                        ):
                            continue
                        near = fitz.Rect(
                            0,
                            max(0, rect.y0 - 40),
                            page.rect.width,
                            min(page.rect.height, rect.y1 + 100),
                        )
                        rows.append(
                            (
                                job,
                                f"VEC{n}_{i}",
                                n,
                                "image",
                                json.dumps(list(rect)),
                                page.get_textbox(near)[:1500] or f"Vector figure page {n}",
                            )
                        )
            c.executemany("INSERT OR IGNORE INTO evidence VALUES(?,?,?,?,?,?)", rows)


def all_evidence(job, path):
    index(job, path)
    with store.connect() as c:
        rows = c.execute(
            "SELECT id,page,kind,bbox,text FROM evidence WHERE job=? ORDER BY page,id", (job,)
        ).fetchall()
    return [{**dict(r), "bbox": json.loads(r["bbox"])} for r in rows]


def retrieve(job, path, query, selected=None, page=None):
    rows = all_evidence(job, path)
    if selected:
        chosen = [r for r in rows if r["id"] in selected]
        if not chosen:
            raise ValueError("选中证据不存在")
        return chosen[:12]
    terms = set(re.findall(r"[a-z0-9_]+|[\u4e00-\u9fff]", query.lower()))

    def score(r):
        text = r["text"].lower()
        return sum(1 for t in terms if t in text) + (2 if page == r["page"] else 0)

    ranked = sorted(rows, key=score, reverse=True)
    return ranked[:12]
