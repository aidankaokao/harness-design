"""技能的命令列入口：安裝、列出、移除。

用法（在 `develop/` 裡）::

    .venv/bin/python -m harness_core.app.skills --state-dir state list
    .venv/bin/python -m harness_core.app.skills --state-dir state install \\
        obra/superpowers brainstorming
    .venv/bin/python -m harness_core.app.skills --state-dir state install \\
        anthropics/skills skill-creator --path skills
    .venv/bin/python -m harness_core.app.skills --state-dir state remove brainstorming

安裝就是「下載一個目錄、驗證它、放進 `<state-dir>/skills/`」。裝完到設定頁按重新掃描
（或重開後端）就看得到，但**還是關著的**——打開永遠是一個明確的人類動作。

## ⚠️ 為什麼安裝完會印一堆警告

技能是**別人寫的、會進 system prompt 的文字**。裝它跟 `pip install` 一樣是一個信任
決定，只是後果不一樣：套件會執行程式碼，技能會對你的模型下指令。所以這個指令會盡量
把「你正在信任什麼」講清楚：授權是什麼、有沒有帶你 agent 拿不到的檔案、正文多長。

**它不會自動啟用任何東西。**
"""

from __future__ import annotations

import argparse
import asyncio
import io
import shutil
import sys
import tarfile
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from ..seams.skill.filesystem import FileSkillProvider, FileSkillsConfig
from ..seams.skill.types import SkillError, is_skill_name

DIM, BOLD, RESET = "\033[2m", "\033[1m", "\033[0m"

SKILLS_DIR = "skills"
TARBALL = "https://codeload.github.com/{repo}/tar.gz/refs/heads/{branch}"
MAX_DOWNLOAD_BYTES = 64 * 1024 * 1024
"""下載上限。沒有上限的話，一個打錯的倉庫名可以把磁碟塞爆。"""

LICENSE_FILES = ("LICENSE", "LICENSE.txt", "LICENSE.md", "COPYING", "NOTICE")


@dataclass(frozen=True, slots=True)
class Installed:
    """一次安裝的結果。"""

    name: str
    directory: Path
    files: int
    body_chars: int
    licenses: tuple[str, ...]
    resources: tuple[str, ...]


def install(
    repo: str,
    skill: str,
    target_root: Path,
    *,
    branch: str = "main",
    subpath: str = "skills",
    force: bool = False,
) -> Installed:
    """從 GitHub 抓一個技能目錄裝進來。

    :param repo: ``擁有者/倉庫``。
    :param skill: 要裝哪一個（倉庫裡的資料夾名）。
    :param target_root: 裝到哪（``<state-dir>/skills``）。
    :param branch: 分支。
    :param subpath: 技能在倉庫裡的哪個資料夾底下；``""`` 表示倉庫根目錄。
    :param force: 已經裝過就覆蓋。
    :returns: 裝了什麼。
    :raises SkillError: 下載失敗、找不到那個技能、SKILL.md 不合法，或已經裝過。
    """
    if not is_skill_name(skill):
        raise SkillError(f"'{skill}' 不是合法的技能名稱（小寫字母、數字、連字號）")
    destination = target_root / skill
    if destination.exists() and not force:
        raise SkillError(f"'{skill}' 已經裝過了（要蓋掉請加 --force）")

    prefix = f"{repo.split('/')[-1]}-{branch}/"
    inside = f"{prefix}{subpath.strip('/') + '/' if subpath.strip('/') else ''}{skill}/"

    archive = _download(TARBALL.format(repo=repo, branch=branch))
    # 解到一個**只有這一個技能**的暫存目錄，掃描時才不會混到已經裝好的那些。
    incoming = target_root / ".incoming"
    staging = incoming / skill
    shutil.rmtree(incoming, ignore_errors=True)
    try:
        if _extract(archive, inside, staging) == 0:
            raise SkillError(
                f"{repo}@{branch} 裡找不到 '{inside.rstrip('/')}'"
                "（技能不在 skills/ 底下的話用 --path 指定，根目錄用 --path ''）"
            )
        # **先驗再裝。** 裝進去才發現 frontmatter 壞掉的話，使用者會在設定頁看到一筆
        # 「讀不進來」，而不是在這裡看到一句說得清楚的錯誤。
        loaded = _verify(incoming, skill)

        shutil.rmtree(destination, ignore_errors=True)
        staging.rename(destination)
    finally:
        shutil.rmtree(incoming, ignore_errors=True)

    files = sorted(p.name for p in destination.iterdir())
    return Installed(
        name=loaded.name,
        directory=destination,
        files=len(files),
        body_chars=len(loaded.body),
        licenses=tuple(f for f in files if f in LICENSE_FILES),
        resources=tuple(f for f in files if f != "SKILL.md" and f not in LICENSE_FILES),
    )


