"""双语对照稿的纯本地单元测试：占位符校验、Markdown 解析、版式辅助函数。

这些用例不访问网络、不写数据目录，可在沙箱里直接跑。
"""

from zhijian.bilingual.eval import parse_pairs
from zhijian.bilingual.prompts import build_user, check_placeholders, placeholders_in

MD = """## 摘要

**原文**：
A short sentence with a formula ⟦EQ1⟧.

**译文**：
一句带公式 ⟦EQ1⟧ 的短句。

**原文**：
Inline ⟦M2⟧ and citation [1].

**译文**：
行内 ⟦M2⟧ 与引用 [1]。

## 下一节
"""


def test_placeholders_preserved():
    assert check_placeholders("⟦EQ1⟧ text", "⟦EQ1⟧ 文本") == []


def test_placeholders_reports_missing_duplicate_extra():
    lost = check_placeholders("a ⟦EQ1⟧ b ⟦M1⟧", "a b ⟦M1⟧")
    assert any("丢失占位符 ⟦EQ1⟧" in item for item in lost)

    dup = check_placeholders("⟦EQ1⟧", "⟦EQ1⟧ ⟦EQ1⟧")
    assert any("重复占位符 ⟦EQ1⟧" in item for item in dup)

    extra = check_placeholders("plain", "plain ⟦EQ2⟧")
    assert any("多出占位符 ⟦EQ2⟧" in item for item in extra)


def test_placeholders_order_can_be_relaxed():
    src, out = "⟦EQ1⟧ then ⟦M1⟧", "先 ⟦M1⟧ 再 ⟦EQ1⟧"
    assert check_placeholders(src, out)  # 顺序问题
    assert check_placeholders(src, out, order=False) == []  # 数量对得上即可


def test_placeholders_in_order():
    assert placeholders_in("x ⟦EQ2⟧ y ⟦M10⟧") == ["⟦EQ2⟧", "⟦M10⟧"]


def test_parse_pairs_cuts_heading():
    pairs = parse_pairs(MD)
    assert len(pairs) == 2
    assert "A short sentence" in pairs[0][0]
    assert "一句带公式" in pairs[0][1]
    # 下一个结构标题不能被吞进译文
    assert "下一节" not in pairs[1][1]


def test_build_user_sections():
    text = build_user("hello", glossary="g", context="c")
    assert "【待翻译文本】" in text
    assert "hello" in text
    assert "【术语表" in text
    assert "【上下文" in text
