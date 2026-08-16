"""沙箱接縫（`ctx.sandbox`）。

**這批測試大半是真的 spawn 行程**，因為沙箱唯一有意義的斷言是「那件事真的做不到」。
只驗規則字串長得對不對，等於在測我有沒有把字打錯——而實測第一版規則寫「對」了，
結果連 `/bin/echo` 都 SIGABRT。

macOS 以外的平台會 skip 真跑的部分；規則組法是純函數，到哪裡都測得起來。
"""

import sys
from pathlib import Path

import pytest

from harness_core.app.compose import compose
from harness_core.app.config import AppConfig
from harness_core.seams.sandbox import bubblewrap, seatbelt
from harness_core.seams.sandbox.types import (
    Confinement,
    Sandbox,
    SandboxError,
    home_secrets,
)

mac = pytest.mark.skipif(not seatbelt.available(), reason="只有 macOS 有 sandbox-exec")


@pytest.fixture
def workspace(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "in.txt").write_text("裡面", encoding="utf-8")
    return ws


@pytest.fixture
def secret(tmp_path):
    """假裝是 state/ 裡的憑證保管庫。"""
    path = tmp_path / "state"
    path.mkdir()
    (path / "secrets.enc").write_text("sk-不該被看到", encoding="utf-8")
    return path


def confinement(workspace, secret=None, network=False) -> Confinement:
    return Confinement(
        writable=(workspace,),
        deny_read=(secret,) if secret else (),
        network=network,
    )


async def run(sandbox: Sandbox, command: str, limits: Confinement, cwd: Path):
    import asyncio

    argv = sandbox.wrap(command, limits)
    process = await asyncio.create_subprocess_exec(
        *argv,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        cwd=str(cwd),
    )
    out, err = await asyncio.wait_for(process.communicate(), timeout=30)
    return process.returncode, out.decode(), err.decode()


# ── 真的關得住嗎（macOS）────────────────────────────────────────────────


@mac
async def test_一般指令照跑(workspace):
    code, out, _ = await run(
        seatbelt.SeatbeltSandbox(), "echo hi && cat in.txt", confinement(workspace), workspace
    )

    assert code == 0 and "hi" in out and "裡面" in out


@mac
async def test_工作區可寫(workspace):
    code, _, err = await run(
        seatbelt.SeatbeltSandbox(), "echo 新的 > out.txt", confinement(workspace), workspace
    )

    assert code == 0, err
    assert (workspace / "out.txt").exists()


@mac
async def test_工作區外寫不了(workspace, tmp_path):
    """**這是沙箱存在的理由。** 工作區邊界只擋 `read`/`write` 工具，擋不住 `bash`。"""
    target = tmp_path / "外面.txt"

    code, _, err = await run(
        seatbelt.SeatbeltSandbox(),
        f"echo 壞的 > {target}",
        confinement(workspace),
        workspace,
    )

    assert code != 0 and "not permitted" in err.lower()
    assert not target.exists()


@mac
async def test_憑證位置讀不到(workspace, secret):
    """`state/` 裡有 sessions.db、保管庫與金鑰檔。工作區邊界對 `cat` 沒有用。"""
    code, out, err = await run(
        seatbelt.SeatbeltSandbox(),
        f"cat {secret / 'secrets.enc'}",
        confinement(workspace, secret),
        workspace,
    )

    assert code != 0 and "sk-" not in out
    assert "not permitted" in err.lower()


@mac
async def test_沒擋的話本來讀得到(workspace, secret):
    """對照組：證明上一個測試擋到的是沙箱，不是檔案不存在之類的意外。"""
    code, out, _ = await run(
        seatbelt.SeatbeltSandbox(),
        f"cat {secret / 'secrets.enc'}",
        confinement(workspace),  # 沒有 deny_read
        workspace,
    )

    assert code == 0 and "sk-" in out


@mac
async def test_預設連不出去(workspace):
    """`pip install` 會失敗，那是刻意的。要開就明確開。"""
    code, _, _ = await run(
        seatbelt.SeatbeltSandbox(),
        "curl -s -m 5 -o /dev/null https://example.com",
        confinement(workspace),
        workspace,
    )

    assert code != 0


@mac
async def test_自我測試會過(workspace):
    await seatbelt.SeatbeltSandbox().self_test(confinement(workspace))


@mac
async def test_規則壞掉時自我測試大聲失敗(workspace):
    """⚠️ **這一條是整個設計的保險絲。**

    規則寫錯時 macOS 讓行程直接 SIGABRT——每個 `bash` 都神秘地失敗，而錯誤訊息不會
    提到沙箱。所以掛載時就要試一次。
    """

    class Broken(seatbelt.SeatbeltSandbox):
        def wrap(self, command, confinement):
            return (seatbelt.SANDBOX_EXEC, "-p", "(version 1) (這不是合法規則", "/bin/sh", "-c", command)

    with pytest.raises(SandboxError, match="自我測試|起不來"):
        await Broken().self_test(confinement(workspace))


