"""模型适配：密钥仅在服务端读取，不记录请求正文。"""

import json
import os
import time

import httpx

RETRY_STATUS = {429, 500, 502, 503, 504}


def secret(name):
    value = os.getenv(name)
    if not value and os.name == "nt":
        import winreg

        for hive, path in (
            (winreg.HKEY_CURRENT_USER, "Environment"),
            (
                winreg.HKEY_LOCAL_MACHINE,
                r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment",
            ),
        ):
            try:
                with winreg.OpenKey(hive, path) as key:
                    value = winreg.QueryValueEx(key, name)[0]
            except OSError:
                pass
            if value:
                break
    if not value:
        raise ValueError(f"未配置 {name}")
    return value


def complete(messages, provider="deepseek", thinking=True):
    if provider not in ("deepseek", "deepseek-pro", "glm"):
        raise ValueError("未知模型供应商")
    vision = provider == "glm"
    key = secret("GLM_API_KEY" if vision else "DEEPSEEK_API_KEY")
    base = "https://open.bigmodel.cn/api/paas/v4" if vision else "https://api.deepseek.com"
    model = "glm-5.3-flash" if vision else "deepseek-flash"
    payload = {
        "model": model,
        "messages": messages,
        "max_tokens": 16384 if vision else 4096,
        "stream": not vision,
    }
    if vision:
        payload["thinking"] = {"type": "enabled"}
    else:
        payload["stream_options"] = {"include_usage": True}
        if not thinking:
            payload["thinking"] = {"type": "disabled"}
    started = time.monotonic()
    if vision:
        with httpx.Client(timeout=240) as client:
            response = _post_with_retry(
                client, base + "/chat/completions", {"Authorization": "Bearer " + key}, payload
            )
        if response.status_code != 200:
            raise ValueError(
                f"GLM 调用失败，HTTP {response.status_code}；请检查 GLM_API_KEY、模型权限与额度"
            )
        data = response.json()
        choices = data.get("choices") or []
        if not choices:
            raise ValueError("GLM 未返回有效回答")
        content = choices[0].get("message", {}).get("content") or ""
        if not content:
            raise ValueError("GLM 未返回正文，可能思考阶段已达到输出上限")
        return {
            "content": content,
            "model": model,
            "usage": data.get("usage") or {},
            "finish_reason": choices[0].get("finish_reason"),
            "seconds": round(time.monotonic() - started, 2),
        }
    parts, usage, finish = [], {}, None
    with httpx.Client(timeout=180) as client:
        with client.stream(
            "POST",
            base + "/chat/completions",
            headers={"Authorization": "Bearer " + key},
            json=payload,
        ) as response:
            if response.status_code != 200:
                raise ValueError(
                    f"{provider} 调用失败，HTTP {response.status_code}；请检查模型权限、密钥地域与接入地址"
                )
            for line in response.iter_lines():
                if not line.startswith("data: "):
                    continue
                data = line[6:]
                if data == "[DONE]":
                    break
                try:
                    item = json.loads(data)
                except json.JSONDecodeError:
                    continue
                if item.get("error"):
                    raise ValueError(f"{provider} 返回流式错误")
                usage = item.get("usage") or usage
                for choice in item.get("choices", []):
                    parts.append(choice.get("delta", {}).get("content") or "")
                    finish = choice.get("finish_reason") or finish
    content = "".join(parts)
    if not content:
        raise ValueError("模型未返回正文，请重试或检查输出长度设置")
    return {
        "content": content,
        "model": model,
        "usage": usage,
        "finish_reason": finish,
        "seconds": round(time.monotonic() - started, 2),
    }


def _post_with_retry(client, url, headers, payload, attempts=3):
    """GLM 非流式调用：429/5xx/网络错误做 0.8s、1.6s 退避重试。"""
    delay = 0.8
    last_error = ""
    for attempt in range(attempts):
        try:
            response = client.post(url, headers=headers, json=payload)
        except httpx.TransportError as exc:
            last_error = f"网络错误 {type(exc).__name__}"
        else:
            if response.status_code not in RETRY_STATUS:
                return response
            last_error = f"HTTP {response.status_code}"
        if attempt + 1 < attempts:
            time.sleep(delay)
            delay *= 2
    raise ValueError(f"GLM 调用失败（{last_error}）；已重试 {attempts} 次，请检查网络、额度或稍后再试")
