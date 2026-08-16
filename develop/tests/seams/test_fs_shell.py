import pytest

from harness_core.core.context import Context
from harness_core.core.ids import CallId, SessionId
from harness_core.core.prompt import SystemPrompt
from harness_core.core.tools import ToolRegistry
from harness_core.core.tools.presentation import DiffResult, ReadResult, TerminalResult
from harness_core.core.tools.types import ToolCallRequest, ToolResultProjection
from harness_core.seams.fs.local import LocalFileSystem, fs_local_plugin
from harness_core.seams.fs.tool import fs_tools_plugin
from harness_core.seams.fs.types import FsError
from harness_core.seams.shell.local import LocalShell, shell_local_plugin
from harness_core.seams.shell.tool import shell_tools_plugin
from harness_core.seams.world import ExecutionWorld, WorldError, world_plugin


@pytest.fixture
def workspace(tmp_path):
    (tmp_path / "a.py").write_text("line1\nline2\nline3\n", encoding="utf-8")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "b.py").write_text("nested\n", encoding="utf-8")
    return tmp_path


async def build(workspace) -> Context:
    ctx = Context()
    ctx.use(SystemPrompt)
    ctx.use(ToolRegistry)
    ctx.use(world_plugin, {"workspace_root": workspace})
    ctx.use(fs_local_plugin)
    ctx.use(shell_local_plugin)
    ctx.use(fs_tools_plugin)
    ctx.use(shell_tools_plugin)
    await ctx.start()
    return ctx


async def call(ctx, name, args):
    return await ctx.tools.execute(
        ToolCallRequest(call_id=CallId("c1"), name=name, arguments=args)
    )


def present(ctx, name, args, result):
    """走跟重播完全一樣的路徑：只給呈現器持久的那部分。"""
    return ctx.tools.present_result(name, args, ToolResultProjection.of(result))


# ── ExecutionWorld：共享的世界 ─────────────────────────────────────────


def test_相對路徑以工作區為基準(workspace):
    world = ExecutionWorld(workspace_root=workspace)

    assert world.resolve("a.py") == (workspace / "a.py").resolve()


def test_逃出工作區的路徑被拒(workspace):
    world = ExecutionWorld(workspace_root=workspace)

    with pytest.raises(WorldError):
        world.resolve("../../../etc/passwd")


def test_symlink_也會被解析後才檢查(workspace, tmp_path_factory):
    outside = tmp_path_factory.mktemp("outside")
    (outside / "secret.txt").write_text("秘密", encoding="utf-8")
    (workspace / "link.txt").symlink_to(outside / "secret.txt")
    world = ExecutionWorld(workspace_root=workspace)

    # 一條指向外面的連結不能繞過整個限制
    with pytest.raises(WorldError):
        world.resolve("link.txt")


async def test_fs_與_shell_共用同一個世界(workspace):
    ctx = await build(workspace)

    # 它們根本沒有各自的 root 可以設定——「不一致」是不可表達的狀態
    assert ctx.fs._world is ctx.world
    assert ctx.shell._world is ctx.world


# ── fs provider ─────────────────────────────────────────────────────────


async def test_read_回傳視窗與總行數(workspace):
    fs = LocalFileSystem(ExecutionWorld(workspace_root=workspace))

    window = await fs.read("a.py", offset=2, limit=1)

    assert window.lines == ("line2",)
    assert (window.offset, window.total_lines, window.truncated) == (2, 3, True)


async def test_write_回傳寫入前的內容(workspace):
    fs = LocalFileSystem(ExecutionWorld(workspace_root=workspace))

    before = await fs.write("a.py", "新內容")

    # 呈現層需要它才畫得出正確的 diff，而且必須在寫入當下就取得
    assert before == "line1\nline2\nline3\n"


async def test_write_新檔案時回傳_none(workspace):
    fs = LocalFileSystem(ExecutionWorld(workspace_root=workspace))

    assert await fs.write("新的/深/檔案.txt", "內容") is None
    assert (workspace / "新的" / "深" / "檔案.txt").read_text(encoding="utf-8") == "內容"


async def test_讀不存在的檔案帶結構化錯誤(workspace):
    fs = LocalFileSystem(ExecutionWorld(workspace_root=workspace))

    with pytest.raises(FsError) as exc:
        await fs.read("nope.py")

    assert exc.value.code == "NOT_FOUND"


async def test_glob(workspace):
    fs = LocalFileSystem(ExecutionWorld(workspace_root=workspace))

    paths, truncated = await fs.glob("**/*.py")

    assert sorted(paths) == ["a.py", "sub/b.py"]
    assert truncated is False


# ── fs 工具（Consumer）──────────────────────────────────────────────────


async def test_read_工具帶行號(workspace):
    ctx = await build(workspace)

    result = await call(ctx, "read", {"path": "a.py"})

    assert result.is_error is False
    assert "line1" in result.content[0].text
    assert result.value["total_lines"] == 3


