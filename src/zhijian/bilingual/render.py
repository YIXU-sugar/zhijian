# -*- coding: utf-8 -*-
"""render.py —— 把 layout 产出的 block + 译文渲染成「中英对照」Markdown / HTML。

与 layout.py 的契约（本模块只消费 block，不实现解析）：
    block = {
        "kind": "heading" | "para" | "caption" | "equation" | "refs" | "meta",
        "level": int,
        "page": int,
        "text": str,          # 含 ⟦EQ1⟧ / ⟦M1⟧ 占位符
        "eqs": {
            "EQ1": {"page": 0, "bbox": [x0, y0, x1, y1], "display": True},
            "M1":  {"page": 0, "bbox": [x0, y0, x1, y1], "display": False},
        },
        "number": str,        # 公式编号，如 "(3)"
    }

渲染约定：
- translations: {blocks 列表下标: 中文译文}；只有 heading / para / caption 需要译文。
- ⟦EQn⟧（display=True） -> 单独成行的 ![](formulas/EQn.png)，有 number 时图后跟 " (3)"。
- ⟦Mn⟧（display=False） -> 就近内联的 ![](formulas/Mn.png)。
- 公式图由本模块用 PyMuPDF 按 bbox 截图，写入 out_dir/formulas/<占位符名>.png，
  同名覆盖，天然幂等。
- render_markdown / render_html 只返回字符串，不写 md/html 文件（调用方自行落盘）；
  唯一副作用是公式 PNG。

契约未写明处的假设：
- 占位符名（EQ1、M1 …）全文唯一；若同名出现在不同 bbox，按首次出现截图并告警。
- 截图页以 eqs[name]["page"] 为准，block 的 page 字段不参与截图。
- level=1 的 heading 渲染成 "##"（"#" 留给文档标题）。
- 某块缺译文时回退为原文并告警，不抛异常。
"""
import html as _html
import os
import re
import sys

import pymupdf as fitz

PH_RE = re.compile(r"⟦(?:EQ|M)\d+⟧")
FORMULA_SUBDIR = "formulas"   # 相对 out_dir，也是 md 里图片的相对路径前缀

# run-in 式标题（Definition 3.1 / Lemma 3.2 / Proof: Step 1 …），原文是行内加粗，不该进大纲
_RUNIN_HEADING_RE = re.compile(
    r"^(?:定义|引理|定理|推论|注|证明|注释|假设|命题|性质)\s*[\d一二三四五六七八九十：:]"
    r"|^第[一二三四五六七八九十\d]+\s*步")
_RUNIN_HEADING_RE_EN = re.compile(
    r"^(?:Definition|Lemma|Theorem|Corollary|Remark|Proof|Assumption|Proposition)\b"
    r"|^Step\s*\d")


# ==================== 小工具 ====================
def _warn(msg: str) -> None:
    print(f"警告：{msg}", file=sys.stderr)


def _level_int(value) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 1


def _heading_hashes(level) -> str:
    """level=1 -> '##'；level 越大 # 越多，最多 6 级（'#' 留给文档标题）。"""
    return "#" * max(2, min(_level_int(level) + 1, 6))


def _iter_placeholder_parts(text: str):
    """把文本按占位符切成若干段，yield (is_placeholder, chunk)。"""
    text = text or ""
    pos = 0
    for match in PH_RE.finditer(text):
        if match.start() > pos:
            yield False, text[pos:match.start()]
        yield True, match.group(0)
        pos = match.end()
    if pos < len(text):
        yield False, text[pos:]


def _is_display(name: str, meta) -> bool:
    if isinstance(meta, dict) and "display" in meta:
        return bool(meta["display"])
    return name.startswith("⟦EQ")


def _bare(name: str) -> str:
    """'⟦EQ1⟧' -> 'EQ1'（容忍已去掉括号的名字）。"""
    return name[1:-1] if name.startswith("⟦") else name


def _token(name: str) -> str:
    """'EQ1' -> '⟦EQ1⟧'（容忍已是占位符形式）。"""
    return name if name.startswith("⟦") else f"⟦{name}⟧"


def _eq_meta(eqs, placeholder: str):
    """eqs 的 key 是裸名字（'EQ1'）；容忍误写成 '⟦EQ1⟧' 的情况。"""
    if not isinstance(eqs, dict):
        return None
    meta = eqs.get(_bare(placeholder))
    if meta is None:
        meta = eqs.get(placeholder)
    return meta


