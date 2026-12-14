# -*- coding: utf-8 -*-
"""对照 Markdown 质量指标与新旧产物对比（纯本地，不调 API）。

本模块面向 "原文/译文对照 Markdown"（形如）::

    **原文**：
    <英文原文>

    **译文**：
    <中文译文>

    ![公式](formulas/formula_001.png)

    **原文**：
    ...

对外接口：
    metrics(md_text) -> dict            # 量化指标
    compare(before_md, after_md) -> str # markdown 对比表格

同时导出若干小工具（parse_pairs / is_fragment_line / mid_sentence_ratio 等），
供 accept.py 在 "块" 级别复用同一套判定标准。

指标口径（都写在 metrics() 的 docstring 里）：
  * fragment_lines：**原文块内**的"版式碎片行"，定义见 FRAGMENT 说明。
  * refs_translated：REFERENCES 之后参考条目行里出现中文的比例（条目级）。
  * mid_sentence_pairs：原文结尾不是句末标点的对数。

命令行自测：
    py evaly.py <md>                 # 打印单个文件的指标 JSON
    py eval.py before.md after.md    # 打印新旧对比表格
"""

import json
import re
import sys

# ---------------------------------------------------------------------------
# 基础正则
# ---------------------------------------------------------------------------

# 中文（含扩展 A / 兼容区）
CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")

# 真正的英文单词：连续 >=2 个拉丁字母。碎片行判定用它来排除正常英文行。
_LATIN_WORD_RE = re.compile(r"[A-Za-z]{2,}")

# markdown 图片：![alt](path)
IMAGE_RE = re.compile(r"!\[[^\]]*\]\([^)]*\)")

# 独占一行的图片（用于从块文本里剔除，避免干扰句末/REFERENCE 判定）
IMAGE_LINE_RE = re.compile(r"^\s*!\[[^\]]*\]\([^)]*\)\s*$")

# 对照块标记：**原文**： / **译文**： （兼容半角冒号）
_ORIG_MARK_RE = re.compile(r"(?m)^\s*\*\*原文\*\*\s*[：:]\s*$")
_TRANS_MARK_RE = re.compile(r"(?m)^\s*\*\*译文\*\*\s*[：:]\s*$")

# 参考文献条目：[1] ... / [23] ...
_REF_ENTRY_RE = re.compile(r"(?m)^\s*\[\d+\]")

# 句末标点（"原文块结尾是否为完整句" 的判定集合）
_SENTENCE_END = ".?!。：；;:"

# 块尾的"公式尾巴"：display 公式占位符 ⟦EQn⟧ / 内联占位符 ⟦Mn⟧、
# markdown 公式图 ![](formulas/EQ1.png)、公式编号 (3)。这些是句子的一部分，
# 不应把 "……is given by ⟦EQ1⟧" / "……![公式](x.png) (3)" 误判成半句话。
_TRAILING_FORMULA_RE = re.compile(
    r"(?:!\[[^\]]*\]\([^)]*\)|⟦[^⟧\n]*⟧|\(\s*\d+[a-zA-Z]?\s*\))\s*$")

# 版式碎片行（说明）：
#   1) 不含中文；
#   2) 不舍长度 >=2 的连续拉丁字母（即没有 "真正的单词"）；
#     -> 纯符号 `( )`、`____________`、纯数字 `1`、`1 ( )`、
#        被逐字符切开/乱序的 `I t`、`S t`、`(`、`)` 都算碎片；
#     -> 正常英文行、邮箱、URL、`[1] V. Stern...` 都不算。
# 注意：指标只统计 **原文块内** 的碎片行（碎片是 PDF 抽取阶段的产物，
#       译文里出现同类行往往是公式残留，另由 fragment_lines_all 给出全量参考）。
_NO_LATIN_WORD_FRAGMENT = True


def is_fragment_line(line: str) -> bool:
    """判断一行是否为版式碎片行（纯符号/纯数字/被切碎的字母残片）。"""
    s = line.strip()
    if not s:
        return False
    if CJK_RE.search(s):
        return False
    if _LATIN_WORD_RE.search(s):
        return False
    return True


def _strip_trailing_formula(text: str) -> str:
    """剥掉文本末尾的公式构造（图片/占位符/公式编号），反复剥到稳定。"""
    prev = None
    current = text
    while prev != current:
        prev = current
        current = _TRAILING_FORMULA_RE.sub("", current.rstrip()).rstrip()
    return current


def is_mid_sentence(text: str) -> bool:
    """原文/段落末尾不是句末标点 -> 视为 "半句话"。

    忽略末尾的空行、独占一行的图片和公式尾巴（占位符 ⟦EQ1⟧ / 公式图 / 编号 (3)）：
    公式是句子的一部分，块以公式结尾（"……is given by ⟦EQ1⟧"）视为句子完整；
    纯公式块（剥完为空）也不算半句话。
    """
    lines = [ln for ln in text.split("\n") if ln.strip()]
    while lines and IMAGE_LINE_RE.match(lines[-1]):
        lines.pop()
    if not lines:
        return False
    last = lines[-1].strip()
    stripped = _strip_trailing_formula(last)
    if not stripped or stripped != last:   # 以公式结尾（占位符/公式图/公式编号）
        return False
    return stripped[-1] not in _SENTENCE_END


