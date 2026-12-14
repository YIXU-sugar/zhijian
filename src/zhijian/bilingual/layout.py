# -*- coding: utf-8 -*-
"""layout.py — 英文学术 PDF 版面解析（纯本地，不调 API）。

对外唯一入口::

    build_blocks(pdf_path: str) -> list[dict]

返回按阅读顺序排列的 block 列表，每个 block::

    {
      "kind":   "heading" | "para" | "caption" | "equation" | "refs" | "meta",
      "level":  int,          # heading 层级 1-3，其他 0
      "page":   int,          # 0-based
      "text":   str,          # heading/para/caption/refs 的文字，含 ⟦EQ1⟧/⟦M1⟧ 占位符；
                              # equation/meta 为 ""
      "eqs":    {             # 占位符名 -> 截图位置
          "EQ1": {"page": 0, "bbox": [x0, y0, x1, y1], "display": True},
          "M1":  {"page": 0, "bbox": [x0, y0, x1, y1], "display": False},
      },
      "number": str,          # equation 右侧编号，如 "(3)"；没有则 ""
    }

处理流程：
1. 从 ``page.get_text("dict")`` 取所有 span，按 y 聚成视觉行（容差 3pt），过滤页眉页脚/页码/分隔线；
2. 双栏判定（中线两侧都有正文、中线附近无跨栏文字）后，按 span 的 x 中心分左右栏，
   每页先读完左栏再读右栏；跨越中线的整行（标题、整幅图题注）按 y 作为分带线插入；
3. 行分类：caption / heading / equation / refs / meta / para；
4. 行内公式（PUA span 或相邻短碎片）合成 ⟦Mn⟧（display=False）；连续公式行聚成
   公式带，在所在段落文字里留 ⟦EQn⟧（display=True），右侧编号从 clip 中剔除放进 number；
5. 段落合并：同栏、行距 < 1.6 倍行高、上一行不以句末标点结尾才并入同段；
6. 出现整行 REFERENCES 后，剩余所有行归为 refs（原样保留、不翻译）。

纯本地，无外部依赖（除 PyMuPDF）。
"""

from __future__ import annotations

import collections
import re

import pymupdf as fitz

__all__ = ["build_blocks"]

# --------------------------------------------------------------------------- #
# 常量 / 正则
# --------------------------------------------------------------------------- #

PUA_RE = re.compile("[\ue000-\uf8ff]")

# 数学 unicode（希腊字母、数学运算符、数学字母数字符号等）
_MATH_UNICODE_RE = re.compile(
    "["
    "\u0370-\u03ff"
    "\U0001D400-\U0001D7FF"
    "\u2100-\u214f"
    "\u2190-\u21ff"
    "\u2200-\u22ff"
    "\u2300-\u23ff"
    "\u27c0-\u27ef"
    "\u2a00-\u2aff"
    "\u2b30-\u2b4c"
    "]"
)

# 数学字符（契约：括号、等号、加减乘除、数字都算数学字符）
MATH_CHARS = set(
    "0123456789"
    "()[]{}"
    "<>|"
    "=+-*/^_~%@&"
    "×÷·±∓∑∏∫√∞∂∇≤≥≠≈≡∈∉⊂⊆⊃⊇∪∩∅∀∃∧∨¬→←↔⇒⇔⊕⊗⊥∥∠∝∼≪≫−–"
    "αβγδεζηθικλμνξοπρστυφχψω"
    "ΑΒΓΔΕΖΗΘΙΚΛΜΝΞΟΠΡΣΤΥΦΧΨΩ"
)

# 只含这些字符的 span 视为纯数学碎片（无字母）
_PURE_MATH = MATH_CHARS | set(",.:;!'\"?—")

# 真正的数学核心字符（数字/运算符/括号/希腊字母，不含纯标点）：
# 一个 span 必须至少含一个核心字符才可能作为行内公式 run 的起点，
# 单独的 "," / "." 只能作为碎片被相邻 run 吸收，不能自己开一个 run。
_MATH_CORE = MATH_CHARS - set(",.:;!'\"?—")

_PUA_LO, _PUA_HI = 0xE000, 0xF8FF
_SYM_OFFSET = 0xF000  # Symbol 字体 PUA 编码：ord(ch) - 0xF000 == ASCII 码

_SEPARATOR_RE = re.compile(r"^[_\s\-—–·.\u2500\u2550]{5,}$")

_HEADING_NUM_RE = re.compile(r"^((?:[IVXLC]+|[A-Z]|\d+(?:\.\d+)*)\.)(?=\s|$)")
_HEADING_NUM_SPACE_RE = re.compile(r"^((?:[IVXLC]+|[A-Z]|\d+(?:\.\d+)*)\.)(?=[A-Z])")

# 章节编号本身（I. / A. / 2.1 之类）：标题里要保留成普通文字，不能变成公式占位符
_SECTION_LABEL_RE = re.compile(r"^(?:[IVXLC]+|[A-Z]|\d+(?:\.\d+)*)\.?$")

# caption：Fig. 5.1. / Figure 3: / TABLE I. / 图 2 / 表 3  —— 编号后须有 . : — 之类
# 编号后紧跟数字（如正文 "Figure 5.3 shows ..."）时不算题注
_CAPTION_RE = re.compile(
    r"^(?:fig(?:ure)?|table|图|表)\s*\.?\s*(?:\d+(?:\.\d+)*|[IVXLC]+)\s*"
    r"(?:[.:：—–\-](?!\d)\s*|$)",
    re.IGNORECASE,
)

_ABSTRACT_RE = re.compile(
    r"^(abstract|index\s*terms)\s*[—–\-:：]\s*$|^(abstract|index\s*terms)\s*[—–\-:：]\s*",
    re.IGNORECASE,
)

_REFS_HEAD_RE = re.compile(r"^(?:references?|参考文献)$", re.IGNORECASE)

_FOOTNOTE_RE = re.compile(r"^[*†‡§¶]\s*\S")

_EQ_NUMBER_RE = re.compile(r"\(\s*\d+(?:\.\d+)*\s*\)")
_WORD3_RE = re.compile(r"[A-Za-z]{3,}")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")

