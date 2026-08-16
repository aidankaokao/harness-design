"""註冊前先試打一次。

**用 ``GET /models`` 而不是真的送一次對話**：不花錢、不留紀錄，而且它同時驗了三件事
——端點通不通、憑證對不對、以及（回得出清單時）那個模型名稱存不存在。

模型清單對不上時只**警告不失敗**：有些服務的 ``/models`` 不列全部（或做了權限過濾），
把它當成硬性錯誤會擋掉本來能用的設定。
"""

from __future__ import annotations

from dataclasses import dataclass, field

import httpx


@dataclass(frozen=True, slots=True)
class ProbeResult:
    """一次探測的結果。**永遠不含憑證的值。**"""

    ok: bool
    detail: str
    models: list[str] = field(default_factory=list)
    warning: str = ""


async def probe(
    base_url: str,
    *,
    api_key: str | None = None,
    model: str = "",
    timeout_seconds: float = 15.0,
) -> ProbeResult:
    """試連一個 OpenAI 相容端點。

    :param base_url: 例如 ``https://api.openai.com/v1``。
    :param api_key: 已解析出來的憑證；本機服務通常不需要。
    :param model: 要順便確認存不存在的模型名稱。
    :param timeout_seconds: 逾時。設短一點——這是互動操作，使用者在等。
    :returns: 結果。**任何失敗都回 ``ok=False``，不拋例外**——這是使用者在填表單，
        壞掉的網址是預期輸入，不是程式錯誤。
    """
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    url = f"{base_url.rstrip('/')}/models"
    try:
        async with httpx.AsyncClient(timeout=timeout_seconds) as client:
            response = await client.get(url, headers=headers)
    except httpx.TimeoutException:
        return ProbeResult(False, f"連線逾時（{timeout_seconds:g} 秒）：{url}")
    except httpx.HTTPError as error:
        return ProbeResult(False, f"連不上 {url}：{type(error).__name__} {error}")

    if response.status_code in (401, 403):
        return ProbeResult(False, f"憑證被拒（HTTP {response.status_code}）")
    if response.status_code == 404:
        return ProbeResult(False, f"端點找不到 /models（HTTP 404）：{url}")
    if response.status_code >= 400:
        return ProbeResult(False, f"HTTP {response.status_code}：{response.text[:200]}")

    models = _model_names(response)
    if model and models and model not in models:
        # 只警告不失敗——有些服務不會列出全部模型。
        return ProbeResult(
            True,
            f"連線成功，看到 {len(models)} 個模型",
            models,
            warning=f"清單裡沒有 '{model}'，但有些服務不會列出全部，仍可試用",
        )
    return ProbeResult(True, f"連線成功，看到 {len(models)} 個模型", models)


def _model_names(response: httpx.Response) -> list[str]:
    try:
        payload = response.json()
    except ValueError:
        return []
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, list):
        return []
    return sorted(
        str(one["id"]) for one in data if isinstance(one, dict) and one.get("id")
    )


__all__ = ["ProbeResult", "probe"]
