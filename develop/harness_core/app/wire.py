"""前後端之間的協定。

**後端只吐事件流，UI 是消費者。** 網頁、桌面、CLI 都訂閱同一份東西，所以協定設計
對不對，決定了之後加介面貴不貴。

呈現視圖在**伺服器端**算好再送出去——工具定義在後端，UI 不該認識工具，只認識六種
卡片。加一個用既有卡片的新工具，前端一行都不用改。
"""

from __future__ import annotations

from dataclasses import asdict, is_dataclass
from typing import Any, Literal

from pydantic import BaseModel, Field

from ..core.json_value import JsonValue


def view_to_json(view: Any) -> JsonValue | None:
    """把呈現意圖轉成中性的 JSON。

    :param view: :mod:`~harness_core.core.tools.presentation` 裡的呈現意圖，或 ``None``。
    :returns: JSON 物件（``card`` 欄位是判別標籤），或 ``None``。
    """
    if view is None or isinstance(view, type) or not is_dataclass(view):
        return None
    return asdict(view)


# ── 伺服器 → 客戶端 ─────────────────────────────────────────────────────


class SessionEventFrame(BaseModel):
    """一筆 session 事件，附上算好的呈現意圖。"""

    kind: Literal["session"] = "session"
    seq: int
    type: str
    time: int
    data: Any
    view: Any = None
    """``tool/call`` 與 ``tool/result`` 才有。UI 依 ``view.card`` 決定怎麼畫。"""


class StatusFrame(BaseModel):
    """agent 的生命週期狀態。"""

    kind: Literal["status"] = "status"
    status: Literal["idle", "running"]


class ApprovalFrame(BaseModel):
    """一個等待回答的核可詢問。"""

    kind: Literal["approval"] = "approval"
    id: str
    tool: str
    arguments: Any
    reason: str | None = None


class ApprovalResolvedFrame(BaseModel):
    """某個詢問已經有答案了（可能是別的分頁回答的）。"""

    kind: Literal["approval-resolved"] = "approval-resolved"
    id: str


class ErrorFrame(BaseModel):
    """turn 層級的失敗，讓 UI 有東西可以顯示。"""

    kind: Literal["error"] = "error"
    message: str


Frame = (
    SessionEventFrame
    | StatusFrame
    | ApprovalFrame
    | ApprovalResolvedFrame
    | ErrorFrame
)
"""SSE 串流上的一格。用 ``kind`` 判別。"""


# ── 客戶端 → 伺服器 ─────────────────────────────────────────────────────


class CreateSessionRequest(BaseModel):
    """開一個新 session。"""

    id: str | None = None


class SendMessageRequest(BaseModel):
    """送一則使用者訊息。"""

    text: str = Field(min_length=1)


class AnswerApprovalRequest(BaseModel):
    """回答一個核可詢問。

    一個三值欄位，不是 ``granted`` + ``always`` 兩個布林——後者拼得出「永遠拒絕」
    這個沒有實作的組合，前者讓它根本無法被表達。
    """

    decision: Literal["once", "always", "deny"]


# ── 一般回應 ────────────────────────────────────────────────────────────


class SessionSummary(BaseModel):
    """列表用的 session 摘要。"""

    id: str
    status: Literal["idle", "running"]
    events: int
    title: str | None = None
    """自動命名的結果；還沒命名時是 ``None``，UI 自己決定退回顯示什麼。"""
    active: bool = True
    """已經載入記憶體。``False`` 表示只存在持久層，點開才會 hydrate。"""
    updated_at: int = 0


class CredentialOut(BaseModel):
    """憑證的對外樣貌。

    ⚠️ **這個型別裝不下一個金鑰。** 只有來源、名字，以及「現在解析得出來嗎」——最後那個
    是為了讓「連不上」看得出原因（多半是沒設），而不必有人去 shell 裡 echo 真的 key。
    """

    kind: Literal["none", "env", "vault"] = "none"
    name: str = ""
    resolved: bool = False


class CredentialIn(BaseModel):
    """使用者填的憑證。**唯一會帶著金鑰值的型別，而且只往一個方向走。**"""

    kind: Literal["none", "env", "vault"] = "none"
    name: str = ""
    """``env`` 是環境變數名稱。``vault`` 留空——保管庫 id 由後端從路由名稱決定。"""
    value: str | None = None
    """``vault`` 模式要設定的新值。留 ``None`` 表示沿用已存的那個。"""


class RouteInfo(BaseModel):
    """一個 LLM 路由的對外樣貌。"""

    name: str
    base_url: str
    model: str = ""
    credential: CredentialOut = Field(default_factory=CredentialOut)
    active: bool = False
    """這是不是目前用的路由。"""
    parallel_tool_calls: bool = False
    structured_output: bool = False
    reasoning_effort: bool = False
    vision: bool = False
    context_window: int | None = None