# 编号后面跟这些词，说明是被公式/断行切开的正文句子，不是小节标题（如 "0. Since ..."）
_SENT_STARTERS = {
    "since", "if", "then", "thus", "hence", "where", "and", "but", "we", "it",
    "this", "that", "for", "because", "note", "let", "as", "in", "on", "by",
    "when", "so", "therefore", "moreover", "however", "first", "now", "from",
    "conversely", "further", "suppose", "assume", "clearly", "indeed", "similarly",
    "finally", "also", "here", "there", "next", "nevertheless", "consequently",
    "applying", "using", "given", "under", "without", "with", "via", "respectively",
    "whereas", "while", "or",
}

# 期刊页眉（"J Dyn Diff Equat (2008) 20:699–717"）被并进正文时剥掉
_RUNNING_HEAD_RE = re.compile(
    r"^[A-Z][A-Za-z.&'\- ]{2,60}\(\d{4}\)\s*\d+:\d+(?:[–-]\d+)?\s*")

# 字体名里的粗体家族名（Springer 的 "NimbusRomNo9L-Medi" 这类 flags 不带 bit 16）
_BOLD_FONT_RE = re.compile(r"(?i)(bold|medi|demi|heavy|black|semibold)")  # 字体名兜底

# 这些开头的粗体短行是定理/定义/证明标签，不是小节标题
_NOT_HEADING_RE = re.compile(
    r"(?i)^(theorem|lemma|definition|corollary|proposition|remark|proof|"
    r"example|note|acknowledg|appendix|figure|table)\b")

_DEFAULT_BODY_SIZE = 10.0


# --------------------------------------------------------------------------- #
# 基础工具
# --------------------------------------------------------------------------- #


def _is_pua(ch: str) -> bool:
    return _PUA_LO <= ord(ch) <= _PUA_HI


def _decode_pua(text: str) -> str:
    """把 Symbol 字体 PUA 字符近似还原成 ASCII（用于编号识别 / refs 清洗）。"""
    out = []
    for ch in text:
        cp = ord(ch)
        if _PUA_LO <= cp <= _PUA_HI:
            asc = cp - _SYM_OFFSET
            if 32 <= asc <= 126:
                out.append(chr(asc))
            # 其它 PUA（大括号、矩阵定界符等）直接丢弃
        else:
            out.append(ch)
    return "".join(out)


def _strip_pua(text: str) -> str:
    return "".join(ch for ch in text if not _is_pua(ch))


def _norm(text: str) -> str:
    text = text.replace("\u00a0", " ").replace("\u200b", "")
    text = re.sub(r"[ \t\r\n\f\v]+", " ", text)
    return text.strip()


def _ends_sentence(text: str) -> bool:
    # 末尾的 ⟦Mn⟧ 占位符先去掉，句末标点常常跟着公式一起被吞进占位符
    t = re.sub(r"(?:⟦[A-Za-z]+\d+⟧\s*)+$", "", text.rstrip()).rstrip()
    return bool(t) and t[-1] in ".?!。！？"


def _compact(text: str) -> str:
    return re.sub(r"\s+", "", text)


def _is_pure_math_chars(comp: str) -> bool:
    if not comp:
        return False
    for ch in comp:
        if ch in _PURE_MATH or _is_pua(ch):
            continue
        return False
    return True


def _decode_number(text: str) -> str:
    return _decode_pua(text).strip()


def _round_box(box) -> list:
    return [round(float(v), 2) for v in box]


def _union_box(boxes) -> list:
    boxes = [b for b in boxes if b]
    if not boxes:
        return [0.0, 0.0, 0.0, 0.0]
    return [
        round(min(b[0] for b in boxes), 2),
        round(min(b[1] for b in boxes), 2),
        round(max(b[2] for b in boxes), 2),
        round(max(b[3] for b in boxes), 2),
    ]


# --------------------------------------------------------------------------- #
# span 提取
# --------------------------------------------------------------------------- #


class _Span:
    """一个文本 span（PyMuPDF span 的精简副本）。"""

    __slots__ = ("text", "x0", "y0", "x1", "y1", "size", "font", "flags")

    def __init__(self, text, bbox, size, font, flags):
        self.text = text
        self.x0, self.y0, self.x1, self.y1 = (float(v) for v in bbox)
        self.size = float(size)
        self.font = font
        self.flags = int(flags)

    @property
    def xc(self) -> float:
        return (self.x0 + self.x1) / 2.0

    @property
    def yc(self) -> float:
        return (self.y0 + self.y1) / 2.0

    @property
    def bbox(self):
        return (self.x0, self.y0, self.x1, self.y1)

    def clone(self, text, bbox):
        return _Span(text, bbox, self.size, self.font, self.flags)

    def __repr__(self):  # pragma: no cover
        return "_Span(%r, x=%.1f-%.1f y=%.1f-%.1f, sz=%.1f)" % (
            self.text, self.x0, self.x1, self.y0, self.y1, self.size,
        )


def _split_mixed_pua(span: _Span) -> list:
    """把「PUA 公式 + 正文」混在一个 span 里的情况拆开（按字符宽度等比估 bbox）。"""
    text = span.text
    if not PUA_RE.search(text) or not _WORD3_RE.search(text):
        return [span]
    width = span.x1 - span.x0
    n = max(1, len(text))
    step = width / n
    out, buf, buf_pua = [], "", None
    start = 0
    for i, ch in enumerate(text):
        is_pua = _is_pua(ch)
        if buf and is_pua != buf_pua:
            out.append(
                span.clone(buf, (span.x0 + start * step, span.y0, span.x0 + i * step, span.y1))
            )
            buf, start = "", i
        if not buf:
            buf_pua = is_pua
        buf += ch
    if buf:
        out.append(span.clone(buf, (span.x0 + start * step, span.y0, span.x1, span.y1)))
    return out or [span]


