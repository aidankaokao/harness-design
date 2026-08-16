"""[Service Definition] 執行期可改的部署設定（``ctx.settings``）。

**跟 session log 分開存，因為它們是兩種東西。** session log 是 append-only 的歷史，
設定是可變的當前值；一個要能重播，一個只在乎「現在是什麼」。混在一起會逼出「設定的
歷史版本」這種沒人要的東西。

它會被換掉的原因是**部署形態**：個人版用 JSON 檔，多人共用要放資料庫，之後可能來自
中央設定服務。同一份設定，三種存法——**單一實作**接縫。

⚠️ **這裡永遠不存憑證的值**，只存 :class:`~..secrets.types.CredentialRef`。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field, replace
from typing import Any

from ..secrets.types import CredentialRef


KINDS = ("sqlite", "postgres", "mysql", "mssql", "influx", "mongo")
"""認得的資料來源種類。**加一種資料庫就在這裡多一個**，其餘的形狀都不用動。"""


class SettingsError(ValueError):
    """設定不合法，或要改的東西不存在。"""


@dataclass(frozen=True, slots=True)
class RouteRecord:
    """一個 LLM 路由，使用者在介面上填的那些。"""

    name: str
    base_url: str
    model: str
    credential: CredentialRef = field(default_factory=CredentialRef)
    # 能力**預設全關**。實測支援了才打開——寧可大聲拒絕，也不要默默降級。
    parallel_tool_calls: bool = False
    structured_output: bool = False
    reasoning_effort: bool = False
    vision: bool = False
    context_window: int | None = None

    def validate(self) -> "RouteRecord":
        """檢查它至少是可用的。**在寫入前擋掉**，不要讓壞設定跑到第一次請求才爆。

        :raises SettingsError: 名稱、端點或模型是空的，或端點不是 http(s)。
        """
        name = self.name.strip()
        base_url = self.base_url.strip().rstrip("/")
        model = self.model.strip()
        if not name:
            raise SettingsError("路由名稱不能是空的")
        if not model:
            raise SettingsError("模型名稱不能是空的")
        if not base_url.startswith(("http://", "https://")):
            raise SettingsError(f"端點要以 http:// 或 https:// 開頭：{base_url!r}")
        if self.credential.kind != "none" and not self.credential.name.strip():
            raise SettingsError("選了憑證來源就必須指定名稱")
        return replace(self, name=name, base_url=base_url, model=model)

    def to_json(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "base_url": self.base_url,
            "model": self.model,
            "credential": self.credential.to_json(),
            "parallel_tool_calls": self.parallel_tool_calls,
            "structured_output": self.structured_output,
            "reasoning_effort": self.reasoning_effort,
            "vision": self.vision,
            "context_window": self.context_window,
        }

    @staticmethod
    def from_json(raw: dict[str, Any]) -> "RouteRecord":
        return RouteRecord(
            name=str(raw.get("name", "")),
            base_url=str(raw.get("base_url", "")),
            model=str(raw.get("model", "")),
            credential=CredentialRef.from_json(raw.get("credential")),
            parallel_tool_calls=bool(raw.get("parallel_tool_calls")),
            structured_output=bool(raw.get("structured_output")),
            reasoning_effort=bool(raw.get("reasoning_effort")),
            vision=bool(raw.get("vision")),
            context_window=raw.get("context_window"),
        )


@dataclass(frozen=True, slots=True)
class DataSourceRecord:
    """一個結構化資料來源，使用者在介面上填的那些。

    **為什麼它該住在設定裡而不是啟動參數**：換一個客戶就換一個資料庫，那是**使用者的
    業務決定**，不是部署決定。用環境變數的話，等於每個客戶都要有人幫他改啟動指令——
    而桌面版根本沒有啟動指令可以改。

    ⚠️ 這裡只有**連線資訊**。欄位的業務語意（口徑、代碼對照）是語意包的事，不是設定
    ——見 `product-architecture.md`「語意層不是接縫」。
    """

    name: str
    kind: str = "sqlite"
    """``sqlite``｜``postgres``（含 Timescale）｜``mysql``｜``mssql``｜``influx``｜``mongo``。

    ⚠️ **這不是「本地 vs 外部」的分類**，是「用哪個驅動」。同一個 Postgres 可能跑在
    這台機器上，也可能在機房——那對這一層沒有差別（`product-architecture.md` §3）。
    """
    path: str = ""
    """SQLite 檔案的絕對路徑。⚠️ **必須在工作區外面**（寫入時檢查）。"""
    dsn: str = ""
    """連線字串——**不含密碼**。各家的 scheme 不同，檢查由各自的 provider 做。

    Influx 用 :attr:`options` 而不是 DSN（它要 url + org + bucket 三個東西）。
    """
    options: dict[str, str] = field(default_factory=dict)
    """provider 專屬的額外設定（Influx 的 ``url`` / ``org`` / ``bucket``）。

    ⚠️ **這裡不放祕密**——token 一樣走 :attr:`credential`。
    """
    credential: CredentialRef = field(default_factory=CredentialRef)
    """密碼的**參照**（Postgres 用）。值在 ``ctx.secrets``，這裡永遠只有名字。"""
    description: str = ""
    """一句話說明，會寫進工具描述給模型看。"""

    def validate(self) -> "DataSourceRecord":
        """檢查它至少是可用的。

        :raises SettingsError: 名稱不合法，或這個 kind 該有的欄位不對。
        """
        name = self.name.strip()
        if not name:
            raise SettingsError("資料來源名稱不能是空的")
        if not name.replace("_", "").replace("-", "").isalnum():
            # 名稱會進工具的 enum，模型要打得出來。空白與符號只會製造拼錯的機會。
            raise SettingsError(f"資料來源名稱只能用英數字、底線與連字號：{name!r}")
        if self.kind not in KINDS:
            raise SettingsError(f"不認得的資料來源種類：{self.kind!r}")

        if self.kind == "sqlite":
            path = self.path.strip()
            if not path:
                raise SettingsError("資料庫路徑不能是空的")
            if not path.startswith("/"):
                # 相對路徑會相對於「後端當時的工作目錄」——桌面版與 CLI 不一樣，
                # 那種設定會在換一種啟動方式時安靜地指到別的地方。
                raise SettingsError(f"請用絕對路徑：{path!r}")
            return replace(
                self, name=name, path=path, description=self.description.strip()
            )

        from ..datasource.types import DataSourceError

        if self.credential.kind != "none" and not self.credential.name.strip():
            raise SettingsError("選了憑證來源就必須指定名稱")

        if self.kind == "influx":
            # Influx 要三個東西才問得出問題，缺一個就是「加了卻不能用」。
            missing = [
                key for key in ("url", "org", "bucket") if not self.options.get(key, "").strip()
            ]
            if missing:
                raise SettingsError(f"InfluxDB 還缺這些設定：{', '.join(missing)}")
            from ..datasource.influx import check_url

            try:
                check_url(self.options["url"])
            except DataSourceError as exc:
                raise SettingsError(str(exc)) from None
            return replace(self, name=name, description=self.description.strip())

        dsn = self.dsn.strip()
        if not dsn:
            raise SettingsError("連線字串不能是空的")
        # ⚠️ 密碼檢查在各自的 provider——**規則只寫一次**，而且那裡也管得到不是從設定頁
        # 進來的來源。
        checkers = {
            "postgres": "postgres",
            "mysql": "mysql",
            "mssql": "mssql",
            "mongo": "mongo",
        }
        module = __import__(
            f"harness_core.seams.datasource.{checkers[self.kind]}", fromlist=["check_dsn"]
        )
        try:
            dsn = module.check_dsn(dsn)
        except DataSourceError as exc:
            raise SettingsError(str(exc)) from None
        return replace(self, name=name, dsn=dsn, description=self.description.strip())

    def to_json(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "kind": self.kind,
            "path": self.path,
            "dsn": self.dsn,
            "options": dict(self.options),
            "credential": self.credential.to_json(),
            "description": self.description,
        }

    @staticmethod
    def from_json(raw: dict[str, Any]) -> "DataSourceRecord":
        return DataSourceRecord(
            name=str(raw.get("name", "")),
            # 舊設定檔沒有這個鍵——那時只有 SQLite，所以預設值就是正確的遷移。
            kind=str(raw.get("kind", "sqlite")),
            path=str(raw.get("path", "")),
            dsn=str(raw.get("dsn", "")),
            options={str(k): str(v) for k, v in (raw.get("options") or {}).items()},
            credential=CredentialRef.from_json(raw.get("credential")),
            description=str(raw.get("description", "")),
        )


class SettingsStore(ABC):
    """讀寫執行期設定。"""

    @abstractmethod
    def routes(self) -> list[RouteRecord]:
        """所有已註冊的路由，依名稱排序。"""

    @abstractmethod
    def route(self, name: str) -> RouteRecord | None:
        """查一個路由。"""

    @abstractmethod
    def active(self) -> RouteRecord | None:
        """目前使用中的路由；一個都沒有時為 ``None``。"""

    @abstractmethod
    async def put_route(self, record: RouteRecord) -> RouteRecord:
        """新增或覆寫一個路由。**第一個被加入的會自動成為使用中的那個**——
        不然使用者加完第一個路由還是不能用，那只是多一個困惑的步驟。"""

    @abstractmethod
    async def delete_route(self, name: str) -> bool:
        """刪掉一個路由。刪到的是使用中的那個時，自動改指向剩下的第一個。"""

    @abstractmethod
    def enabled_skills(self) -> frozenset[str]:
        """目前打開的 skill 名稱。

        ⚠️ **預設是空的。** skill 的正文會進 system prompt，等於「誰能寫 SKILL.md，
        誰就能對模型下指令」——預設全關是一道防線，不是可以調的偏好。
        """

    @abstractmethod
    async def set_skill_enabled(self, name: str, enabled: bool) -> None:
        """打開或關閉一個 skill。

        :param name: skill 名稱。
        :param enabled: 要不要打開。
        """

    @abstractmethod
    async def set_active(self, name: str) -> None:
        """指定使用中的路由。

        :raises SettingsError: 沒有這個路由。
        """

    @abstractmethod
    def datasources(self) -> list[DataSourceRecord]:
        """所有已註冊的資料來源，依名稱排序。"""

    @abstractmethod
    async def put_datasource(self, record: DataSourceRecord) -> DataSourceRecord:
        """新增或覆寫一個資料來源。

        :raises SettingsError: 設定不合法。
        """

    @abstractmethod
    async def delete_datasource(self, name: str) -> bool:
        """刪掉一個資料來源。"""


__all__ = ["KINDS", "DataSourceRecord", "RouteRecord", "SettingsError", "SettingsStore"]