class RouteInput(BaseModel):
    """新增或修改一個路由。"""

    base_url: str
    model: str
    credential: CredentialIn = Field(default_factory=CredentialIn)
    parallel_tool_calls: bool = False
    structured_output: bool = False
    reasoning_effort: bool = False
    vision: bool = False
    context_window: int | None = None


class ProbeRequest(BaseModel):
    """試連一個還沒儲存的設定。"""

    base_url: str
    model: str = ""
    credential: CredentialIn = Field(default_factory=CredentialIn)


class ProbeResponse(BaseModel):
    ok: bool
    detail: str
    models: list[str] = Field(default_factory=list)
    warning: str = ""


class RoutePreset(BaseModel):
    """常見服務的預填值，省得使用者去查端點長什麼樣。"""

    name: str
    base_url: str
    api_key_env: str | None = None


class SkillInfo(BaseModel):
    """設定頁上的一列 skill。

    ⚠️ **不含正文。** 正文是給模型的指引，可能很長，而設定頁只需要「這是什麼、開了沒」。
    """

    name: str
    description: str
    when_to_use: str = ""
    source: str = "builtin"
    enabled: bool = False
    has_resources: bool = False
    """目錄裡有隨附檔案。目前 agent 拿不到它們——純指引的 skill 才完全可用。"""


class SkillProblemInfo(BaseModel):
    """一份讀不進來的 skill。讀不進來要看得到，不然症狀是「它就是沒出現」。"""

    path: str
    reason: str


class SkillToggle(BaseModel):
    """打開或關閉一個 skill。"""

    enabled: bool


class DataSourceInput(BaseModel):
    """使用者在設定頁填的資料來源。

    ⚠️ ``credential`` 進得來、**出不去**——跟 LLM 路由同一條規矩：值只往伺服器走。
    """

    kind: str = "sqlite"
    path: str = ""
    """SQLite：檔案的絕對路徑。"""
    dsn: str = ""
    """連線字串，**不含密碼**（各家 scheme 不同）。"""
    options: dict[str, str] = Field(default_factory=dict)
    """provider 專屬的設定（Influx 的 url / org / bucket）。**不放祕密。**"""
    credential: CredentialIn | None = None
    description: str = ""


class DataSourceInfo(BaseModel):
    """一個已註冊的資料來源。

    ⚠️ 帶 ``mounted``：設定裡有、但實際掛不上去（檔案不見了、被移進工作區）是會發生的
    ——**那個落差要看得見**，不然使用者只會覺得「我明明加了」。
    """

    name: str
    kind: str = "sqlite"
    path: str = ""
    dsn: str = ""
    options: dict[str, str] = Field(default_factory=dict)
    credential: CredentialOut = Field(default_factory=CredentialOut)
    description: str = ""
    mounted: bool = False
    problem: str = ""


class DataSourceProbe(BaseModel):
    """測試連線的結果：這個檔案裡有哪些表。"""

    ok: bool
    detail: str = ""
    tables: list[str] = Field(default_factory=list)


class AssistantAsk(BaseModel):
    """問助手一個關於這個應用的問題。

    ⚠️ 帶 ``help``（前端那份寫死的說明）而不是後端自己存一份：**答案的來源只有一處**，
    兩邊各存一份遲早會分岔，而分岔的症狀是「助手講的跟說明頁不一樣」。
    """

    question: str
    help: list[dict[str, str]] = Field(default_factory=list)


class AssistantReply(BaseModel):
    """助手的回答。"""

    text: str
    model: str = ""


class AppInfo(BaseModel):
    """UI 啟動時要知道的事。"""

    workspace: str
    provider: str
    model: str
    permission_mode: str
    tools: list[str]
    routes: list[RouteInfo] = Field(default_factory=list)
    sandbox: str = ""
    """`bash` 現在**實際**跑在哪一套隔離底下；空字串表示沒有。

    這是「現在是什麼」不是「設定是什麼」——`auto` 模式下設定寫著要沙箱、平台不支援
    就沒有，而使用者需要看得出這個差別。"""


__all__ = [
    "AnswerApprovalRequest",
    "AppInfo",
    "AssistantAsk",
    "AssistantReply",
    "ApprovalFrame",
    "ApprovalResolvedFrame",
    "CreateSessionRequest",
    "ErrorFrame",
    "CredentialIn",
    "DataSourceInfo",
    "DataSourceInput",
    "DataSourceProbe",
    "CredentialOut",
    "Frame",
    "ProbeRequest",
    "ProbeResponse",
    "RouteInfo",
    "RouteInput",
    "RoutePreset",
    "SendMessageRequest",
    "SessionEventFrame",
    "SessionSummary",
    "SkillInfo",
    "SkillProblemInfo",
    "SkillToggle",
    "StatusFrame",
    "view_to_json",
]