# ── 規則怎麼組（純函數，哪個平台都測得起來）────────────────────────────


def test_規則先全開再關(tmp_path):
    """反過來（先全關再開）連 /bin/echo 都跑不起來——任何程式都要讀 dyld 快取。"""
    text = seatbelt.profile(confinement(tmp_path))

    assert text.index("(allow default)") < text.index("(deny file-write*)")


def test_工作區與暫存目錄可寫(tmp_path):
    import tempfile

    text = seatbelt.profile(confinement(tmp_path))

    assert str(Path(tempfile.gettempdir()).resolve()) in text
    assert "/dev/null" in text


def test_路徑會被正規化(tmp_path):
    """⚠️ macOS 的 /tmp 是連結，而規則比對的是解析後的路徑——寫 /tmp 的規則對
    /private/tmp 的存取不生效，症狀是「規則明明寫了卻還是被擋」。"""
    limits = Confinement(writable=(Path("/tmp"),)).resolved()

    assert str(limits.writable[0]) == "/private/tmp"


def test_引號會跳脫():
    """沒跳脫的話規則會被截斷，然後沙箱**安靜地變寬鬆**。"""
    text = seatbelt.profile(Confinement(deny_read=(Path('/tmp/a"b'),)))

    assert '\\"' in text


def test_開了網路就不會有_deny(tmp_path):
    assert "(deny network*)" not in seatbelt.profile(confinement(tmp_path, network=True))
    assert "(deny network*)" in seatbelt.profile(confinement(tmp_path))


def test_bwrap_的參數(tmp_path):
    """Linux 那支沒有真機驗過，但參數組法測得起來。"""
    args = bubblewrap.arguments(confinement(tmp_path))

    assert "--ro-bind" in args and "--unshare-net" in args
    assert "--die-with-parent" in args  # 少了它，被取消的 turn 會留下孤兒
    assert args[-1] == "-c"


def test_bwrap_用空目錄蓋掉憑證位置(tmp_path, secret):
    """`--tmpfs` 比 deny 乾淨：agent 看到的是空目錄，不會知道那裡本來有東西。"""
    args = bubblewrap.arguments(confinement(tmp_path, secret))

    assert "--tmpfs" in args and str(secret) in args


def test_家目錄的憑證位置有列到():
    names = {p.name for p in home_secrets(Path("/home/someone"))}

    assert {".ssh", ".aws", ".netrc"} <= names


# ── 組裝 ────────────────────────────────────────────────────────────────


async def build(tmp_path, **kw):
    ws = tmp_path / "ws"
    ws.mkdir(exist_ok=True)
    return await compose(
        AppConfig(
            workspace=ws,
            provider="replay",
            model="m",
            routes={},
            persistence=False,
            outbox=False,
            compaction=False,
            web=False,
            state_dir=tmp_path / "state",
            **kw,
        )
    )


async def test_預設會掛沙箱(tmp_path):
    ctx = await build(tmp_path)
    try:
        # macOS / Linux 有實作；其他平台是 None，那時 auto 只會警告。
        expected = seatbelt.available() or bubblewrap.available()
        assert ctx.has("sandbox") is expected
    finally:
        await ctx.dispose()


async def test_可以關掉(tmp_path):
    ctx = await build(tmp_path, sandbox="off")
    try:
        assert not ctx.has("sandbox")
    finally:
        await ctx.dispose()


async def test_required_但沒有實作就啟動失敗(tmp_path, monkeypatch):
    """⚠️ 「以為有沙箱其實沒有」比「知道沒有」危險得多。"""
    monkeypatch.setattr(seatbelt, "available", lambda: False)
    monkeypatch.setattr(bubblewrap, "available", lambda: False)

    with pytest.raises(SandboxError, match="required|要求沙箱"):
        await build(tmp_path, sandbox="required")


async def test_模式打錯要大聲失敗(tmp_path):
    with pytest.raises(ValueError, match="off / auto / required"):
        await build(tmp_path, sandbox="yes")


@pytest.mark.skipif(sys.platform != "darwin", reason="要有沙箱才驗得到端到端")
async def test_bash_工具真的被關起來(tmp_path):
    """端到端：從 `ctx.shell` 打進去，而不是直接叫 provider。"""
    ctx = await build(tmp_path)
    try:
        result = await ctx.shell.run(
            f"echo 壞的 > {tmp_path / '外面.txt'}", timeout_seconds=20
        )
        assert result.exit_code != 0
        assert not (tmp_path / "外面.txt").exists()

        ok = await ctx.shell.run("echo 好的 > 裡面.txt && cat 裡面.txt", timeout_seconds=20)
        assert ok.exit_code == 0 and "好的" in ok.stdout
    finally:
        await ctx.dispose()