def _extract_page_spans(page) -> list:
    spans = []
    for block in page.get_text("dict")["blocks"]:
        if block.get("type", 0) != 0:  # 图片块忽略
            continue
        for line in block.get("lines", []):
            for s in line.get("spans", []):
                text = s.get("text", "")
                if not text.strip():
                    continue
                try:
                    span = _Span(text, s["bbox"], s.get("size", 0), s.get("font", ""), s.get("flags", 0))
                except (KeyError, TypeError):
                    continue
                if span.size < 2.0:  # 噪声
                    continue
                for sub in _split_mixed_pua(span):
                    if sub.text.strip():
                        spans.append(sub)
    return spans


def _body_font_size(pages_spans) -> float:
    counter = collections.Counter()
    for spans in pages_spans:
        for s in spans:
            counter[round(s.size, 1)] += max(1, len(s.text.strip()))
    if not counter:
        return _DEFAULT_BODY_SIZE
    return float(counter.most_common(1)[0][0])


def _filter_spans(spans, page, body_size):
    """过滤页眉页脚、页码、分隔线。"""
    top, bottom = 40.0, 40.0
    height = page.rect.height
    out = []
    for s in spans:
        text = s.text.strip()
        if not text:
            continue
        if _SEPARATOR_RE.match(text):
            continue
        if s.size < body_size - 0.2 and (s.y1 < top or s.y0 > height - bottom):
            continue  # 页眉 / 页脚
        if s.size < body_size - 0.2 and (s.y0 > height - bottom) and re.fullmatch(r"[\dIVXLC\-–— ]+", text):
            continue  # 页码
        out.append(s)
    return out


# --------------------------------------------------------------------------- #
# 视觉行
# --------------------------------------------------------------------------- #


class _Line:
    __slots__ = (
        "spans", "flow", "page", "y0", "y1", "x0", "x1",
        "max_size", "min_size", "bold_ratio", "plain",
    )

    def __init__(self, spans, flow, page_no, body_size):
        spans = sorted(spans, key=lambda s: (round(s.x0, 1), s.y0))
        self.spans = spans
        self.flow = flow
        self.page = page_no
        self.y0 = min(s.y0 for s in spans)
        self.y1 = max(s.y1 for s in spans)
        self.x0 = min(s.x0 for s in spans)
        self.x1 = max(s.x1 for s in spans)
        self.max_size = max(s.size for s in spans)
        self.min_size = min(s.size for s in spans)
        total = sum(len(s.text) for s in spans) or 1
        bold = sum(len(s.text) for s in spans
                   if (s.flags & 16) or _BOLD_FONT_RE.search(s.font or ""))
        self.bold_ratio = bold / total
        self.plain = _plain_join(spans)

    @property
    def yc(self):
        return (self.y0 + self.y1) / 2.0

    def __repr__(self):  # pragma: no cover
        return "_Line(%s p%d y=%.1f %r)" % (self.flow, self.page, self.y0, self.plain[:50])


def _needs_space(prev, text, gap) -> bool:
    if not prev or not text:
        return False
    if prev[-1].isspace() or text[0].isspace():
        return False
    # ⟦Mn⟧ 后面紧跟英文/数字时强制补空格（公式后接正文单词）
    if prev.endswith("⟧") and (text[0].isalnum() or text[0] in "(["):
        return True
    return gap > 0.8


def _plain_join(spans) -> str:
    parts, last_x1 = [], None
    for s in spans:
        text = s.text
        if not text:
            continue
        if parts and last_x1 is not None and _needs_space(parts[-1], text, s.x0 - last_x1):
            parts.append(" ")
        parts.append(text)
        last_x1 = s.x1
    return _norm("".join(parts))


def _cluster_rows(spans, tol=3.0):
    rows, cur, anchor = [], [], None
    for s in sorted(spans, key=lambda x: x.yc):
        if cur and anchor is not None and abs(s.yc - anchor) > tol:
            rows.append(cur)
            cur, anchor = [], None
        if not cur:
            anchor = s.yc
        cur.append(s)
    if cur:
        rows.append(cur)
    return rows


def _crosses_mid(span, mid, margin=5.0) -> bool:
    return span.x0 < mid - margin and span.x1 > mid + margin


def _is_two_column(page, spans, body_size) -> bool:
    mid = page.rect.width / 2.0
    body = [s for s in spans if s.size <= body_size + 0.5]
    if len(body) < 20:
        return False
    left = sum(1 for s in body if s.x1 < mid - 2)
    right = sum(1 for s in body if s.x0 > mid + 2)
    if left < 8 or right < 8:
        return False
    # 只用“短”片段判断跨栏：整宽公式 / 图表里的长 span 不应把双栏页判成单栏
    short = [s for s in body if (s.x1 - s.x0) <= 80.0]
    cross = sum(1 for s in short if s.x0 < mid - 2 and s.x1 > mid + 2)
    if cross > max(3.0, 0.02 * len(body)):
        return False
    return True


def _page_lines(page, spans, body_size, page_no):
    if not spans:
        return []
    mid = page.rect.width / 2.0
    if not _is_two_column(page, spans, body_size):
        return [_Line(row, "S", page_no, body_size) for row in _cluster_rows(spans)]

    # 先按栏归属拆 span，再“每栏各自聚行”：整页一起聚行会被通栏公式 / 图表里
    # 高度差异很大的碎片带到别的行去，导致同一标题的两截落在不同行。
    left_spans, right_spans, wide_spans = [], [], []
    for s in spans:
        if (s.x0 < mid - 10 and s.x1 > mid + 10) or s.size > body_size + 1.5:
            wide_spans.append(s)  # 通栏元素：大标题、通栏公式、通栏图注
        elif s.xc < mid:
            left_spans.append(s)
        else:
            right_spans.append(s)

    left = [_Line(r, "L", page_no, body_size) for r in _cluster_rows(left_spans)]
    right = [_Line(r, "R", page_no, body_size) for r in _cluster_rows(right_spans)]
    wide = [_Line(r, "W", page_no, body_size) for r in _cluster_rows(wide_spans)]
    for seq in (left, right, wide):
        seq.sort(key=lambda ln: ln.y0)

    out = []
    li = ri = 0
    for w in wide:
        # 通栏元素之上的内容：先读完左栏，再读右栏
        while li < len(left) and left[li].y0 < w.y0 - 0.5:
            out.append(left[li])
            li += 1
        while ri < len(right) and right[ri].y0 < w.y0 - 0.5:
            out.append(right[ri])
            ri += 1
        out.append(w)
    out.extend(left[li:])
    out.extend(right[ri:])
    return out