async def test_read_的呈現意圖是純函數(workspace):
    ctx = await build(workspace)
    result = await call(ctx, "read", {"path": "a.py"})

    view = present(ctx, "read", {"path": "a.py"}, result)

    assert isinstance(view, ReadResult)
    assert view.lang == "python"
    assert [line.number for line in view.lines] == [1, 2, 3]


async def test_write_把新內容存進_meta_供純呈現使用(workspace):
    ctx = await build(workspace)

    result = await call(ctx, "write", {"path": "new.txt", "content": "你好"})

    # 現場去讀檔的話，三個月後重播畫出來的會是「今天的內容」
    assert result.meta == {"new_text": "你好", "created": True}
    view = present(ctx, "write", {"path": "new.txt"}, result)
    assert isinstance(view, DiffResult)
    assert view.diffs[0].new_text == "你好"
    assert view.diffs[0].old_text is None  # 新建檔案


async def test_edit_取代唯一的一段(workspace):
    ctx = await build(workspace)

    result = await call(
        ctx, "edit", {"path": "a.py", "old_string": "line2", "new_string": "改過了"}
    )

    assert result.is_error is False
    assert (workspace / "a.py").read_text(encoding="utf-8").splitlines()[1] == "改過了"


async def test_edit_找不到就大聲失敗(workspace):
    ctx = await build(workspace)

    result = await call(
        ctx, "edit", {"path": "a.py", "old_string": "不存在", "new_string": "x"}
    )

    assert result.is_error and result.code == "NO_MATCH"


async def test_edit_有多處相符就拒絕(workspace):
    (workspace / "dup.txt").write_text("同一段\n同一段\n", encoding="utf-8")
    ctx = await build(workspace)

    result = await call(
        ctx, "edit", {"path": "dup.txt", "old_string": "同一段", "new_string": "x"}
    )

    # 模糊的取代會改到不該改的地方，要求呼叫端提供更多上下文
    assert result.is_error and result.code == "AMBIGUOUS"


async def test_工具層也擋住逃出工作區(workspace):
    ctx = await build(workspace)

    result = await call(ctx, "read", {"path": "../../../etc/passwd"})

    assert result.is_error and result.code == "OUTSIDE_WORKSPACE"


async def test_只讀的工具宣告可並行_會寫的沒有(workspace):
    ctx = await build(workspace)

    assert ctx.tools.execution_mode("read", {"path": "a.py"}) == "parallel"
    assert ctx.tools.execution_mode("list", {}) == "parallel"
    assert ctx.tools.execution_mode("write", {}) == "exclusive"
    assert ctx.tools.execution_mode("edit", {}) == "exclusive"
    assert ctx.tools.execution_mode("bash", {}) == "exclusive"


# ── shell ───────────────────────────────────────────────────────────────


async def test_bash_在工作區裡跑(workspace):
    ctx = await build(workspace)

    result = await call(ctx, "bash", {"command": "pwd"})

    assert result.is_error is False
    assert str(workspace.resolve()) in result.value["stdout"]


async def test_bash_擷取_exit_code_與_stderr(workspace):
    ctx = await build(workspace)

    result = await call(ctx, "bash", {"command": "echo 錯誤 >&2; exit 3"})

    assert result.value["exit_code"] == 3
    assert "錯誤" in result.value["stderr"]


async def test_bash_的呈現意圖是終端卡片(workspace):
    ctx = await build(workspace)
    result = await call(ctx, "bash", {"command": "echo hi"})

    view = present(ctx, "bash", {"command": "echo hi"}, result)

    assert isinstance(view, TerminalResult)
    assert view.exit_code == 0
    # 裡面沒有 HTML、顏色、字體——CLI 與網頁各自決定怎麼畫
    assert view.title == "echo hi"


async def test_bash_逾時(workspace):
    shell = LocalShell(ExecutionWorld(workspace_root=workspace))

    result = await shell.run("sleep 5", timeout_seconds=0.05)

    assert result.timed_out and result.exit_code is None


async def test_bash_輸出過長會截斷並標記(workspace):
    shell = LocalShell(ExecutionWorld(workspace_root=workspace), max_output_bytes=50)

    result = await shell.run("head -c 5000 /dev/zero | tr '\\0' 'x'", timeout_seconds=10)

    # UI 才不會把不完整的輸出呈現成完整的
    assert result.truncated
    assert len(result.stdout) < 200


async def test_edit_不會改掉檔案的結尾換行(workspace):
    ctx = await build(workspace)
    assert (workspace / "a.py").read_text(encoding="utf-8").endswith("\n")

    await call(ctx, "edit", {"path": "a.py", "old_string": "line2", "new_string": "改過"})

    # 行視窗的 splitlines() 會吃掉結尾換行——改檔案必須走 read_text
    assert (workspace / "a.py").read_text(encoding="utf-8") == "line1\n改過\nline3\n"


async def test_read_text_一個位元組都不改(workspace):
    fs = LocalFileSystem(ExecutionWorld(workspace_root=workspace))

    assert await fs.read_text("a.py") == "line1\nline2\nline3\n"