def mid_sentence_ratio(texts) -> float:
    """对一批 "段落文本" 计算半句比例（0~1）。供 accept.py 按块复用。"""
    texts = [t for t in texts if t and str(t).strip()]
    if not texts:
        return 0.0
    return sum(1 for t in texts if is_mid_sentence(str(t))) / len(texts)


# ---------------------------------------------------------------------------
# 解析
# ---------------------------------------------------------------------------

def parse_pairs(md_text: str):
    """把对照 Markdown 解析成 [(原文, 译文), ...]。

    以 `**原文**：` 行切分；译文块从 `**译文**：` 行到下一个 `**原文**：` 前。
    兼容 `**原文**：` 后有内容 / 中间夹图片 / 末尾无换行等情况。
    """
    pairs = []
    marks = list(_ORIG_MARK_RE.finditer(md_text))
    for i, m in enumerate(marks):
        seg_end = marks[i + 1].start() if i + 1 < len(marks) else len(md_text)
        seg = md_text[m.end():seg_end]
        tm = _TRANS_MARK_RE.search(seg)
        if not tm:
            continue
        original = seg[:tm.start()].strip()
        translated = seg[tm.end():].strip()
        # 译文只到下一个结构标题/对照标记为止（否则会把 ## 摘要 / ### 作者 吞进译文）
        cut = re.search(r"(?m)^\s*(#{1,6}\s|\*\*原文\*\*|\*\*译文\*\*)", translated)
        if cut:
            translated = translated[:cut.start()].strip()
        pairs.append((original, translated))
    return pairs


def _strip_trailing_images(text: str) -> str:
    lines = text.split("\n")
    while lines and (not lines[-1].strip() or IMAGE_LINE_RE.match(lines[-1])):
        lines.pop()
    return "\n".join(lines).strip()


def _refs_region(md_text: str):
    """返回 REFERENCES 之后的文本（找不到则返回 None）。"""
    m = re.search(r"(?m)^\s*REFERENCES\s*$", md_text)
    if not m:
        m = re.search(r"REFERENCES", md_text)
    if not m:
        return None
    return md_text[m.end():]


# ---------------------------------------------------------------------------
# 指标
# ---------------------------------------------------------------------------

def metrics(md_text: str) -> dict:
    """计算对照 Markdown 的质量指标。

    返回 dict，键的含义：
      pairs                  原文/译文对数
      heading_lines          `^#{1,6} ` 行数
      fragment_lines         原文块内的版式碎片行数（纯符号/纯数字/如 `I t` 的残片，
                             判定见 is_fragment_line：无中文且无 >=2 连写拉丁字母）
      fragment_lines_all     全文（原文+译文）的碎片行数，仅作参考
      mid_sentence_pairs     原文块结尾不是 . ? ! 。 ： ； ; : 的对数
      mid_sentence_ratio     mid_sentence_pairs / pairs（0~1）
      images                 `![...](...)` 图片数量
      table_lines            `^|` 表格行数
      placeholders_left      残留的 `⟦` 占位符数量（新管线应为 0）
      refs_translated        REFERENCES 之后 "参考条目行（`[n] ...`）" 中出现中文的比例
                             （条目级，0~1；旧产物参考文献被整段翻译 -> 约 0.5）
      refs_cjk_char_ratio    REFERENCES 之后中文汉字 / 非空白字符（字符级，0~1）
      refs_present           是否找到 REFERENCES
      no_cjk_pairs           译文不含任何中文的对数
      identical_pairs        原文与译文完全相同的对数
      chars / lines          全文规模
    """
    pairs = parse_pairs(md_text)
    n_pairs = len(pairs)

    fragment_lines = 0
    fragment_lines_all = 0
    no_cjk_pairs = 0
    identical_pairs = 0
    mid = 0

    for original, translated in pairs:
        fragment_lines += sum(1 for ln in original.split("\n") if is_fragment_line(ln))
        for ln in original.split("\n") + translated.split("\n"):
            if is_fragment_line(ln):
                fragment_lines_all += 1
        if not CJK_RE.search(translated):
            no_cjk_pairs += 1
        if original.strip() == translated.strip():
            identical_pairs += 1
        if is_mid_sentence(original):
            mid += 1

    # 译文块里可能夹着独占一行的公式图，它们不属于 "原文块"，但会出现在
    # 解析后的译文文本中；fragment_lines_all 保留全量口径便于对比。
    refs = _refs_region(md_text)
    refs_present = refs is not None
    refs_translated = 0.0
    refs_cjk_char_ratio = 0.0
    if refs is not None:
        entries = [ln for ln in refs.split("\n") if _REF_ENTRY_RE.match(ln)]
        if entries:
            refs_translated = sum(1 for ln in entries if CJK_RE.search(ln)) / len(entries)
        else:
            body = [ln.strip() for ln in refs.split("\n")
                    if ln.strip() and not _ORIG_MARK_RE.match(ln) and not _TRANS_MARK_RE.match(ln)]
            body = [ln for ln in body if not IMAGE_LINE_RE.match(ln)]
            if body:
                refs_translated = sum(1 for ln in body if CJK_RE.search(ln)) / len(body)
        compact = re.sub(r"\s", "", refs)
        if compact:
            refs_cjk_char_ratio = len(CJK_RE.findall(refs)) / len(compact)

    result = {
        "pairs": n_pairs,
        "heading_lines": len(re.findall(r"(?m)^#{1,6} ", md_text)),
        "fragment_lines": fragment_lines,
        "fragment_lines_all": fragment_lines_all,
        "mid_sentence_pairs": mid,
        "mid_sentence_ratio": round(mid / n_pairs, 4) if n_pairs else 0.0,
        "images": len(IMAGE_RE.findall(md_text)),
        "table_lines": len(re.findall(r"(?m)^\|", md_text)),
        "placeholders_left": md_text.count("⟦"),
        "refs_translated": round(refs_translated, 4),
        "refs_cjk_char_ratio": round(refs_cjk_char_ratio, 4),
        "refs_present": refs_present,
        "no_cjk_pairs": no_cjk_pairs,
        "identical_pairs": identical_pairs,
        "chars": len(md_text),
        "lines": md_text.count("\n") + 1,
    }
    return result