# --------------------------------------------------------------------------- #
# 行内公式 / 文本构建
# --------------------------------------------------------------------------- #


def _is_fragment(span: _Span, body_size: float) -> bool:
    comp = _compact(span.text)
    if not comp or len(comp) > 6:
        return False
    if _WORD3_RE.search(comp):
        return False
    if span.size < body_size - 1.2:  # 上下标
        return True
    if span.flags & 2 and re.search(r"[A-Za-z]", comp):  # 短斜体变量
        return True
    return _is_pure_math_chars(comp)


def _is_math_span(span: _Span, body_size: float) -> bool:
    text = span.text
    if not text.strip():
        return False
    if PUA_RE.search(text):
        return True
    comp = _compact(text)
    if not comp:
        return False
    if _MATH_UNICODE_RE.search(text) and len(comp) <= 6:
        return True
    # 纯数学碎片：必须含真正的数学核心字符（数字/运算符/括号/希腊字母），
    # 单独的逗号、句号之类不能作为 run 起点。
    if (
        len(comp) <= 6
        and _is_pure_math_chars(comp)
        and any((ch in _MATH_CORE or _is_pua(ch)) for ch in comp)
    ):
        return True
    if (
        len(comp) <= 2
        and re.search(r"[A-Za-z]", comp)
        and (span.flags & 2)
        and span.size < body_size + 1.5
    ):
        return True
    if (
        len(comp) <= 4
        and not re.search(r"[A-Za-z]{2,}", comp)
        and any(ch in _MATH_CORE for ch in comp)
    ):
        return True
    return False


def _assign_runs(spans, body_size):
    """给每个 span 分配行内公式 run 号（None 表示普通文字）。"""
    n = len(spans)
    runs = [None] * n
    next_id = 0
    for i in range(n):
        if runs[i] is not None or not _is_math_span(spans[i], body_size):
            continue
        rid = next_id
        next_id += 1
        runs[i] = rid
        last = spans[i]
        j = i + 1
        while j < n:
            nxt = spans[j]
            if nxt.x0 - last.x1 > 1.5:
                break
            if (
                runs[j] is None
                and (
                    _is_math_span(nxt, body_size)
                    or _is_fragment(nxt, body_size)
                    or _is_pure_math_chars(_compact(nxt.text))
                )
            ):
                runs[j] = rid
                last = nxt
                j += 1
            else:
                break
        first = spans[i]
        k = i - 1
        while k >= 0:
            prev = spans[k]
            if runs[k] is not None and runs[k] != rid:
                break
            if first.x0 - prev.x1 > 1.2:
                break
            if _is_fragment(prev, body_size) or (
                _is_math_span(prev, body_size) and runs[k] is None
            ):
                runs[k] = rid
                first = prev
                k -= 1
            else:
                break

    # 相邻两个 run 间距很小（如 "N(t)" 与 "=" 与 "S(t)+I(t)" 被拆成多段）时合并成一个
    # 行内公式，保证 ⟦Mn⟧ 覆盖整个公式、bbox 取并集。
    for i in range(n - 1):
        a, b = runs[i], runs[i + 1]
        if a is not None and b is not None and a != b:
            if spans[i + 1].x0 - spans[i].x1 <= 2.5:
                runs[i + 1] = a
    return runs


def _append_part(parts, last_x1, text, x0):
    """把一段文字/占位符拼进 parts，必要时补空格。返回新的 last_x1。"""
    if parts and last_x1 is not None and _needs_space(parts[-1], text, x0 - last_x1):
        parts.append(" ")
    parts.append(text)


def _build_text(spans, body_size, page_no, state, mode="body"):
    """构建带 ⟦Mn⟧ 占位符的行文字；state 里维护全局 M 计数。

    mode="heading"/"caption" 时不留公式占位符（标题/题注里只保留章节编号之类
    可读文字），避免渲染端出现无法替换的 ⟦Mn⟧。
    """
    runs = _assign_runs(spans, body_size)
    parts, eqs = [], {}
    last_x1 = None
    i, n = 0, len(spans)
    while i < n:
        rid = runs[i]
        if rid is not None:
            group = [spans[i]]
            j = i + 1
            while j < n and runs[j] == rid:
                group.append(spans[j])
                j += 1
            if mode in ("heading", "caption"):
                raw = "".join(s.text for s in group)
                decoded = _norm(_decode_pua(raw))
                # 章节编号（A. / I. / 2.1）保留为普通文字，其余数学片段丢弃
                if decoded and _SECTION_LABEL_RE.match(decoded) and not PUA_RE.search(raw):
                    _append_part(parts, last_x1, decoded, group[0].x0)
                    last_x1 = max(s.x1 for s in group)
                i = j
                continue
            if mode == "table":
                # 表格里的 PUA 是字体符号（r / K 之类），解码成普通字母即可
                raw = "".join(s.text for s in group)
                decoded = _norm(_decode_pua(raw))
                if decoded:
                    _append_part(parts, last_x1, decoded, group[0].x0)
                    last_x1 = max(s.x1 for s in group)
                i = j
                continue
            if group[0].text[:1].isspace():
                if parts and not parts[-1].endswith(" "):
                    parts.append(" ")
            state["m"] += 1
            key = "M%d" % state["m"]
            # 渲染端约定：display=False 的行内公式不截图，直接输出原文；
            # display=True 的独立公式仍用 bbox 截图，不需要 text。
            decoded = _norm(_decode_pua("".join(s.text for s in group)))
            eqs[key] = {
                "page": page_no,
                "bbox": _union_box([s.bbox for s in group]),
                "display": False,
                "text": decoded,
            }
            token = "⟦%s⟧" % key
            if parts and last_x1 is not None and _needs_space(parts[-1], token, group[0].x0 - last_x1):
                parts.append(" ")
            parts.append(token)
            last_x1 = max(s.x1 for s in group)
            i = j
        else:
            s = spans[i]
            text = s.text
            if parts and last_x1 is not None and _needs_space(parts[-1], text, s.x0 - last_x1):
                parts.append(" ")
            parts.append(text)
            last_x1 = s.x1
            i += 1
    text = _strip_pua(_norm("".join(parts)))
    return text, eqs