def _inline_text(name: str, meta):
    """行内公式（display=False）且 eqs 带 'text' 字段时返回解码文本；否则 None（走截图）。

    631 个行内变量如果都截图会在正文插几百张小图、基线错位，因此新 layout 会给
    行内 eq 附 "text"（如 "S(t)"）。老数据没有该字段 → 保持截图，向后兼容。
    """
    if not isinstance(meta, dict):
        return None
    if _is_display(name, meta):
        return None
    raw = meta.get("text")
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    return None


def _meta_key(meta):
    """用于判断同名占位符的 bbox 是否一致。"""
    if not isinstance(meta, dict):
        return None
    bbox = meta.get("bbox")
    try:
        bbox = tuple(round(float(v), 1) for v in bbox)
    except (TypeError, ValueError):
        bbox = None
    return (meta.get("page"), bbox)


def _normalize_translations(translations) -> dict:
    """把 {block 下标: 译文} 规整成 {int: str}；容忍 key 为数字字符串或传 list。"""
    if translations is None:
        return {}
    if isinstance(translations, dict):
        items = translations.items()
    elif isinstance(translations, (list, tuple)):
        items = enumerate(translations)
    else:
        return {}
    trans = {}
    for key, value in items:
        if not isinstance(value, str) or not value.strip():
            continue
        try:
            idx = int(key)
        except (TypeError, ValueError):
            continue
        trans[idx] = value
    return trans


def _warn_missing_translations(blocks, trans) -> None:
    need = ("heading", "para", "caption")
    missing = [i for i, block in enumerate(blocks)
               if block.get("kind") in need and i not in trans]
    if missing:
        shown = "、".join(str(i) for i in missing[:10])
        more = " 等" if len(missing) > 10 else ""
        _warn(f"{len(missing)} 个区块缺少译文，已回退为原文（下标：{shown}{more}）")


def _doc_title(blocks, trans) -> str:
    """文档标题 = 第一个 heading 的译文（没有 heading / 译文时回退原文，仍没有则为空）。"""
    for idx, block in enumerate(blocks):
        if block.get("kind") != "heading":
            continue
        zh = trans.get(idx)
        raw = zh if isinstance(zh, str) and zh.strip() else (block.get("text") or "")
        return re.sub(r"\s+", " ",
                      _drop_placeholders(raw, block.get("eqs"))).strip()
    return ""


# ==================== 公式截图 ====================
def _collect_eqs(blocks):
    """返回 (按正文出现顺序的占位符名列表, {名字: eq 元数据})。"""
    metas, warned = {}, set()
    for block in blocks:
        for raw_name, meta in (block.get("eqs") or {}).items():
            name = _token(raw_name)
            if not name or name in warned:
                continue
            if name in metas and metas[name] is not None and meta is not None:
                if _meta_key(metas[name]) != _meta_key(meta):
                    warned.add(name)
                    _warn(f"占位符 ⟦{name}⟧ 在不同块里的 bbox 不一致，按首次出现的位置截图")
                continue
            metas[name] = meta

    order, seen = [], set()
    for block in blocks:
        for name in PH_RE.findall(block.get("text") or ""):
            if name not in seen:
                seen.add(name)
                order.append(name)
    order.extend(name for name in metas if name not in seen)
    return order, metas


def _render_equation_images(doc, names, metas, out_dir, scale) -> int:
    """把每个占位符对应的 PDF 区域截图到 out_dir/formulas/<名字>.png，返回成功张数。"""
    fdir = os.path.join(out_dir, FORMULA_SUBDIR)
    os.makedirs(fdir, exist_ok=True)
    matrix = fitz.Matrix(scale, scale)
    n_ok = 0
    for name in names:
        meta = metas.get(name)
        if _inline_text(name, meta) is not None:
            continue                       # 行内公式改输出解码文字，无需截图
        if (not isinstance(meta, dict) or meta.get("page") is None
                or not meta.get("bbox")):
            _warn(f"占位符 ⟦{name}⟧ 缺少 page/bbox，无法截图；渲染时保留原占位符")
            continue
        try:
            page_no = int(meta["page"])
            x0, y0, x1, y1 = (float(v) for v in meta["bbox"])
            if x1 <= x0 or y1 <= y0:
                raise ValueError(f"bbox 不是有效矩形：{meta['bbox']}")
            page = doc[page_no]
            rect = fitz.Rect(x0, y0, x1, y1) & page.rect   # 裁剪到页面内
            if rect.is_empty:
                raise ValueError("bbox 与页面没有交集")
            pix = page.get_pixmap(clip=rect, matrix=matrix)
            pix.save(os.path.join(fdir, f"{_bare(name)}.png"))
            n_ok += 1
        except Exception as exc:  # noqa: BLE001 - 单张图失败不应中断整篇渲染
            _warn(f"占位符 ⟦{name}⟧ 截图失败"
                  f"（page={meta.get('page')}, bbox={meta.get('bbox')}）：{exc}")
    return n_ok


