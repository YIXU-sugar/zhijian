# -*- coding: utf-8 -*-
"""prompts.py —— 翻译提示词 + 公式占位符校验。

占位符约定（与 layout.py / render.py 对齐）：
    ⟦EQn⟧  行间公式（display=True），渲染时单独成行
    ⟦Mn⟧   行内公式（display=False），渲染时就地内联
模型必须原样保留占位符；check_placeholders 在重试前拦截丢失 / 重复 / 多出 / 顺序错乱。
"""
import re
from collections import Counter

PLACEHOLDER_RE = re.compile(r"⟦(?:EQ|M)\d+⟧")

SYSTEM = """你是专业的学术论文翻译助手，负责把英文学术论文翻译成简体中文。

【公式占位符规则（最高优先级）】
1. 文本中形如 ⟦EQ1⟧、⟦M1⟧ 的是公式占位符：⟦EQ…⟧ 代表行间公式，⟦M…⟧ 代表行内公式。
2. 占位符必须原样保留：不得翻译、不得改写、不得删除、不得新增、不得调换先后顺序，也不得在 ⟦ 与 ⟧ 之间插入空格或换行。
3. 只翻译占位符以外的英文内容；数字、变量名、引用编号（如 [1]、[7]-[28]）、单位、网址、邮箱保持原样。
4. 不要寒暄、不要解释、不要复述原文，也不要输出“译文：”之类的前缀，只输出译文本身。
5. 保持与原文相同的段落数：原文用空行分段，译文也用空行分段，不合并、不拆分段落；原文某段只有公式占位符时，译文就原样输出该占位符。
6. 如果待译文本是标题（小节标题 / 章节标题），只输出标题译文本身，不要复述上一节标题，也不要把多行内容合并成一条标题。
7. 【所在章节】【文档标题】只用来帮助理解术语，绝对不要把标题文字抄进正文译文里。"""

_USER_HEADER = ("请把下面的英文学术文本翻译成中文，只输出译文，"
                "并原样保留所有 ⟦EQn⟧ / ⟦Mn⟧ 占位符：")


def _section(label: str, body: str) -> str:
    return f"【{label}】\n{body.strip()}"


def build_user(text: str, glossary: str = "", context: str = "") -> str:
    """拼 user 消息：可选术语表 + 可选上下文（上一块末句 / 章节标题）+ 待译文本。

    glossary / context 允许是空串；也兼容调用方已经带【…】标题的格式串
    （如 agent_v4.py 传入的 "【术语表（统一使用）】\\n…"），此时不再重复加标题。
    """
    parts = [_USER_HEADER]
    glossary = (glossary or "").strip()
    context = (context or "").strip()
    if glossary:
        parts.append(glossary if glossary.startswith("【")
                     else _section("术语表（统一使用）", glossary))
    if context:
        parts.append(context if context.startswith("【")
                     else _section("上下文（仅供理解，不要翻译）", context))
    parts.append(_section("待翻译文本", text or ""))
    return "\n\n".join(parts)


def placeholders_in(text: str) -> list[str]:
    """返回文本中的占位符列表（按出现顺序，含重复）。"""
    return PLACEHOLDER_RE.findall(text or "")


def check_placeholders(src: str, out: str, order: bool = True) -> list[str]:
    """检查译文是否原样保留了原文占位符；返回中文问题列表，空列表 = 通过。

    order=False 时只核对数量（用于最后一轮兜底：中文语序常把行内公式前后倒置，
    数量对得上就不会丢内容，渲染出来仍然可读）。
    """
    src_seq = placeholders_in(src)
    out_seq = placeholders_in(out)
    src_count = Counter(src_seq)
    out_count = Counter(out_seq)

    issues = []
    # 1) 丢失（含出现次数变少）
    for name, expected in src_count.items():
        got = out_count.get(name, 0)
        if got < expected:
            issues.append(f"丢失占位符 {name}：原文 {expected} 次，译文 {got} 次")
    # 2) 重复 / 多出
    for name, got in out_count.items():
        expected = src_count.get(name, 0)
        if expected == 0:
            issues.append(f"多出占位符 {name}：原文没有，译文出现 {got} 次")
        elif got > expected:
            issues.append(f"重复占位符 {name}：原文 {expected} 次，译文 {got} 次")

    # 3) 顺序错乱（数量先对齐再比顺序，避免丢一个又连带报顺序问题）
    if order and not issues:
        src_order = list(dict.fromkeys(src_seq))
        out_order = list(dict.fromkeys(out_seq))
        if src_order != out_order:
            fmt = lambda seq: "、".join(seq) if seq else "（无）"  # noqa: E731
            issues.append(f"占位符顺序错乱：原文顺序 {fmt(src_order)}，译文顺序 {fmt(out_order)}")
    return issues


if __name__ == "__main__":
    sample_text = (
        "The pest population is governed by the saturating incidence function\n\n"
        "⟦EQ1⟧\n\n"
        "where β is the baseline transmission rate and S(t) follows logistic growth "
        "with intrinsic growth rate r and carrying capacity K, namely ⟦M1⟧. "
        "Infected pests do not reproduce [1]-[3]."
    )
    print("=" * 78)
    print("【示例 user 消息】（可直接拿去做肉眼检查）")
    print("=" * 78)
    print(build_user(
        sample_text,
        glossary="【术语表（统一使用）】\nsaturated incidence = 饱和发生率\n"
                 "impulsive control = 脉冲控制",
        context="【所在章节】II. MODEL FORMULATION\n"
                "【上一段结尾】…the total population N(t) is divided into S(t) and I(t).",
    ))
    print("=" * 78)
    print("占位符：", placeholders_in(sample_text))