def _line_text(line, body_size, state, mode="body"):
    return _build_text(line.spans, body_size, line.page, state, mode=mode)


# --------------------------------------------------------------------------- #
# 行分类
# --------------------------------------------------------------------------- #


def _is_caption_line(line) -> bool:
    return bool(_CAPTION_RE.match(line.plain))


def _is_allcaps_heading(text: str) -> bool:
    letters = [c for c in text if c.isalpha()]
    if len(letters) < 3:
        return False
    if not all(c.isupper() for c in letters):
        return False
    if len(text) > 90:
        return False
    return bool(re.search(r"[A-Z]{3,}", text))


def _heading_candidate(line, body_size) -> bool:
    text = line.plain
    if not text:
        return False
    if line.max_size > body_size + 1.5:  # 字号明显偏大（论文标题）
        return True
    # 公式行（没有正常英文单词）不能当标题，避免整行 ⟦M⟧ 变成 heading
    decoded = _decode_pua(text)
    if not _WORD3_RE.search(decoded) and not _CJK_RE.search(decoded):
        return False
    m = _HEADING_NUM_RE.match(text)
    if m and m.end() < len(text):
        rest = text[m.end():].lstrip()
        first = rest.split()[0].lower().strip(".,:;") if rest.split() else ""
        if (rest and (rest[0].isupper() or rest[0].isdigit() or _CJK_RE.match(rest[0]))
                and first not in _SENT_STARTERS and len(rest) <= 90):
            return True
    if line.bold_ratio >= 0.6 and len(text) <= 80 and not _NOT_HEADING_RE.match(text):
        # 与正文同字号的粗体短行（Springer 的小节标题），排除句尾标点的句子
        if re.match(r"^(?:[IVXLC]+|[A-Z]|\d+(?:\.\d+)+)\.\s+\S", text):
            return True
        if (not re.search(r"[.,;:?!)'\"”’\]]$", text)
                and not re.search(r"[a-z]{3,},", text)):
            return True
    if _is_allcaps_heading(text):
        return True
    return False


def _heading_level(text: str, line, body_size, prev_heading: str = "") -> int:
    m = re.match(r"^([IVXLC]+)\.(?=\s|$)", text)
    if m:
        letters = m.group(1)
        if len(letters) > 1:
            return 1
        # 单字母有歧义：I./V./X./C. 既可能是罗马数字（I. INTRODUCTION），
        # 也可能是字母小节（A./B./C.）。用上一个小节标题的形态消歧：
        # 上一节是 A./B./D. 这类字母小节 → 当前单字母也按字母小节处理。
        prev = prev_heading or ""
        if re.match(r"^[A-Z]\.(?=\s|$)", prev) and not re.match(
            r"^[IVXLC]+\.(?=\s|$)", prev
        ):
            return 2
        return 1
    m = re.match(r"^([A-Z])\.(?=\s|$)", text)
    if m:
        return 2
    m = re.match(r"^\d+\.\d+\.?(?=\s|$)", text)
    if m:
        return 2
    m = re.match(r"^\d+\.(?=\s|$)", text)
    if m:
        return 3  # 形如 "1. Modified population self-limitation:" 的段内小标题
    return 1  # 全大写 / 字号标题


def _is_equation_text(text: str) -> bool:
    text = text.strip()
    if not text:
        return False
    decoded = _decode_pua(text)
    comp = _compact(decoded)
    if not comp:
        # 解码后什么都不剩（花括号/分段符这类 Symbol 字形）但含 PUA → 仍是公式行
        return bool(PUA_RE.search(text))
    # 词要按"带空格"的原文数：公式去空格后 "t nT" 会拼成假单词 "tnT"
    words3 = _WORD3_RE.findall(decoded)
    if len(words3) >= 2:
        return False
    math = 0
    core = False
    for c in comp:
        if c in MATH_CHARS or _MATH_UNICODE_RE.match(c):
            math += 1
            if c in _MATH_CORE:
                core = True
    ratio = math / float(len(comp))
    if ratio >= 0.3:
        return True
    # 整行没有任何英文单词、但含数字/运算符/括号/希腊字母 → 公式行
    # （不少论文把整组公式排成 8.5pt 左右的小字号，不能只看字号）
    if not words3 and core:
        return True
    return False


def _classify_line(line, body_size) -> str:
    text = line.plain
    if not text:
        return "empty"
    if _is_caption_line(line):
        return "caption"
    if _heading_candidate(line, body_size):
        return "heading"
    # 明显小于正文、且含正常英文单词的表格行 / 脚注 / 小字说明：一律当正文，
    # 避免表格单元被当成独立公式；纯符号小字（上下标续行）留给 add_line 处理。
    if line.max_size < body_size - 1.2:
        if _WORD3_RE.search(_decode_pua(text)):
            return "para"
        # 小字号纯符号行（8.5pt 的整组公式、分数、上下标）→ 公式
        return "equation"
    if _is_equation_text(text):
        return "equation"
    return "para"


def _line_has_number(line) -> bool:
    for s in line.spans:
        if re.fullmatch(r"\(\s*\d+(?:\.\d+)*\s*\)", _decode_number(s.text)):
            return True
    return False