def _render_images(blocks, pdf_path: str, out_dir: str, scale) -> int:
    names, metas = _collect_eqs(blocks)
    doc = fitz.open(pdf_path)
    try:
        return _render_equation_images(doc, names, metas, out_dir, scale)
    finally:
        doc.close()


# ==================== Markdown ====================
def _fill_md(text, eqs, number: str = "") -> str:
    """把文本里的占位符替换成 Markdown 图片；display 公式单独成行并跟编号。"""
    parts = []
    for is_ph, chunk in _iter_placeholder_parts(text):
        if not is_ph:
            parts.append(chunk)
            continue
        meta = _eq_meta(eqs, chunk)
        if meta is None:                      # 元数据缺失：保留占位符便于发现
            parts.append(chunk)
            continue
        name = _bare(chunk)
        inline = _inline_text(chunk, meta)
        if inline is not None:                # 新数据：行内公式输出文字，不截图
            parts.append(inline)
            continue
        if _is_display(chunk, meta):
            line = f"![]({FORMULA_SUBDIR}/{name}.png)"
            if number:
                line += f" {number}"
            parts.append(f"\n\n{line}\n\n")
        else:
            parts.append(f"![]({FORMULA_SUBDIR}/{name}.png)")
    text_out = "".join(parts)
    # 行间公式前后可能残留空格：清掉行尾 / 行首空白，再压多余空行
    text_out = re.sub(r"[ \t]+\n", "\n", text_out)
    text_out = re.sub(r"\n[ \t]+", "\n", text_out)
    return re.sub(r"\n{3,}", "\n\n", text_out)


def _drop_placeholders(text: str, eqs=None) -> str:
    """译文侧兜底：删掉残留占位符（公式图已由原文侧展示，避免标题/题注里出现图片或 ⟦⟧）。

    行内公式若有解码文字（eqs[name]["text"]）则替换成该文字；行间公式直接删掉。
    只对 heading / caption / 文档标题这类短文本使用；para 译文照常回填。
    """
    if not text:
        return ""

    def _repl(match):
        meta = _eq_meta(eqs, match.group(0)) if eqs else None
        inline = _inline_text(match.group(0), meta)
        return inline or ""

    text_out = PH_RE.sub(_repl, text)
    text_out = re.sub(r"[（(]\s*[)）]", "", text_out)      # 占位符独占括号时删掉空括号
    text_out = re.sub(r"[\u3000 \t]{2,}", " ", text_out)   # 压重复空格
    text_out = re.sub(r"[\u3000 \t]+([,.;:!?，。；：！？、）】])", r"\1", text_out)
    return text_out.strip()