# ---------------------------------------------------------------------------
# 新旧对比
# ---------------------------------------------------------------------------

# (key, 显示名, 是否百分比展示)
_COMPARE_ROWS = [
    ("pairs", "原文/译文对", False),
    ("heading_lines", "标题行", False),
    ("fragment_lines", "碎片行(原文块)", False),
    ("fragment_lines_all", "碎片行(全文)", False),
    ("mid_sentence_pairs", "半句对数", False),
    ("mid_sentence_ratio", "半句占比", True),
    ("images", "图片", False),
    ("table_lines", "表格行", False),
    ("placeholders_left", "残留占位符", False),
    ("refs_translated", "参考文献被译比例(条目级)", True),
    ("refs_cjk_char_ratio", "参考文献中文占比(字符级)", True),
    ("no_cjk_pairs", "无中文译文对", False),
    ("identical_pairs", "原文=译文对", False),
    ("chars", "字符数", False),
    ("lines", "行数", False),
]


def _fmt_value(key: str, value, as_ratio: bool) -> str:
    if value is None:
        return "-"
    if key == "refs_present":
        return "是" if value else "否"
    if as_ratio:
        return f"{float(value) * 100:.1f}%"
    if isinstance(value, float):
        return f"{value:g}"
    return str(value)


def _fmt_delta(key: str, before, after, as_ratio: bool) -> str:
    if before is None or after is None:
        return "-"
    if as_ratio:
        delta = (float(after) - float(before)) * 100.0
        return f"{delta:+.1f}pp"
    if isinstance(before, bool) or isinstance(after, bool):
        return "变化" if before != after else "不变"
    try:
        delta = float(after) - float(before)
    except (TypeError, ValueError):
        return "-"
    if isinstance(before, int) and isinstance(after, int):
        return f"{int(round(delta)):+d}" if delta else "0"
    return f"{delta:+.4g}" if delta else "0"


def compare(before_md: str, after_md: str) -> str:
    """对比新旧两份对照 Markdown，返回可直接贴进报告的 markdown 表格。"""
    b = metrics(before_md)
    a = metrics(after_md)

    header = "| 指标 | before | after | 变化 |\n| --- | ---: | ---: | ---: |"
    rows = []
    for key, label, as_ratio in _COMPARE_ROWS:
        rows.append(
            "| {} | {} | {} | {} |".format(
                label,
                _fmt_value(key, b.get(key), as_ratio),
                _fmt_value(key, a.get(key), as_ratio),
                _fmt_delta(key, b.get(key), a.get(key), as_ratio),
            )
        )
    return header + "\n" + "\n".join(rows)


# ---------------------------------------------------------------------------
# 命令行自测
# ---------------------------------------------------------------------------

def _read(path: str) -> str:
    with open(path, encoding="utf-8") as f:
        return f.read()


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    if not argv:
        print(__doc__)
        print("用法: py eval.py <md>  或  py eval.py before.md after.md")
        return 2
    if len(argv) == 1:
        print(json.dumps(metrics(_read(argv[0])), ensure_ascii=False, indent=2))
        return 0
    print(compare(_read(argv[0]), _read(argv[1])))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