def _extract_number(spans):
    """从公式带的 span 中剥离右侧编号，返回 (number, 需排除的 span id 集合)。"""
    if not spans:
        return "", set()
    right_edge = max(s.x1 for s in spans)
    cands = []
    for s in spans:
        dec = _decode_number(s.text)
        # 编号一定贴在公式带最右侧；(0) 这类函数取值（如 I(0)）不能当编号
        if (
            re.fullmatch(r"\(\s*\d+(?:\.\d+)*\s*\)", dec)
            and s.x1 > right_edge - 30
        ):
            cands.append((s, re.sub(r"\s+", "", dec)))
    if cands:
        s, num = max(cands, key=lambda t: t[0].x1)
        return num, {id(s)}
    # 退路：把最右侧若干 span 拼起来再匹配
    tail = sorted([s for s in spans if s.x0 > right_edge - 70], key=lambda s: s.x0)
    dec = _decode_pua("".join(s.text for s in tail))
    m = re.search(r"\(\s*\d+(?:\.\d+)*\s*\)\s*$", dec)
    if m:
        return re.sub(r"\s+", "", m.group(0)), set()
    return "", set()


# --------------------------------------------------------------------------- #
# 组装 block
# --------------------------------------------------------------------------- #


def _join_texts(prev: str, nxt: str) -> str:
    prev = prev.rstrip()
    nxt = nxt.lstrip()
    if not prev:
        return nxt
    if not nxt:
        return prev
    if prev.endswith("-"):
        return prev + nxt  # 连字符断行：保留连字符、不加空格
    return prev + " " + nxt


def _abstract_label(text: str) -> str:
    low = text.lower()
    return "Index Terms" if "index" in low else "Abstract"