def _md_block(block, zh, refs_header: bool = True):
    """渲染单个 block；返回 None 表示该块不输出（meta / 空块 / 未知类型）。"""
    kind = block.get("kind")
    text = block.get("text") or ""
    eqs = block.get("eqs") or {}
    number = (block.get("number") or "").strip()

    if kind == "meta":
        return None

    if kind == "refs":
        # 标题行（REFERENCES）由 > 引用头统一提供，正文里去掉，避免重复
        body = re.sub(r"(?i)^\s*references\s*\n?", "", text.strip("\n"), count=1)
        if not body.strip():
            return None
        # 标题只在第一个 refs 块加一次（layout 可能把参考文献拆成多块）
        return ("> 参考文献（保留原文）\n\n" if refs_header else "") + body

    if kind == "heading":
        zh_text = _drop_placeholders(
            (zh if isinstance(zh, str) and zh.strip() else text), eqs).strip()
        if not zh_text:
            zh_text = _drop_placeholders(text, eqs).strip()
        zh_text = re.sub(r"\s+", " ", zh_text)  # 标题译文里混进多行（复述上一节标题）时压成一行
        src = _fill_md(text, eqs, number).strip()
        # run-in 式条目（Definition/Lemma/Theorem/Proof …）原文里是加粗行内标题，
        # 不该占掉大纲层级，退化成加粗行
        if _RUNIN_HEADING_RE.match(zh_text) or _RUNIN_HEADING_RE_EN.match(text):
            return f"**{zh_text}**\n\n*{src}*"
        return f"{_heading_hashes(block.get('level'))} {zh_text}\n\n*{src}*"

    if kind == "caption":
        zh_text = _drop_placeholders(
            (zh if isinstance(zh, str) and zh.strip() else text), eqs).strip()
        if not zh_text:
            zh_text = _drop_placeholders(text, eqs).strip()
        src = _fill_md(text, eqs, number).strip()
        return f"*{zh_text}*\n\n*{src}*"

    if kind == "para":
        src = _fill_md(text, eqs, number).strip()
        # 纯公式段（去掉图片/占位符后没有真正的英文单词）不重复出 原文/译文 两遍，只放公式一次
        plain = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", src)
        words = re.findall(r"[A-Za-z]{2,}", plain)
        if len(words) < 4 and not re.search(r"[.!?]\s*$", plain):
            imgs = re.findall(r"!\[[^\]]*\]\([^)]*\)", src)
            return "\n\n".join(imgs) if imgs else None
        if not (isinstance(zh, str) and zh.strip()):
            return f"{src}\n\n> （本段未翻译，保留原文）"  # 避免原文/译文重复
        dst = _fill_md(zh if isinstance(zh, str) and zh.strip() else text,
                       eqs, number).strip()
        return f"**原文**：\n{src}\n\n**译文**：\n{dst}"

    if kind == "equation":
        names = PH_RE.findall(text)
        if not names:
            raw = text.strip()
            return raw or None
        lines = []
        for name in names:
            meta = _eq_meta(eqs, name)
            if meta is None:
                lines.append(name)
                continue
            inline = _inline_text(name, meta)
            if inline is not None:
                lines.append(inline)
                continue
            line = f"![]({FORMULA_SUBDIR}/{_bare(name)}.png)"
            if number:
                line += f" {number}"
            lines.append(line)
        return "\n\n".join(lines)

    _warn(f"未知 block kind={kind!r}，已跳过")
    return None


def render_markdown(blocks, translations, pdf_path: str, out_dir: str,
                    scale: int = 3) -> str:
    """渲染中英对照 Markdown 并返回字符串（不写文件；公式图写到 out_dir/formulas/）。"""
    blocks = list(blocks or [])
    trans = _normalize_translations(translations)
    _render_images(blocks, pdf_path, out_dir, scale)
    _warn_missing_translations(blocks, trans)

    title = _doc_title(blocks, trans)
    title_idx = next((i for i, b in enumerate(blocks) if b.get("kind") == "heading"), None)
    en_title = ""
    if title_idx is not None:
        en_title = _drop_placeholders(blocks[title_idx].get("text") or "",
                                      blocks[title_idx].get("eqs")).strip()
    chunks = ["# " + title if title else "#"]
    if en_title and en_title != title:
        chunks.append(f"*{en_title}*")
    refs_seen = False
    last_heading = None
    for idx, block in enumerate(blocks):
        if idx == title_idx:
            continue  # 文档标题已在第一行输出，块里不再重复
        if block.get("kind") == "heading":
            key = re.sub(r"\s+", "", (block.get("text") or ""))
            if key == last_heading:
                continue  # 同一标题紧挨着被 layout 识别两次（如 D. 小节重复），只保留一次
            last_heading = key
        is_refs = block.get("kind") == "refs"
        piece = _md_block(block, trans.get(idx), refs_header=not refs_seen)
        if piece:
            chunks.append(piece)
        if is_refs and piece:
            refs_seen = True
    md = "\n\n".join(chunks)
    return re.sub(r"\n{3,}", "\n\n", md).rstrip() + "\n"