def _verify(incoming: Path, folder: str):
    """用**正式的載入器**驗剛下載的東西，而不是自己再寫一套檢查。

    自己寫第二套的話，兩套的判斷遲早會分岔——安裝說「沒問題」而設定頁說「讀不進來」，
    那時候誰對誰錯沒有人說得清。

    :raises SkillError: 讀不進來，或 SKILL.md 的 name 跟資料夾名不一樣。
    """
    provider = FileSkillProvider(FileSkillsConfig(root=incoming, source="user"))
    found, problems = asyncio.run(provider.discover())
    if problems:
        raise SkillError(f"{problems[0].path}：{problems[0].reason}")
    if not found:
        raise SkillError(f"下載到的 '{folder}' 目錄裡沒有 SKILL.md")
    loaded = found[0]
    if loaded.name != folder:
        # 目錄名與 name 不同在來源端是合法的，但裝進來之後兩個名字都會被看到，
        # 分岔只會製造「我裝的到底是哪一個」的困惑。
        raise SkillError(
            f"SKILL.md 裡的 name 是 '{loaded.name}'，跟資料夾 '{folder}' 不一樣；"
            f"請改用 `install {{repo}} {loaded.name}` 安裝。"
        )
    return loaded


def _download(url: str) -> bytes:
    try:
        with urllib.request.urlopen(url, timeout=60) as response:
            data = response.read(MAX_DOWNLOAD_BYTES + 1)
    except urllib.error.HTTPError as exc:
        raise SkillError(f"下載失敗（HTTP {exc.code}）：{url}") from exc
    except OSError as exc:
        raise SkillError(f"下載失敗：{exc}") from exc
    if len(data) > MAX_DOWNLOAD_BYTES:
        raise SkillError(f"壓縮檔超過 {MAX_DOWNLOAD_BYTES // 1024 // 1024} MB，拒絕解開")
    return data


def _extract(archive: bytes, inside: str, staging: Path) -> int:
    """只把 ``inside`` 底下的檔案解出來。

    ⚠️ **逐一檢查路徑**。tar 檔可以包含 ``../`` 或絕對路徑，解壓縮時就寫到目錄外面去
    ——這是 tarball 最經典的攻擊面，而我們解的是網路上下載的東西。
    """
    staging.mkdir(parents=True, exist_ok=True)
    root = staging.resolve()
    count = 0
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
        for member in tar:
            if not member.name.startswith(inside):
                continue
            if not (member.isfile() or member.isdir()):
                continue  # symlink / device / hardlink 一律不要
            relative = member.name[len(inside) :]
            if not relative:
                continue
            target = (staging / relative).resolve()
            if root != target and root not in target.parents:
                raise SkillError(f"壓縮檔裡有逃出目錄的路徑：{member.name}")
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            extracted = tar.extractfile(member)
            if extracted is None:
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(extracted.read())
            count += 1
    return count


# ── CLI ─────────────────────────────────────────────────────────────────


