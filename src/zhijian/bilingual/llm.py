# -*- coding: utf-8 -*-
"""大模型调用与术语表（迁移自 paper-translator-agent/agent.py）。

与旧实现的两点差异：
1. API key 惰性读取 ``os.environ``：应用启动 / 单元测试不需要预先设置密钥，
   只有在真正调用模型时才检查，缺密钥时抛出可读的中文错误；
2. 去掉 print / CLI，改为纯函数返回，供 pipeline 与 API 复用。
"""
import json
import os
import time

import requests

BASE_URL = "https://api.deepseek.com"
MODEL = "deepseek-chat"
MAX_RETRY = 3            # 网络抖动 / 限流时的重试次数
RETRY_BACKOFF = 0.5      # 退避基数（秒）：0.5 → 1 → 2
MAX_GLOSSARY_CHARS = 20000   # 提取术语时最多读入的字符数（控制成本）

EXTRACT_SYSTEM = """你是一名学术术语专家。请从下面的论文文本中提取所有专业术语与固定表达（数学、生物、控制论等领域），并为每个术语给出唯一、准确的简体中文译法。

要求：
1. 只提取专业术语 / 领域固定表达，跳过普通词汇（如 paper、method、result）
2. 每个英文术语只对应一个中文译法（若存在多义，选本文语境下最贴切的一个）
3. 严格输出 JSON 对象，不要输出其他任何内容，格式：
   {"terms": [{"en": "physical management", "zh": "物理治理"}, ...]}
4. 最多提取 50 个，按重要性 / 出现频率排序"""


def call_llm(system, user, temperature=0.2, retries=MAX_RETRY):
    """调用 DeepSeek 对话接口。

    网络异常、429 与 5xx 视为可重试，按 0.5/1/2 秒指数退避；其余 4xx
    （密钥无效、参数错误等）立即抛出，重试没有意义。
    一次抖动不应该变成译文里的「[翻译失败: ...]」。
    """
    api_key = os.environ.get("DEEPSEEK_API_KEY", "")
    if not api_key:
        raise RuntimeError("未配置 DEEPSEEK_API_KEY 环境变量，无法调用翻译模型")

    attempts = max(1, retries)
    last_error = None
    for attempt in range(attempts):
        try:
            resp = requests.post(
                f"{BASE_URL}/v1/chat/completions",
                headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                json={
                    "model": MODEL,
                    "messages": [
                        {"role": "system", "content": system},
                        {"role": "user", "content": user},
                    ],
                    "temperature": temperature,
                },
                timeout=120,
            )
        except requests.RequestException as exc:          # 连接失败 / 超时：可重试
            last_error = exc
        else:
            if resp.status_code == 429 or resp.status_code >= 500:
                last_error = requests.HTTPError(
                    f"HTTP {resp.status_code}: {resp.text[:200]}", response=resp)
            else:
                resp.raise_for_status()                    # 其余 4xx 直接抛
                return resp.json()["choices"][0]["message"]["content"]
        if attempt == attempts - 1:
            break
        time.sleep(RETRY_BACKOFF * (2 ** attempt))
    raise last_error


def parse_glossary(raw):
    """把大模型返回的文本解析成术语列表（容忍 ```json``` 代码块等噪声）。"""
    text = (raw or "").strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[-1]
        if text.rstrip().endswith("```"):
            text = text.rstrip()[:-3]
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end == -1:
        raise ValueError(f"未能从模型输出中解析出 JSON：{text[:200]}")
    data = json.loads(text[start:end + 1])
    if isinstance(data, list):
        return data
    return data.get("terms", [])


def load_or_build_glossary(full_text, path):
    """已有术语表就直接加载（可手动改译法后重跑），否则提取并写入 JSON 文件。"""
    path = str(path)
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            data = None
        terms = data.get("terms") if isinstance(data, dict) else data
        if isinstance(terms, list):
            return terms
    raw = call_llm(EXTRACT_SYSTEM, (full_text or "")[:MAX_GLOSSARY_CHARS], temperature=0.0)
    terms = parse_glossary(raw)
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"terms": terms}, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)
    return terms


def glossary_text(glossary):
    """把术语表拼成提示词片段；兼容 {en: zh} 与 agent.py 的 [{"en", "zh"}] 两种形态。"""
    if not glossary:
        return ""
    if isinstance(glossary, dict):
        items = [f"{en} = {zh}" for en, zh in glossary.items()]
    else:
        items = [f"{t.get('en', '')} = {t.get('zh', '')}" for t in glossary
                 if isinstance(t, dict) and t.get("en")]
    if not items:
        return ""
    return "【术语表（统一使用）】\n" + "\n".join(items)