# ==================== HTML（可选：双栏对照） ====================
_CSS = """
:root { color-scheme: light dark; }
* { box-sizing: border-box; }
body {
  margin: 0;
  background: #f4f5f7;
  color: #1f2328;
  font-family: -apple-system, "Segoe UI", "Microsoft YaHei",
               "Noto Sans CJK SC", "Source Han Sans SC", sans-serif;
  line-height: 1.75;
  font-size: 16px;
}
.doc { max-width: 1180px; margin: 0 auto; padding: 28px 18px 72px; }
.doc-title { margin: 0 0 26px; text-align: center; font-size: 1.85em; line-height: 1.4; }
.blk {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(0, 1fr);
  gap: 0 22px;
  margin: 0 0 18px;
  padding: 14px 18px;
  background: #fff;
  border: 1px solid #e3e6ea;
  border-radius: 10px;
}
.blk .src { min-width: 0; padding-right: 18px; border-right: 1px dashed #ccd2d9; }
.blk .dst { min-width: 0; }
.blk p { margin: 0 0 0.8em; }
.blk p:last-child { margin-bottom: 0; }
.orig-head { font-weight: 600; opacity: 0.72; }
.blk h2, .blk h3, .blk h4, .blk h5, .blk h6 { margin: 0; line-height: 1.45; }
.blk .caption { font-style: italic; }
.blk .caption.dst { font-style: normal; }
.eq-block { display: block; text-align: center; margin: 10px 0; }
.eq-img { display: block; max-width: 100%; height: auto; margin: 0 auto; }
.inline-eq { max-width: 100%; vertical-align: middle; }
.eq-no { margin-left: 0.45em; opacity: 0.75; font-size: 0.92em; white-space: nowrap; }
.blk-span { grid-template-columns: minmax(0, 1fr); }
.note { margin: 0 0 10px; opacity: 0.7; font-size: 0.92em; }
.refs { white-space: pre-wrap; font-size: 0.92em; line-height: 1.65; }
@media (max-width: 760px) {
  .blk { grid-template-columns: minmax(0, 1fr); }
  .blk .src {
    padding-right: 0;
    border-right: 0;
    border-bottom: 1px dashed #ccd2d9;
    padding-bottom: 10px;
    margin-bottom: 10px;
  }
}
@media (prefers-color-scheme: dark) {
  body { background: #141517; color: #d7dae0; }
  .blk { background: #1c1e21; border-color: #2c3036; }
  .blk .src { border-color: #3a3f46; }
  .doc-title { color: #e8eaed; }
  .eq-img, .inline-eq { filter: invert(1) hue-rotate(180deg); }
  .refs, .note { color: #aeb4bc; }
}
""".strip()


def _html_img(name: str, display: bool, number: str, eqs) -> str:
    src = f"{FORMULA_SUBDIR}/{_bare(name)}.png"
    alt = _html.escape(_bare(name), quote=True)
    if display:
        no = f'<span class="eq-no">{_html.escape(number)}</span>' if number else ""
        return (f'<span class="eq-block"><img class="eq-img" src="{src}" '
                f'alt="{alt}">{no}</span>')
    return f'<img class="inline-eq" src="{src}" alt="{alt}">'


def _html_fill(text, eqs, number: str = "") -> str:
    parts = []
    for is_ph, chunk in _iter_placeholder_parts(text):
        if not is_ph:
            # 段内软换行折叠成空格；空行分段由 _html_paragraphs 处理
            parts.append(_html.escape(re.sub(r"\s*\n\s*", " ", chunk), quote=False))
            continue
        meta = _eq_meta(eqs, chunk)
        if meta is None:
            parts.append(_html.escape(chunk, quote=False))
            continue
        inline = _inline_text(chunk, meta)
        if inline is not None:            # 行内公式输出解码文字，不插小图
            parts.append(_html.escape(inline, quote=False))
            continue
        display = _is_display(chunk, meta)
        parts.append(_html_img(chunk, display, number if display else "", eqs))
    return "".join(parts)


def _html_paragraphs(text, eqs, number: str = "") -> str:
    paragraphs = [p for p in re.split(r"\n\s*\n", text or "") if p.strip()]
    return "".join(f"<p>{_html_fill(p, eqs, number)}</p>" for p in paragraphs)


