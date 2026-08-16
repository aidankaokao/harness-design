"""憑證保管庫與設定儲存。

這裡要守的不是「加密演算法對不對」（那是 cryptography 的事），而是**這一層有沒有把
金鑰放到不該放的地方**：檔案權限、工作區、以及明文有沒有落到磁碟上。
"""

import json

import pytest

from harness_core.core.context import Context, PluginError
from harness_core.seams.secrets.file import KEY_FILE, VAULT_FILE, FileVault, VaultConfig
from harness_core.seams.secrets.types import CredentialRef, SecretError
from harness_core.seams.settings.json_file import JsonSettings, SettingsConfig
from harness_core.seams.settings.types import RouteRecord, SettingsError
from harness_core.seams.world import world_plugin

SECRET = "sk-a-real-looking-secret-value"


@pytest.fixture
def workspace(tmp_path):
    root = tmp_path / "workspace"
    root.mkdir()
    return root


async def build(tmp_path, workspace) -> Context:
    ctx = Context()
    ctx.use(world_plugin, {"workspace_root": workspace, "kind": "local"})
    ctx.use(FileVault, VaultConfig(state_dir=tmp_path / "state"))
    ctx.use(JsonSettings, SettingsConfig(state_dir=tmp_path / "state"))
    await ctx.start()
    return ctx


# ── 保管庫 ──────────────────────────────────────────────────────────────


async def test_存進去再拿出來(tmp_path, workspace):
    ctx = await build(tmp_path, workspace)

    await ctx.secrets.put("k", SECRET)

    assert ctx.secrets.has("k") is True
    assert ctx.secrets.resolve(CredentialRef(kind="vault", name="k")) == SECRET
    await ctx.dispose()


async def test_磁碟上沒有明文(tmp_path, workspace):
    """這是整個「加密」唯一真的在保證的事。"""
    ctx = await build(tmp_path, workspace)
    await ctx.secrets.put("k", SECRET)
    await ctx.dispose()

    blob = (tmp_path / "state" / VAULT_FILE).read_bytes()

    assert SECRET.encode() not in blob
    assert b"sk-" not in blob


async def test_金鑰檔與保管庫都是_0600(tmp_path, workspace):
    """0644 的金鑰檔等於沒有加密——同機器上的其他使用者直接讀走。"""
    ctx = await build(tmp_path, workspace)
    await ctx.secrets.put("k", SECRET)
    await ctx.dispose()

    for name in (KEY_FILE, VAULT_FILE):
        mode = (tmp_path / "state" / name).stat().st_mode & 0o777
        assert mode == 0o600, f"{name} 的權限是 {oct(mode)}"


async def test_重開之後還在(tmp_path, workspace):
    ctx = await build(tmp_path, workspace)
    await ctx.secrets.put("k", SECRET)
    await ctx.dispose()

    ctx = await build(tmp_path, workspace)

    assert ctx.secrets.resolve(CredentialRef(kind="vault", name="k")) == SECRET
    await ctx.dispose()


async def test_金鑰檔對不上要大聲失敗而不是當成空的(tmp_path, workspace):
    """靜靜地重新開始會把使用者的憑證全部弄丟，而且他不會知道。"""
    from cryptography.fernet import Fernet

    ctx = await build(tmp_path, workspace)
    await ctx.secrets.put("k", SECRET)
    await ctx.dispose()
    (tmp_path / "state" / KEY_FILE).write_bytes(Fernet.generate_key())

    with pytest.raises(PluginError) as caught:
        await build(tmp_path, workspace)
    assert "對不上" in str(caught.value.__cause__)


async def test_刪掉(tmp_path, workspace):
    ctx = await build(tmp_path, workspace)
    await ctx.secrets.put("k", SECRET)

    assert await ctx.secrets.delete("k") is True
    assert ctx.secrets.has("k") is False
    assert await ctx.secrets.delete("k") is False
    await ctx.dispose()


async def test_落空的參照要拋不是回_None(tmp_path, workspace, monkeypatch):
    """回 None 會讓呼叫端以為「這個路由不需要憑證」，然後送出一個沒有認證的請求。"""
    monkeypatch.delenv("NOT_SET_ANYWHERE", raising=False)
    ctx = await build(tmp_path, workspace)

    with pytest.raises(SecretError):
        ctx.secrets.resolve(CredentialRef(kind="vault", name="nope"))
    with pytest.raises(SecretError):
        ctx.secrets.resolve(CredentialRef(kind="env", name="NOT_SET_ANYWHERE"))
    assert ctx.secrets.resolve(CredentialRef()) is None
    await ctx.dispose()


async def test_保管庫不准放在工作區裡(workspace):
    ctx = Context()
    ctx.use(world_plugin, {"workspace_root": workspace, "kind": "local"})
    ctx.use(FileVault, VaultConfig(state_dir=workspace / "state"))

    with pytest.raises(PluginError) as caught:
        await ctx.start()
    assert "不能放在工作區裡" in str(caught.value.__cause__)


# ── 設定 ────────────────────────────────────────────────────────────────


def route(name="local", **kw) -> RouteRecord:
    fields = dict(name=name, base_url="http://127.0.0.1:8000/v1", model="qwen3")
    fields.update(kw)
    return RouteRecord(**fields)


async def test_第一個路由自動成為使用中(tmp_path, workspace):
    ctx = await build(tmp_path, workspace)

    await ctx.settings.put_route(route("a"))
    await ctx.settings.put_route(route("b"))

    assert ctx.settings.active().name == "a"
    await ctx.dispose()


async def test_刪掉使用中的會改指向剩下的(tmp_path, workspace):
    """留一個指向空氣的 active 只會讓下一次請求爆在很遠的地方。"""
    ctx = await build(tmp_path, workspace)
    await ctx.settings.put_route(route("a"))
    await ctx.settings.put_route(route("b"))

    await ctx.settings.delete_route("a")

    assert ctx.settings.active().name == "b"
    await ctx.settings.delete_route("b")
    assert ctx.settings.active() is None
    await ctx.dispose()


async def test_設定檔裡沒有金鑰只有參照(tmp_path, workspace):
    ctx = await build(tmp_path, workspace)
    await ctx.secrets.put("route:cloud", SECRET)
    await ctx.settings.put_route(
        route("cloud", credential=CredentialRef(kind="vault", name="route:cloud"))
    )
    await ctx.dispose()

    text = (tmp_path / "state" / "settings.json").read_text(encoding="utf-8")

    assert SECRET not in text
    assert json.loads(text)["routes"][0]["credential"] == {
        "kind": "vault",
        "name": "route:cloud",
    }


async def test_壞設定在寫入前就被擋(tmp_path, workspace):
    ctx = await build(tmp_path, workspace)

    for bad in (route(base_url="ftp://x"), route(model=""), route(name="  ")):
        with pytest.raises(SettingsError):
            await ctx.settings.put_route(bad)
    assert ctx.settings.routes() == []
    await ctx.dispose()


async def test_版本對不上大聲失敗(tmp_path, workspace):
    ctx = await build(tmp_path, workspace)
    await ctx.settings.put_route(route())
    await ctx.dispose()
    path = tmp_path / "state" / "settings.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["version"] = 999
    path.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(PluginError) as caught:
        await build(tmp_path, workspace)
    assert "格式版本" in str(caught.value.__cause__)
