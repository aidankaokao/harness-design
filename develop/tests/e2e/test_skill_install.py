"""安裝技能：下載、驗證、放進 state/skills/。

**不打網路。** 壓縮檔在記憶體裡組出來——要驗的是解壓縮與驗證的邏輯，不是 GitHub 通不通。

這批的重心是 `_extract`：我們解的是**網路上下載的壓縮檔**，而 tar 可以夾帶 `../` 或
絕對路徑，解壓縮時就寫到目錄外面去。那是 tarball 最經典的攻擊面。
"""

import io
import tarfile

import pytest

from harness_core.app import skills as cli
from harness_core.seams.skill.types import SkillError

SKILL_MD = "---\nname: {name}\ndescription: 做某件事時使用\n---\n\n# 標題\n正文\n"


def tarball(entries: dict[str, str]) -> bytes:
    """把 ``{路徑: 內容}`` 打包成 .tar.gz。"""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        for path, text in entries.items():
            data = text.encode("utf-8")
            info = tarfile.TarInfo(path)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def repo_tarball(name: str = "good", **extra: str) -> bytes:
    entries = {
        f"superpowers-main/skills/{name}/SKILL.md": SKILL_MD.format(name=name),
        "superpowers-main/skills/other/SKILL.md": SKILL_MD.format(name="other"),
        "superpowers-main/README.md": "不該被解出來",
    }
    entries.update({f"superpowers-main/skills/{name}/{k}": v for k, v in extra.items()})
    return tarball(entries)


@pytest.fixture
def root(tmp_path):
    target = tmp_path / "skills"
    target.mkdir()
    return target


def install(monkeypatch, root, archive: bytes, name="good", **kw):
    monkeypatch.setattr(cli, "_download", lambda _url: archive)
    return cli.install("obra/superpowers", name, root, **kw)


# ── 正常路徑 ────────────────────────────────────────────────────────────


def test_只解出指定的那一個技能(monkeypatch, root):
    result = install(monkeypatch, root, repo_tarball())

    assert result.name == "good"
    assert (root / "good" / "SKILL.md").exists()
    assert not (root / "other").exists()
    assert not (root / "README.md").exists()


def test_裝完不留暫存目錄(monkeypatch, root):
    install(monkeypatch, root, repo_tarball())

    assert [p.name for p in root.iterdir()] == ["good"]


def test_授權與隨附檔案分開報(monkeypatch, root):
    """授權檔是給人看的，隨附檔案是 agent 拿不到的——兩個警告的意思完全不同。"""
    archive = repo_tarball(**{"LICENSE": "MIT", "scripts/run.py": "print(1)"})

    result = install(monkeypatch, root, archive)

    assert result.licenses == ("LICENSE",)
    assert "scripts" in result.resources
    assert "LICENSE" not in result.resources


# ── 壓縮檔的攻擊面 ──────────────────────────────────────────────────────


def test_逃出目錄的路徑被擋掉(monkeypatch, root):
    """tar 可以夾帶 ../，解壓縮時就寫到目錄外面去。"""
    archive = tarball(
        {
            "superpowers-main/skills/good/SKILL.md": SKILL_MD.format(name="good"),
            "superpowers-main/skills/good/../../../../etc/戳到了": "x",
        }
    )

    with pytest.raises(SkillError, match="逃出目錄"):
        install(monkeypatch, root, archive)

    assert not (root.parent.parent / "etc").exists()


def test_symlink_一律不解(monkeypatch, root):
    """symlink 指到 /etc/passwd 的話，之後任何讀取都會跟著走出去。"""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        data = SKILL_MD.format(name="good").encode("utf-8")
        info = tarfile.TarInfo("superpowers-main/skills/good/SKILL.md")
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
        link = tarfile.TarInfo("superpowers-main/skills/good/passwd")
        link.type = tarfile.SYMTYPE
        link.linkname = "/etc/passwd"
        tar.addfile(link)

    install(monkeypatch, root, buffer.getvalue())

    assert not (root / "good" / "passwd").exists()