def _html_block(idx: int, block, zh, refs_header: bool = True):
    kind = block.get("kind")
    text = block.get("text") or ""
    eqs = block.get("eqs") or {}
    number = (block.get("number") or "").strip()
    bid = f"blk-{idx:03d}"

    if kind == "meta":
        return None

    if kind == "refs":
        body = _html.escape(text.strip("\n"), quote=False)
        note = ('<div class="note">参考文献（保留原文）</div>'
                if refs_header else "")
        return (f'<section class="blk blk-span" id="{bid}">'
                f'{note}<div class="refs">{body}</div></section>')

    if kind == "heading":
        level = max(2, min(_level_int(block.get("level")) + 1, 6))
        zh_text = _drop_placeholders(
            zh if isinstance(zh, str) and zh.strip() else text, eqs)
        if not zh_text:
            zh_text = _drop_placeholders(text, eqs)
        return (f'<section class="blk" id="{bid}">'
                f'<div class="src"><div class="orig-head">'
                f'{_html_fill(text, eqs, number)}</div></div>'
                f'<div class="dst"><h{level}>'
                f'{_html_fill(zh_text, eqs, number)}</h{level}></div></section>')

    if kind == "caption":
        zh_text = _drop_placeholders(
            zh if isinstance(zh, str) and zh.strip() else text, eqs)
        if not zh_text:
            zh_text = _drop_placeholders(text, eqs)
        return (f'<section class="blk" id="{bid}">'
                f'<div class="src"><p class="caption">'
                f'{_html_fill(text, eqs, number)}</p></div>'
                f'<div class="dst"><p class="caption dst">'
                f'{_html_fill(zh_text, eqs, number)}</p></div></section>')

    if kind == "para":
        zh_text = zh if isinstance(zh, str) and zh.strip() else text
        src_html = _html_paragraphs(text, eqs, number) or "<p></p>"
        dst_html = _html_paragraphs(zh_text, eqs, number) or "<p></p>"
        return (f'<section class="blk" id="{bid}">'
                f'<div class="src">{src_html}</div>'
                f'<div class="dst">{dst_html}</div></section>')

    if kind == "equation":
        names = PH_RE.findall(text)
        if not names:
            raw = text.strip()
            if not raw:
                return None
            return (f'<section class="blk blk-span" id="{bid}">'
                    f'<div class="dst">{_html.escape(raw, quote=False)}</div></section>')
        imgs = []
        for name in names:
            meta = _eq_meta(eqs, name)
            if meta is None:
                imgs.append(_html.escape(name, quote=False))
            else:
                inline = _inline_text(name, meta)
                if inline is not None:
                    imgs.append(_html.escape(inline, quote=False))
                else:
                    imgs.append(_html_img(name, True, number, eqs))
        return (f'<section class="blk blk-span" id="{bid}">'
                f'<div class="dst">{"".join(imgs)}</div></section>')

    _warn(f"未知 block kind={kind!r}，已跳过")
    return None


def render_html(blocks, translations, pdf_path: str, out_dir: str,
                scale: int = 3) -> str:
    """渲染双栏 HTML 对照页并返回字符串（不写文件；公式图写到 out_dir/formulas/）。"""
    blocks = list(blocks or [])
    trans = _normalize_translations(translations)
    _render_images(blocks, pdf_path, out_dir, scale)
    _warn_missing_translations(blocks, trans)

    title = _doc_title(blocks, trans)
    esc_title = _html.escape(title, quote=False)
    title_idx = next((i for i, b in enumerate(blocks) if b.get("kind") == "heading"), None)
    body, refs_seen = [], False
    for idx, block in enumerate(blocks):
        if idx == title_idx:
            continue  # 文档标题已在 <h1 class="doc-title"> 输出
        piece = _html_block(idx, block, trans.get(idx), refs_header=not refs_seen)
        if piece:
            body.append(piece)
        if block.get("kind") == "refs" and piece:
            refs_seen = True
    body = "\n".join(piece for piece in body if piece)
    return (
        "<!DOCTYPE html>\n"
        '<html lang="zh-CN">\n<head>\n'
        '<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"<title>{esc_title}</title>\n"
        f"<style>{_CSS}</style>\n"
        "</head>\n<body>\n"
        '<main class="doc">\n'
        f'<h1 class="doc-title">{esc_title}</h1>\n'
        f"{body}\n"
        "</main>\n</body>\n</html>\n"
    )


if __name__ == "__main__":
    print(__doc__)
