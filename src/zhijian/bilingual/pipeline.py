# -*- coding: utf-8 -*-
"""v4 段落级双语翻译流水线。

流程：版面解析 → 术语表 → 并发翻译（占位符校验 + 重试）→ 中英对照渲染，
并把 blocks / translations / metrics 落盘供前端直接使用。

由 paper-translator-agent/agent_v4.py 的 main() 改造而来：去掉 argparse / print，
改成一个可被 FastAPI 后台线程调用的 ``run(pdf_path, out_dir, progress=None)``。
"""
import concurrent.futures as cf
import hashlib
import json
import os
import re
import threading
import time

from ..config import DATA_DIR
from . import eval as eval_metrics
from . import layout, prompts, render
from .llm import call_llm, glossary_text, load_or_build_glossary

WORKERS = 8
MAX_ROUNDS = 3          # 占位符校验失败时的重试轮数
PROMPT_VERSION = "v4"   # 提示词改了这里要 +1，避免旧缓存串味
CACHE_FLUSH_EVERY = 10

CACHE_FILE = DATA_DIR / "bilingual" / ".cache" / "cache.json"


# ==================== 翻译缓存 ====================
def _read_cache():
    """读取跨任务复用的翻译缓存；损坏 / 不存在都退化为空缓存。"""
    try:
        with open(CACHE_FILE, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_cache(cache):
    CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
    temp = str(CACHE_FILE) + ".tmp"
    with open(temp, "w", encoding="utf-8") as f:
        json.dump(cache, f, ensure_ascii=False)
    os.replace(temp, CACHE_FILE)


# ==================== 上下文 / 段落合并 ====================
def _context(blocks, i):
    """上一块的原文尾巴 + 最近的章节标题，帮助模型延续术语与语域。"""
    parts = []
    # 标题自身不要再被"所在章节"带偏：模型会顺手复述上一节标题；上下文只给段落
    if blocks[i]["kind"] != "heading":
        for j in range(i - 1, -1, -1):
            if blocks[j]["kind"] == "heading":
                parts.append("【所在章节】" + blocks[j]["text"])
                break
    if i > 0 and blocks[i - 1]["kind"] in ("para", "caption"):
        tail = blocks[i - 1]["text"].replace("\n", " ")[-120:]
        parts.append("【上一段结尾】" + tail)
    return "\n".join(parts)


_TAIL_FORMULA_RE = re.compile(r"(?:!\[[^\]]*\]\([^)]*\)|⟦[^⟧\n]*⟧|\(\s*\d+[a-zA-Z]?\s*\))\s*$")
_SENT_END = set(".?!。：；;:")


def merge_continuations(blocks):
    """把被栏/页切断、但语法上同属一段的两段并成一段（只用于翻译，不改块结构）。"""
    merged = []
    i = 0
    while i < len(blocks):
        b = blocks[i]
        # 行间公式夹在一句话中间（"... we have ⟦EQ4⟧ / be the input rate ..."）：
        # 公式块本身单独渲染，但前后两段译文应该连起来，否则成稿出现两行"原文/译文"
        if (b["kind"] == "equation" and merged and merged[-1]["kind"] == "para"
                and i + 1 < len(blocks) and blocks[i + 1]["kind"] == "para"):
            prev = merged[-1]
            tail = _TAIL_FORMULA_RE.sub("", prev["text"].strip()).rstrip()
            nxt = blocks[i + 1]["text"].strip()
            if tail and nxt and tail[-1] not in _SENT_END and (nxt[0].islower() or nxt[0] in "([⟦"):
                prev["text"] = prev["text"].rstrip() + " " + nxt
                prev["eqs"].update(blocks[i + 1]["eqs"])
                i += 2
                continue
        merged.append(b)
        i += 1
        if b["kind"] != "para":
            continue
        while i < len(blocks) and merged[-1]["kind"] == "para" and blocks[i]["kind"] == "para":
            prev = merged[-1]
            tail = _TAIL_FORMULA_RE.sub("", prev["text"].strip()).rstrip()
            nxt = blocks[i]["text"].strip()
            if not tail or not nxt:
                break
            if tail[-1] in _SENT_END or not (nxt[0].islower() or nxt[0] == "("):
                break
            prev["text"] = prev["text"].rstrip() + " " + nxt
            prev["eqs"].update(blocks[i]["eqs"])
            i += 1
    return merged


# ==================== 单块翻译（含缓存与占位符重试） ====================
_SENT_SPLIT_RE = re.compile(r"(?<=[.!?])\s+(?=[A-Z⟦(\"'])")


def _translate_by_sentences(text, glossary, cache, cache_lock, stats):
    """整段公式太多、整段翻译总被模型打乱占位符时的兜底：按句子拆开逐句翻再拼回。

    每句通常只有 1-3 个占位符，模型复现的可靠性高得多；拼回后再整体校验一遍。
    """
    parts = [p.strip() for p in _SENT_SPLIT_RE.split(text) if p.strip()]
    if len(parts) < 2:
        return None
    outs = []
    for part in parts:
        user = prompts.build_user(part, glossary, "")
        key = hashlib.sha1(f"{PROMPT_VERSION}\x00{prompts.SYSTEM}\x00{user}".encode("utf-8")).hexdigest()
        with cache_lock:
            if key in cache:
                stats["hit"] += 1
                outs.append(cache[key])
                continue
        try:
            out = call_llm(prompts.SYSTEM, user)
        except Exception:  # noqa: BLE001 - 兜底失败就整体回退原文
            return None
        if not out or prompts.check_placeholders(part, out, order=False):
            return None
        with cache_lock:
            cache[key] = out
            stats["api"] += 1
            stats["done"] += 1
        outs.append(out)
    joined = " ".join(outs)
    if prompts.check_placeholders(text, joined, order=False):
        return None
    return joined


def _translate_one(idx, block, glossary, context, cache, cache_lock, stats):
    text = block["text"]
    user = prompts.build_user(text, glossary, context)
    key = hashlib.sha1(f"{PROMPT_VERSION}\x00{prompts.SYSTEM}\x00{user}".encode("utf-8")).hexdigest()

    with cache_lock:
        if key in cache:
            stats["hit"] += 1
            return idx, cache[key]

    problem = ""
    for round_no in range(MAX_ROUNDS):
        ask = user if not problem else user + (
            f"\n\n【上一次输出不合格】{problem}\n请重新翻译，务必原样保留所有 ⟦EQn⟧/⟦Mn⟧ 占位符，"
            "数量、顺序、位置都不能变。")
        out = None
        try:
            out = call_llm(prompts.SYSTEM, ask)
        except Exception as exc:  # noqa: BLE001 - 网络/限流都走重试
            problem = f"调用失败：{exc}"
            continue
        if not out or not out.strip():
            problem = "空输出"
            continue
        # 最后一轮只核对数量；占位符很多的退化块（公式被拆散）模型很难原序复现，也放宽
        strict = round_no < MAX_ROUNDS - 1 and len(prompts.placeholders_in(text)) <= 6
        issues = prompts.check_placeholders(text, out, order=strict)
        if not issues:
            with cache_lock:
                cache[key] = out
                stats["api"] += 1
                stats["done"] += 1
                if stats["done"] % CACHE_FLUSH_EVERY == 0:
                    _write_cache(cache)
            return idx, out
        problem = "；".join(issues)

    # 整段失败时按句子兜底，能救回大半公式密集的退化段落
    salvaged = _translate_by_sentences(text, glossary, cache, cache_lock, stats)
    if salvaged is not None:
        return idx, salvaged

    with cache_lock:
        stats["failed"] += 1
        stats.setdefault("failed_ids", []).append(idx)
    return idx, None


def _notify(progress, text):
    """progress 回调只是展示用，回调自身出错不应该中断翻译。"""
    if not progress:
        return
    try:
        progress(text)
    except Exception:  # noqa: BLE001 - 进度更新失败不影响主流程
        pass


def _write_json(path, value):
    temp = path + ".tmp"
    with open(temp, "w", encoding="utf-8") as f:
        json.dump(value, f, ensure_ascii=False)
    os.replace(temp, path)


# ==================== 主流程 ====================
def run(pdf_path: str, out_dir: str, progress=None) -> dict:
    """跑完一篇论文的 v4 段落级翻译。

    参数：
        pdf_path: 源 PDF 路径
        out_dir:  产物目录（译文 md、blocks.json、translations.json、metrics.json、formulas/）
        progress: 可选回调 ``progress(text: str)``，用于把进度写回任务状态

    返回：``{"md": 译文路径, "metrics": 指标, "translations": 译块数, "duration": 秒}``
    """
    t0 = time.time()
    pdf_path = str(pdf_path)
    out_dir = str(out_dir)
    os.makedirs(out_dir, exist_ok=True)
    stem = os.path.splitext(os.path.basename(pdf_path))[0]

    _notify(progress, "解析版面…")
    blocks = layout.build_blocks(pdf_path)
    blocks = merge_continuations(blocks)
    n_head = sum(1 for b in blocks if b["kind"] == "heading")
    n_eq = len({k for b in blocks for k in b["eqs"] if k.startswith("EQ")})
    n_inline = len({k for b in blocks for k in b["eqs"] if k.startswith("M")})
    _notify(progress, f"解析完成：{len(blocks)} 块 / 标题 {n_head} / 公式 {n_eq + n_inline}")

    _notify(progress, "生成术语表…")
    gloss_file = os.path.join(out_dir, f"术语表_{stem}.json")
    full_text = "\n".join(b["text"] for b in blocks if b["kind"] in ("para", "heading"))
    glossary = load_or_build_glossary(full_text, gloss_file)
    _notify(progress, f"术语表 {len(glossary)} 条")

    todo = [i for i, b in enumerate(blocks) if b["kind"] in ("heading", "para", "caption")]
    total = len(todo)
    cache = _read_cache()
    cache_lock = threading.Lock()
    stats = {"api": 0, "hit": 0, "done": 0, "failed": 0}
    translations = {}
    finished = 0
    _notify(progress, f"翻译 0/{total}")

    with cf.ThreadPoolExecutor(max_workers=WORKERS) as executor:
        futures = {
            executor.submit(_translate_one, i, blocks[i], glossary_text(glossary),
                            _context(blocks, i), cache, cache_lock, stats): i
            for i in todo
        }
        for future in cf.as_completed(futures):
            idx, out = future.result()
            if out is not None:
                translations[idx] = out
            finished += 1
            _notify(progress, f"翻译 {finished}/{total}")

    with cache_lock:
        _write_cache(cache)

    _notify(progress, "渲染对照译文…")
    md = render.render_markdown(blocks, translations, pdf_path, out_dir, scale=3)
    md_path = os.path.join(out_dir, f"{stem}_译文_v4.md")
    with open(md_path, "w", encoding="utf-8") as f:
        f.write(md)

    # 供前端直接消费的中间产物：blocks 原样（含 eqs 截图位置）、逐块译文、质量指标
    _write_json(os.path.join(out_dir, "blocks.json"), blocks)
    _write_json(os.path.join(out_dir, "translations.json"),
                {str(i): text for i, text in translations.items()})

    metrics = eval_metrics.metrics(md)
    metrics.update({
        "blocks": len(blocks),
        "headings": n_head,
        "eqs": n_eq,
        "inline": n_inline,
        "api": stats["api"],
        "cache_hits": stats["hit"],
        "failed": stats["failed"],
        "seconds": round(time.time() - t0, 1),
    })
    _write_json(os.path.join(out_dir, "metrics.json"), metrics)

    return {
        "md": md_path,
        "metrics": metrics,
        "translations": len(translations),
        "duration": metrics["seconds"],
    }