def test_太大的壓縮檔直接拒絕(monkeypatch, root):
    monkeypatch.setattr(cli, "MAX_DOWNLOAD_BYTES", 10)
    monkeypatch.setattr(
        cli.urllib.request, "urlopen", lambda *a, **k: _FakeResponse(b"x" * 100)
    )

    with pytest.raises(SkillError, match="MB"):
        cli.install("obra/superpowers", "good", root)


# ── 驗證 ────────────────────────────────────────────────────────────────


def test_壞掉的_SKILL_在裝進去之前就擋下(monkeypatch, root):
    """裝進去才發現的話，使用者會在設定頁看到一筆「讀不進來」，
    而不是在這裡看到一句說得清楚的錯誤。"""
    archive = tarball({"superpowers-main/skills/good/SKILL.md": "沒有 frontmatter\n"})

    with pytest.raises(SkillError, match="frontmatter"):
        install(monkeypatch, root, archive)

    assert not (root / "good").exists()  # 什麼都沒留下


def test_name_跟資料夾不一樣就擋下(monkeypatch, root):
    """裝進來之後兩個名字都會被看到，分岔只會製造「我裝的到底是哪一個」的困惑。"""
    archive = tarball(
        {"superpowers-main/skills/good/SKILL.md": SKILL_MD.format(name="actually-other")}
    )

    with pytest.raises(SkillError, match="actually-other"):
        install(monkeypatch, root, archive)


def test_找不到那個技能時說得清楚(monkeypatch, root):
    with pytest.raises(SkillError, match="--path"):
        install(monkeypatch, root, repo_tarball(), name="不在裡面的" and "missing-one")


def test_不合法的名稱直接拒絕(monkeypatch, root):
    with pytest.raises(SkillError, match="合法"):
        install(monkeypatch, root, repo_tarball(), name="Bad_Name")


def test_裝過了要加_force(monkeypatch, root):
    install(monkeypatch, root, repo_tarball())

    with pytest.raises(SkillError, match="force"):
        install(monkeypatch, root, repo_tarball())

    result = install(monkeypatch, root, repo_tarball(), force=True)
    assert result.name == "good"


# ── 內建的那兩份外來技能 ────────────────────────────────────────────────


async def test_內建的_superpowers_技能讀得進來():
    """收進來的第三方技能要跟自己寫的一樣通過同一個載入器。"""
    from pathlib import Path

    from harness_core.app.compose import BUILTIN_SKILLS
    from harness_core.seams.skill.filesystem import FileSkillProvider, FileSkillsConfig

    found, problems = await FileSkillProvider(
        FileSkillsConfig(root=Path(BUILTIN_SKILLS), source="builtin")
    ).discover()

    assert problems == ()
    names = {s.name for s in found}
    assert {"systematic-debugging", "verification-before-completion"} <= names


async def test_內建技能的授權檔不算隨附檔案():
    """授權檔是給人看的。把它們算進去的話，每一份好好標了授權的技能都會被標成
    「有隨附檔案」——那個警告是給「帶了腳本但 agent 拿不到」用的。"""
    from harness_core.seams.skill.registry import NOT_RESOURCES

    assert {"LICENSE", "NOTICE.md"} <= NOT_RESOURCES


async def test_內建技能沒有指向拿不到的檔案的引用():
    """原版 systematic-debugging 用相對路徑引用同目錄的三份技術文件，
    而我們的 agent 讀不到那些——所以收進來時併成了附錄。"""
    from pathlib import Path

    from harness_core.app.compose import BUILTIN_SKILLS

    body = (Path(BUILTIN_SKILLS) / "systematic-debugging" / "SKILL.md").read_text(
        encoding="utf-8"
    )

    assert "root-cause-tracing.md" not in body
    assert "# Appendix A" in body


class _FakeResponse:
    def __init__(self, data: bytes) -> None:
        self._data = data

    def read(self, size: int) -> bytes:
        return self._data[:size]

    def __enter__(self):
        return self

    def __exit__(self, *_exc) -> None:
        return None