class _Builder:
    def __init__(self, body_size: float):
        self.body_size = body_size
        self.blocks = []
        self.cur = None
        self.state = {"m": 0, "eq": 0}
        self.refs = False
        self.refs_block = None
        self.meta_block = None
        self.seen_body = False
        self.front_cut = {}  # page -> y 阈值（首页页眉信息区）
        self.table = None  # 表格区域 {"page":int,"flow":str}
        self.last_heading_text = ""  # 上一个小节标题（用于单字母罗马/字母消歧）

    # -- 基础 -------------------------------------------------------------- #
    def flush(self):
        cur = self.cur
        if cur is None:
            return None
        self.cur = None
        block = {
            "kind": cur["kind"],
            "level": cur["level"],
            "page": cur["page"],
            "text": _norm(cur["text"]),
            "eqs": cur["eqs"],
            "number": cur["number"],
        }
        self.blocks.append(block)
        return block

    def _mergeable(self, cur, line, ignore_size=False) -> bool:
        if cur["page"] != line.page or cur["flow"] != line.flow:
            return False
        if not ignore_size and abs(cur["last"].max_size - line.max_size) > 1.0:
            return False  # 字号明显不同不并段（表格行/脚注/图注混排）
        prev = cur["last"]
        pitch = line.y0 - prev.y0
        if pitch <= 0:
            return False
        line_h = max(prev.max_size, line.max_size) * 1.2
        if pitch >= 1.6 * line_h:
            return False
        if _ends_sentence(cur["text"]) or _ends_sentence(_decode_pua(prev.plain)):
            return False
        return True

    def _add_text(self, kind, line, text, eqs, level=0):
        text = _norm(text)
        if not text:
            return
        cur = self.cur
        same = cur is not None and cur["kind"] == kind
        merge_ok = False
        if same:
            if kind != "heading":
                merge_ok = self._mergeable(cur, line)
            else:
                # 折行标题的两种形态：
                # 1) 论文大标题：两行字号都明显大于正文；
                # 2) 小节标题折行：第二行是小字号全大写/粗体（小型大写字母排版），
                #    或上一行以连字符结尾。
                # 其他情况（如 "C. 小节标题" 紧跟 "1. 段内小标题"）不能合并。
                big = self.body_size + 1.5
                title_wrap = line.max_size > big and cur["last"].max_size > big
                small_caps = (
                    line.max_size < self.body_size - 0.4
                    and line.bold_ratio >= 0.5
                    and cur["last"].bold_ratio >= 0.4
                )
                hyphen_wrap = cur["text"].rstrip().endswith("-")
                # 3) 折行处正好是虚词（of/and/the/...），下一行仍是粗体标题续行
                prev_text = cur["text"].rstrip()
                word_wrap = bool(
                    re.search(
                        r"\b(?:of|and|the|for|in|on|with|by|to|between|under|from|via|using)$",
                        prev_text,
                        re.IGNORECASE,
                    )
                ) and line.bold_ratio >= 0.5
                if title_wrap or small_caps or hyphen_wrap or word_wrap:
                    merge_ok = self._mergeable(cur, line, ignore_size=True)
        if merge_ok:
            cur["text"] = _join_texts(cur["text"], text)
            cur["eqs"].update(eqs)
            cur["last"] = line
            return
        self.flush()
        self.cur = {
            "kind": kind,
            "level": int(level),
            "page": line.page,
            "flow": line.flow,
            "text": text,
            "eqs": dict(eqs),
            "number": "",
            "last": line,
        }
        if kind == "heading":
            self.last_heading_text = text

    # -- refs -------------------------------------------------------------- #
    def _refs_text(self, line) -> str:
        return _norm(_decode_pua(line.plain))

    def _add_ref_line(self, line):
        text = self._refs_text(line)
        if not text:
            return
        block = self.refs_block
        if block is None:
            return
        # 参考文献整段保留为 1 个 refs 块：条目各占一行，折行拼回上一行
        if re.match(r"^(?:\[\d+\]|\d+[.)]\s)", text):
            block["text"] = block["text"] + "\n" + text
        elif block["text"].endswith("\n"):
            block["text"] = block["text"] + text
        else:
            block["text"] = block["text"] + " " + text

    # -- meta -------------------------------------------------------------- #
    def _add_meta(self, line):
        self.flush()
        if self.meta_block is None:
            self.meta_block = {
                "kind": "meta",
                "level": 0,
                "page": line.page,
                "text": "",
                "eqs": {},
                "number": "",
            }
            self.blocks.append(self.meta_block)

    # -- equation ---------------------------------------------------------- #
    def _can_extend_band(self, line) -> bool:
        cur = self.cur
        if cur is None or cur["kind"] != "equation":
            return False
        if cur["page"] != line.page or cur["flow"] != line.flow:
            return False
        if cur.get("number_seen") and _line_has_number(line):
            return False
        # 一组排版的公式常常由多行 + 上下标小字组成，行距比正文更松一点
        return (line.y0 - cur["y1"]) < self.body_size * 1.5

    def _add_equation_line(self, line):
        if self._can_extend_band(line):
            cur = self.cur
            cur["lines"].append(line)
            cur["y1"] = max(cur["y1"], line.y1)
            cur["last"] = line
            if _line_has_number(line):
                cur["number_seen"] = True
            return
        self._finish_equation()
        self.flush()
        self.cur = {
            "kind": "equation",
            "level": 0,
            "page": line.page,
            "flow": line.flow,
            "text": "",
            "eqs": {},
            "number": "",
            "last": line,
            "lines": [line],
            "y1": line.y1,
            "number_seen": _line_has_number(line),
            "para": None,
        }
        if self.blocks and self.blocks[-1]["kind"] in ("para", "caption"):
            self.cur["para"] = self.blocks[-1]

    def _finish_equation(self):
        cur = self.cur
        if cur is None or cur["kind"] != "equation":
            return
        self.cur = None
        spans = [s for line in cur["lines"] for s in line.spans]
        number, excluded = _extract_number(spans)
        box_spans = [s for s in spans if id(s) not in excluded] or spans
        bbox = _union_box([s.bbox for s in box_spans])
        self.state["eq"] += 1
        key = "EQ%d" % self.state["eq"]
        loc = {"page": cur["page"], "bbox": bbox, "display": True}
        para = cur.get("para")
        # 题注不是段落：标题/题注里不允许出现 ⟦EQn⟧，公式块单独存在，
        # 若整篇没有任何正文引用它，_postprocess 会把它当作碎片丢弃。
        if para is not None and para["kind"] == "para":
            para["text"] = _norm(para["text"] + " ⟦%s⟧" % key)
            para["eqs"][key] = loc
        self.blocks.append(
            {
                "kind": "equation",
                "level": 0,
                "page": cur["page"],
                "text": "",
                "eqs": {key: loc},
                "number": number,
            }
        )

    # -- 入口 -------------------------------------------------------------- #
    def _is_meta_line(self, line) -> bool:
        text = _decode_pua(line.plain)
        if _FOOTNOTE_RE.match(text) and line.max_size < self.body_size - 0.3:
            return True
        cut = self.front_cut.get(line.page)
        if (
            not self.seen_body
            or (cut is not None and line.y0 < cut)
        ) and line.max_size < self.body_size - 0.8:
            return True
        return False

    def add_line(self, line):
        plain = line.plain
        if not plain:
            return

        if self.cur is not None and self.cur["kind"] == "equation":
            # 公式带里常夹着纯符号行（花括号、下标），不能因为 _is_equation_text
            # 判定失败就把一整组公式劈成两块
            symbol_only = not _WORD3_RE.search(_decode_pua(plain))
            if (_is_equation_text(plain) or symbol_only) and self._can_extend_band(line):
                self._add_equation_line(line)
                return
            self._finish_equation()

        if self.refs:
            self._add_ref_line(line)
            return

        # 表格区域（TABLE 题注之后的小字号行）：整段当正文，不切成公式带
        if self.table is not None:
            if (
                self.table["page"] != line.page
                or self.table["flow"] != line.flow
                or _heading_candidate(line, self.body_size)
                or _is_caption_line(line)
            ):
                self.table = None
            else:
                text, eqs = _line_text(line, self.body_size, self.state, mode="table")
                text = _norm(text)
                if not text:
                    return
                # 整张表合成 1 个 para：逐行拆开会产生大量碎段
                tbl = self.table.get("block")
                if tbl is None:
                    self.flush()
                    tbl = {
                        "kind": "para",
                        "level": 0,
                        "page": line.page,
                        "text": text,
                        "eqs": dict(eqs),
                        "number": "",
                    }
                    self.blocks.append(tbl)
                    self.table["block"] = tbl
                else:
                    tbl["text"] = _norm(tbl["text"] + " " + text)
                    tbl["eqs"].update(eqs)
                return

        if _REFS_HEAD_RE.match(_norm(_decode_pua(plain))):
            self.flush()
            self._finish_equation()
            block = {
                "kind": "refs",
                "level": 0,
                "page": line.page,
                "text": "REFERENCES",
                "eqs": {},
                "number": "",
            }
            self.blocks.append(block)
            self.refs_block = block
            self.refs = True
            return

        marker = _ABSTRACT_RE.match(plain)
        if marker:
            self.flush()
            self.seen_body = True
            text, eqs = _line_text(line, self.body_size, self.state)
            m = _ABSTRACT_RE.match(text)
            rest = text[m.end():].strip() if m else text
            label = _abstract_label(m.group(0) if m else plain)
            self.blocks.append(
                {"kind": "heading", "level": 1, "page": line.page, "text": label, "eqs": {}, "number": ""}
            )
            if rest:
                self._add_text("para", line, rest, eqs, level=0)
            return

        if self._is_meta_line(line):
            self._add_meta(line)
            return

        # 纯符号的小字号残行（行内公式的下标/上标被排版甩到下一行）：
        # 并回当前段落对应的 ⟦Mn⟧ 之后，不要独立成段或独立公式。
        if line.max_size < self.body_size - 2.6 and not _WORD3_RE.search(_decode_pua(plain)):
            target = self.cur
            if target is None or target["kind"] not in ("para", "caption"):
                target = None
                for prev_block in reversed(self.blocks):
                    if prev_block["page"] != line.page:
                        break
                    if prev_block["kind"] in ("para", "caption"):
                        target = prev_block
                        break
            if target is None:
                return
            mode = "caption" if target["kind"] == "caption" else "body"
            text, eqs = _line_text(line, self.body_size, self.state, mode=mode)
            if not text:
                return
            target["text"] = _norm(target["text"] + text)
            target["eqs"].update(eqs)
            return

        kind = _classify_line(line, self.body_size)
        if kind == "empty":
            return
        if kind == "equation":
            self._add_equation_line(line)
            return

        if kind == "heading":
            text, eqs = _line_text(line, self.body_size, self.state, mode="heading")
            if not text:
                return
            level = _heading_level(plain, line, self.body_size, self.last_heading_text)
            self._add_text("heading", line, text, eqs, level=level)
            return
        if kind == "caption":
            text, eqs = _line_text(line, self.body_size, self.state, mode="caption")
            if not text:
                return
            self._add_text("caption", line, text, eqs)
            if re.match(r"^(?:table|表)\b", plain, re.IGNORECASE):
                self.table = {"page": line.page, "flow": line.flow}
            return

        text, eqs = _line_text(line, self.body_size, self.state)
        self._add_text(kind, line, text, eqs, level=0)
        if line.max_size >= self.body_size - 0.8:
            self.seen_body = True

    # -- 页/文档结束 -------------------------------------------------------- #
    def end_page(self, page_no):
        self._finish_equation()
        self.flush()
        self.table = None

    def finish(self):
        self._finish_equation()
        self.flush()

    def note_front_cut(self, page_no, cut_y):
        if cut_y is not None:
            self.front_cut[page_no] = cut_y