def main(argv: list[str] | None = None) -> int:
    """跑一個技能子命令。

    :param argv: 命令列參數；省略則用 ``sys.argv``。
    :returns: 行程的離開碼。
    """
    args = _parse(argv)
    root = Path(args.state_dir or Path.home() / ".harness" / "state") / SKILLS_DIR

    try:
        if args.command == "list":
            return _list(root)
        if args.command == "remove":
            return _remove(root, args.name)
        return _install(root, args)
    except SkillError as exc:
        print(f"{BOLD}✗{RESET} {exc}", file=sys.stderr)
        return 2


def _list(root: Path) -> int:
    if not root.is_dir() or not any(root.iterdir()):
        print(f"{root} 裡沒有安裝任何技能。")
        return 0
    found, problems = asyncio.run(
        FileSkillProvider(FileSkillsConfig(root=root, source="user")).discover()
    )
    for skill in found:
        print(f"{skill.name:<32} {skill.description[:60]}")
    for problem in problems:
        print(f"{BOLD}✗{RESET} {problem.path}：{problem.reason}", file=sys.stderr)
    return 0


def _remove(root: Path, name: str) -> int:
    target = root / name
    if not target.is_dir():
        raise SkillError(f"沒有安裝 '{name}'")
    shutil.rmtree(target)
    print(f"已移除 {name}")
    # 設定裡的啟用狀態刻意**不動**：重裝同一個技能時使用者不必再打開一次。
    # 它指向一個不存在的技能是無害的——註冊表只認掃得到的東西。
    return 0


def _install(root: Path, args) -> int:
    root.mkdir(parents=True, exist_ok=True)
    result = install(
        args.repo,
        args.skill,
        root,
        branch=args.branch,
        subpath=args.path,
        force=args.force,
    )
    print(f"{BOLD}✓{RESET} 裝好了 {result.name} → {result.directory}")
    print(f"{DIM}  正文 {result.body_chars} 字，共 {result.files} 個檔案{RESET}")

    if result.licenses:
        print(f"{DIM}  授權檔：{', '.join(result.licenses)}{RESET}")
    else:
        # 沒有授權檔不擋安裝——自用不是散布。但要出貨就得先問清楚。
        print(f"  ⚠️ 這個目錄裡{BOLD}沒有授權檔{RESET}。自己用沒問題，要跟著產品出貨前請先確認授權。")
    if result.resources:
        print(
            f"  ⚠️ 它帶了 {len(result.resources)} 個隨附檔案"
            f"（{', '.join(result.resources[:4])}…）。"
            f"{BOLD}agent 目前讀不到它們{RESET}——正文若引用這些檔案，那部分會失效。"
        )
    print(f"\n{DIM}技能預設是關的。到設定頁 → 技能 → 重新掃描，再打開它。{RESET}")
    return 0


def _parse(argv: list[str] | None):
    parser = argparse.ArgumentParser(
        prog="harness-skills", description="安裝與管理技能"
    )
    parser.add_argument("--state-dir", help="狀態目錄（技能裝在它的 skills/ 底下）")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("list", help="列出裝了哪些")

    add = sub.add_parser("install", help="從 GitHub 安裝一個技能")
    add.add_argument("repo", help="擁有者/倉庫，例如 obra/superpowers")
    add.add_argument("skill", help="技能資料夾名，例如 brainstorming")
    add.add_argument("--branch", default="main")
    add.add_argument(
        "--path", default="skills", help="技能在倉庫裡的哪個資料夾底下（預設 skills）"
    )
    add.add_argument("--force", action="store_true", help="已經裝過就蓋掉")

    drop = sub.add_parser("remove", help="移除一個裝好的技能")
    drop.add_argument("name")

    args = parser.parse_args(argv)
    for field in ("repo", "skill", "branch", "path", "force", "name"):
        if not hasattr(args, field):
            setattr(args, field, None)
    return args


if __name__ == "__main__":
    sys.exit(main())