# ── 憑證不外洩 ──────────────────────────────────────────────────────────


async def test_子行程看不到名字像憑證的環境變數(workspace, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-super-secret-value")
    monkeypatch.setenv("MY_TOKEN", "tok-123456789012")
    monkeypatch.setenv("HARMLESS_VAR", "ok")
    shell = LocalShell(ExecutionWorld(workspace_root=workspace))

    result = await shell.run("env", timeout_seconds=10)

    # 模型跑一次 env 就能把 key 讀進 tool result → session log → 之後每次請求
    assert "sk-super-secret-value" not in result.stdout
    assert "tok-123456789012" not in result.stdout
    assert "HARMLESS_VAR=ok" in result.stdout


async def test_可以額外指定要藏的變數名(workspace, monkeypatch):
    monkeypatch.setenv("WEIRD_NAME", "value-that-is-long-enough")
    shell = LocalShell(
        ExecutionWorld(workspace_root=workspace), hidden_env=["WEIRD_NAME"]
    )

    result = await shell.run("env", timeout_seconds=10)

    assert "value-that-is-long-enough" not in result.stdout


# ── 核可 ────────────────────────────────────────────────────────────────


class _FakeAgent:
    """只提供 ``session`` 的最小 agent——授權推導只需要這一個屬性。"""

    def __init__(self, id: str = "s1") -> None:
        from harness_core.core.session import Session, SessionHeader

        self.id = SessionId(id)
        self.session = Session(SessionHeader(id=SessionId(id)))


def _exec_for(name: str, agent=None):
    from harness_core.core.tools.types import ToolExecution

    return ToolExecution(
        call_id=CallId("c1"),
        name=name,
        arguments={},
        root_call_id=CallId("c1"),
        agent=agent,
    )


async def test_always_只放行那一個工具():
    from harness_core.seams.approval.cli import CliApproval

    agent = _FakeAgent()
    answers = iter(["a"])
    approval = CliApproval()
    approval._ask = lambda _prompt: next(answers)

    assert await approval.request(_exec_for("bash", agent), None) is True
    # 同一個工具不再問（answers 已經用完，再問就會 StopIteration）
    assert await approval.request(_exec_for("bash", agent), None) is True

    # **別的工具仍然要問**——「always」的範圍是明確的，不是全面放行
    answers2 = iter(["n"])
    approval._ask = lambda _prompt: next(answers2)
    assert await approval.request(_exec_for("write", agent), None) is False


async def test_always_的範圍是一個_session_不是整個_provider():
    """CLI 只有一個 session 所以看不出差別，但**授權是從 log 推導的**，換一個
    session 就沒有——這條規則才是網頁版多 session 不會互相污染的原因。"""
    from harness_core.seams.approval.cli import CliApproval

    approval = CliApproval()
    a, b = _FakeAgent("s1"), _FakeAgent("s2")

    approval._ask = lambda _prompt: "a"
    assert await approval.request(_exec_for("bash", a), None) is True

    approval._ask = lambda _prompt: "n"
    assert await approval.request(_exec_for("bash", b), None) is False


async def test_always_進了_session_log():
    """一次點擊改變了後面每一次呼叫的處理方式，log 裡必須看得到。"""
    from harness_core.seams.approval.cli import CliApproval
    from harness_core.seams.approval.types import ALWAYS_EVENT

    agent = _FakeAgent()
    approval = CliApproval()
    approval._ask = lambda _prompt: "a"

    await approval.request(_exec_for("bash", agent), None)
    await approval.request(_exec_for("bash", agent), None)

    granted = [e for e in agent.session.events if e.type == ALWAYS_EVENT]
    assert [e.data["tool"] for e in granted] == ["bash"]  # 不重複記
    assert granted[0].data["call_id"] == "c1"
    # 授權不是模型看得到的訊息
    assert not any(m for m in agent.session.derive_messages() if "bash" in str(m))


async def test_沒有_session_可以記錄時不能默默放行():
    """fail loud：默默降級成「只放行這次」會讓使用者以為自己已經授權了。"""
    from harness_core.seams.approval.cli import CliApproval

    approval = CliApproval()
    approval._ask = lambda _prompt: "a"

    with pytest.raises(ValueError, match="無法記住授權"):
        await approval.request(_exec_for("bash", None), None)


async def test_沒有互動終端時視為拒絕():
    from harness_core.seams.approval.cli import CliApproval
    from harness_core.core.tools.types import ToolExecution

    approval = CliApproval()

    def no_tty(_prompt):
        raise EOFError

    approval._ask = lambda p: CliApproval._ask(approval, p)
    import builtins

    original = builtins.input
    builtins.input = lambda *a: (_ for _ in ()).throw(EOFError)
    try:
        result = await approval.request(
            ToolExecution(
                call_id=CallId("c1"), name="bash", arguments={}, root_call_id=CallId("c1")
            ),
            None,
        )
    finally:
        builtins.input = original

    # fail closed
    assert result is False