# --------------------------------------------------------------------------- #
# 首页页眉信息区（标题/作者/单位）的结束位置
# --------------------------------------------------------------------------- #


def _front_cut_y(lines, body_size):
    """首页中第一个正常字号正文行的 y（用于判定作者/单位等 meta 行）。"""
    for line in lines:
        if line.flow == "W":
            continue
        if line.max_size >= body_size - 0.8 and line.y0 > 0:
            return line.y0
    return None


# --------------------------------------------------------------------------- #
# 公共入口
# --------------------------------------------------------------------------- #


def build_blocks(pdf_path: str) -> list:
    """解析 PDF，返回按阅读顺序排列的 block 列表（见模块 docstring 的契约）。"""
    doc = fitz.open(pdf_path)
    try:
        pages_spans = [_extract_page_spans(page) for page in doc]
        body_size = _body_font_size(pages_spans)
        builder = _Builder(body_size)
        for pno, page in enumerate(doc):
            spans = _filter_spans(pages_spans[pno], page, body_size)
            lines = _page_lines(page, spans, body_size, pno)
            if pno == 0:
                builder.note_front_cut(pno, _front_cut_y(lines, body_size))
            for line in lines:
                builder.add_line(line)
            builder.end_page(pno)
        builder.finish()
        return _postprocess(builder.blocks)
    finally:
        doc.close()


_PLACEHOLDER_RE = re.compile(r"⟦([A-Za-z]+\d+)⟧")
# PDF 里 x01/x02/x03 之类的控制字符（字体符号残留）会干扰模型复现占位符，直接清掉
_CTRL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")

# 页眉页脚 / 首页作者单位信息：跨页重复出现、或明显是出版信息的行
_FURNITURE_HINT_RE = re.compile(
    r"@|Department|University|Republic of China|e-?mail|Canada|Institute|College|"
    r"Academy|Mathematics Subject|Springer|DOI|Received|Published online",
    re.I,
)


def _norm_key(text: str) -> str:
    return re.sub(r"\d+", "#", re.sub(r"\s+", " ", text or "")).strip().lower()


def _drop_front_matter(blocks: list) -> list:
    """首页 Abstract 之前是标题/作者/单位/版权信息，不是正文。"""
    keep_words = re.compile(r"^(abstract|keywords|index terms|key words)\b", re.I)
    out = []
    for b in blocks:
        text = (b.get("text") or "").strip()
        if b.get("page") == 0 and b.get("kind") in ("para", "heading"):
            if not keep_words.match(text) and (
                    _FURNITURE_HINT_RE.search(text)
                    or re.fullmatch(r"[A-Za-z]|\d{1,4}", text)):
                continue  # 作者单位 / 页码 / 单字母标记
            if (b.get("kind") == "heading" and not re.search(r"[\u4e00-\u9fff]", text)
                    and not re.search(r"\d", text)
                    and 0 < len(re.findall(r"[A-Za-z]{2,}", text)) <= 8):
                continue  # 首页纯英文人名行（作者列表）
        out.append(b)
    return out


def _drop_furniture(blocks: list) -> list:
    """跨页重复出现的短行（期刊名+页码的页眉、页脚）直接删掉。"""
    pages = {}
    for b in blocks:
        key = _norm_key(b.get("text"))
        if key:
            pages.setdefault(key, set()).add(b.get("page"))
    drop = {k for k, p in pages.items() if len(p) >= 3 and len(k) < 90}
    return [b for b in blocks if _norm_key(b.get("text")) not in drop]


def _postprocess(blocks: list) -> list:
    """收尾清理：

    1. 删掉没有任何正文引用它的 equation 块（通常是表格/页边的小符号碎片被误判）；
    2. 把 EQ 占位符重新编号成连续的 EQ1..EQn（删块后不留空号）。
    """
    for b in blocks:
        if b.get("text"):
            b["text"] = _CTRL_RE.sub("", b["text"])
        if b.get("kind") != "refs" and b.get("text"):
            stripped = _RUNNING_HEAD_RE.sub("", b["text"], count=1)
            if stripped != b["text"] and stripped.strip():
                b["text"] = stripped
    blocks = _drop_front_matter(blocks)
    blocks = _drop_furniture(blocks)
    referenced = set()
    for b in blocks:
        referenced.update(_PLACEHOLDER_RE.findall(b["text"]))

    kept = []
    for b in blocks:
        if b["kind"] == "equation" and not (set(b["eqs"]) & referenced):
            continue
        kept.append(b)

    eq_map = {}
    for b in kept:
        for key in b["eqs"]:
            if key.startswith("EQ") and key not in eq_map:
                eq_map[key] = "EQ%d" % (len(eq_map) + 1)
    if eq_map:
        for b in kept:
            b["text"] = _PLACEHOLDER_RE.sub(
                lambda m: "⟦%s⟧" % eq_map.get(m.group(1), m.group(1)), b["text"]
            )
            b["eqs"] = {eq_map.get(k, k): v for k, v in b["eqs"].items()}
    return kept
