"""[Service Provider] 把設定存成一個 JSON 檔。

設定只有幾筆、整份一起讀寫、而且要看得懂——這三件事都指向純文字檔而不是資料庫。
壞掉的時候使用者可以直接打開來看，這在「我的路由怎麼不見了」那種時刻很值錢。

⚠️ **這個檔案不加密，因為它裡面沒有祕密**——憑證只有參照（環境變數名稱或保管庫 id），
真正的值在 ``ctx.secrets``。
"""

from __future__ import annotations

import asyncio
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ...core.context import Context, Service
from .types import DataSourceRecord, RouteRecord, SettingsError, SettingsStore

SETTINGS_FILE = "settings.json"
FORMAT_VERSION = 1


@dataclass(frozen=True, slots=True)
class SettingsConfig:
    state_dir: Path | None = None


class JsonSettings(Service, SettingsStore):
    """``ctx.settings`` 的 JSON 檔實作。

    整份設定放在記憶體，寫入時整份落盤。設定只有幾筆，做增量更新只會換來難懂的程式碼。
    """

    name = "settings"
    inject = ("world",)

    def __init__(self, ctx: Context, config: Any = None) -> None:
        super().__init__(ctx, config)
        self._settings = _coerce(config)
        self._path: Path | None = None
        self._routes: dict[str, RouteRecord] = {}
        self._active: str | None = None
        self._skills: set[str] = set()
        self._datasources: dict[str, DataSourceRecord] = {}
        self._lock = asyncio.Lock()

    async def start(self) -> None:
        directory = self._settings.state_dir or Path.home() / ".harness" / "state"
        directory.mkdir(parents=True, exist_ok=True)
        # 跟 session 資料庫與保管庫同一條規則——狀態不進工作區。
        self.ctx.world.assert_outside(directory / SETTINGS_FILE, "設定檔")
        self._path = directory / SETTINGS_FILE
        await asyncio.to_thread(self._read)

    # ── 讀 ──────────────────────────────────────────────────────────────

    def routes(self) -> list[RouteRecord]:
        return [self._routes[name] for name in sorted(self._routes)]

    def route(self, name: str) -> RouteRecord | None:
        return self._routes.get(name)

    def active(self) -> RouteRecord | None:
        if self._active is not None:
            return self._routes.get(self._active)
        return None

    def enabled_skills(self) -> frozenset[str]:
        return frozenset(self._skills)

    def datasources(self) -> list[DataSourceRecord]:
        return [self._datasources[name] for name in sorted(self._datasources)]

    # ── 寫 ──────────────────────────────────────────────────────────────

    async def put_route(self, record: RouteRecord) -> RouteRecord:
        checked = record.validate()
        async with self._lock:
            self._routes[checked.name] = checked
            # 第一個加入的自動成為使用中的。不然使用者加完還是不能用，只是多一步困惑。
            if self._active is None:
                self._active = checked.name
            await self._save()
        self.ctx.emit("settings/changed")
        return checked

    async def delete_route(self, name: str) -> bool:
        async with self._lock:
            if name not in self._routes:
                return False
            del self._routes[name]
            if self._active == name:
                # 刪掉使用中的那個就自動改指向剩下的第一個——留一個指向空氣的
                # active 只會讓下一次請求爆在很遠的地方。
                self._active = next(iter(sorted(self._routes)), None)
            await self._save()
        self.ctx.emit("settings/changed")
        return True

    async def set_skill_enabled(self, name: str, enabled: bool) -> None:
        async with self._lock:
            if enabled:
                self._skills.add(name)
            else:
                self._skills.discard(name)
            await self._save()
        self.ctx.emit("settings/changed")

    async def put_datasource(self, record: DataSourceRecord) -> DataSourceRecord:
        checked = record.validate()
        # ⚠️ **在寫入前擋掉**。資料庫落進工作區的話，agent 用 `read` 就整個讀走了，
        # `ctx.datasource` 這層受控查詢就白做——那個檢查不能只在掛載時做，因為使用者
        # 是在執行期加來源的。
        #
        # 只有本機檔案要檢查：Postgres 是一條連線，沒有「在不在工作區裡」這回事。
        if checked.kind == "sqlite":
            self.ctx.world.assert_outside(Path(checked.path), f"資料來源 '{checked.name}'")
        async with self._lock:
            self._datasources[checked.name] = checked
            await self._save()
        self.ctx.emit("settings/changed")
        return checked

    async def delete_datasource(self, name: str) -> bool:
        async with self._lock:
            if name not in self._datasources:
                return False
            del self._datasources[name]
            await self._save()
        self.ctx.emit("settings/changed")
        return True

    async def set_active(self, name: str) -> None:
        async with self._lock:
            if name not in self._routes:
                raise SettingsError(f"沒有路由 '{name}'")
            self._active = name
            await self._save()
        self.ctx.emit("settings/changed")

    # ── 檔案 ────────────────────────────────────────────────────────────

    def _read(self) -> None:
        assert self._path is not None
        if not self._path.exists():
            return
        raw = json.loads(self._path.read_text(encoding="utf-8"))
        version = raw.get("version")
        if version != FORMAT_VERSION:
            # 格式變了就要有明確的遷移。靜默讀進來會得到一份意義不明的設定。
            raise SettingsError(
                f"{self._path} 的格式版本是 {version}，這個版本只認得 {FORMAT_VERSION}"
            )
        for entry in raw.get("routes", []):
            record = RouteRecord.from_json(entry)
            self._routes[record.name] = record
        active = raw.get("active")
        self._active = active if active in self._routes else None
        # 舊設定檔沒有這個鍵，讀出來就是空的——正好等於「全部關閉」，不必遷移。
        self._skills = {str(name) for name in raw.get("enabled_skills", [])}
        for entry in raw.get("datasources", []):
            record = DataSourceRecord.from_json(entry)
            self._datasources[record.name] = record

    async def _save(self) -> None:
        await asyncio.to_thread(self._write)

    def _write(self) -> None:
        assert self._path is not None
        payload = {
            "version": FORMAT_VERSION,
            "active": self._active,
            "routes": [self._routes[name].to_json() for name in sorted(self._routes)],
            "enabled_skills": sorted(self._skills),
            "datasources": [
                self._datasources[name].to_json() for name in sorted(self._datasources)
            ],
        }
        body = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
        temporary = self._path.with_suffix(".json.tmp")
        temporary.write_text(body, encoding="utf-8")
        # 寫暫存再 rename：中途斷電只會留下舊檔，不會留下半個檔。
        os.replace(temporary, self._path)


def _coerce(config: Any) -> SettingsConfig:
    if isinstance(config, SettingsConfig):
        return config
    settings = config or {}
    state_dir = settings.get("state_dir")
    return SettingsConfig(state_dir=Path(state_dir) if state_dir else None)


__all__ = ["FORMAT_VERSION", "SETTINGS_FILE", "JsonSettings", "SettingsConfig"]
