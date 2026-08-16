"""LLM 評審：把「答得對不對」變成一個數字。

**重心在「不要假裝在量正確率」**：沒有人寫的判準時，評審只會很有說服力地說「這個回答
結構清晰」。所以這批測試大半在驗**它什麼時候拒絕給答案**。
"""

import json

import pytest

from harness_core.core.context import Context
from harness_core.core.conversation import FinishChunk, TextDelta
from harness_core.eval.judge import Judge, JudgeError, load_rubrics, rubrics_for
from harness_core.eval.repeat import render, summarize
from harness_core.seams.llm import LlmRegistry
from harness_core.seams.llm.replay import ReplayAdapter


def reply(text: str) -> list:
    return [TextDelta(text=text), FinishChunk(reason="stop")]


async def judging(*replies: str) -> Judge:
    ctx = Context()
    ctx.use(LlmRegistry)
    await ctx.start()
    ctx.llm.register("replay", ReplayAdapter([reply(r) for r in replies]))
    return Judge(ctx, provider="replay", model="m")


# ── 評分 ────────────────────────────────────────────────────────────────


async def test_通過與不通過():
    judge = await judging(
        json.dumps({"passed": True, "missing": [], "reason": "數字對，母數也附了"})
    )

    verdict = await judge.grade("不良率多少", "4.37%（405/9266）", "要 4.37% 與母數")

    assert verdict.passed and "母數" in verdict.reason


async def test_沒滿足的要點要列出來():
    """修東西的人真正要看的是這一欄，不是通過與否。"""
    judge = await judging(
        json.dumps({"passed": False, "missing": ["沒有附母數"], "reason": "少了分母"})
    )

    verdict = await judge.grade("不良率多少", "4.37%", "要 4.37% 與母數")

    assert not verdict.passed and verdict.missing == ("沒有附母數",)


async def test_講不出理由的通過不算數():
    """評審講不出理由的通過，跟沒評一樣。"""
    judge = await judging(json.dumps({"passed": True, "reason": ""}))

    with pytest.raises(JudgeError, match="理由"):
        await judge.grade("問題", "回答", "判準")


async def test_讀不懂就大聲失敗():
    """⚠️ **不要退回關鍵字猜測**——猜錯的方向永遠是把不通過猜成通過。"""
    judge = await judging("嗯，我覺得這個回答還不錯，應該算通過吧。")

    with pytest.raises(JudgeError, match="不是 JSON"):
        await judge.grade("問題", "回答", "判準")


async def test_包在程式碼區塊裡也讀得懂():
    """唯一允許的容錯：```json 圍欄不影響語意，而模型很愛加。"""
    judge = await judging('```json\n{"passed": true, "reason": "對"}\n```')

    assert (await judge.grade("問題", "回答", "判準")).passed


async def test_沒有路由就明說():
    ctx = Context()
    ctx.use(LlmRegistry)
    await ctx.start()

    with pytest.raises(JudgeError, match="路由"):
        await Judge(ctx).grade("問題", "回答", "判準")


# ── 並排比較（沒有判準的時候）──────────────────────────────────────────


async def test_並排比較只回好壞不回對錯():
    """沒有判準就不要假裝在量正確率：兩個都答錯時，並排比較會回 same。"""
    judge = await judging(json.dumps({"verdict": "same", "reason": "兩個都沒回答問題"}))

    verdict, reason = await judge.compare("問題", "舊", "新")

    assert verdict == "same" and "都沒回答" in reason


async def test_看不懂的判定要拒絕():
    judge = await judging(json.dumps({"verdict": "大概比較好", "reason": "..."}))

    with pytest.raises(JudgeError, match="看不懂"):
        await judge.compare("問題", "舊", "新")


# ── 判準檔 ──────────────────────────────────────────────────────────────


def rubric_file(tmp_path, payload):
    path = tmp_path / "rubric.json"
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


def test_讀得到判準(tmp_path):
    path = rubric_file(tmp_path, [{"turn": 1, "expect": "要有 4.37%"}])

    assert load_rubrics(path) == {1: "要有 4.37%"}


def test_同一個_turn_寫兩次要大聲失敗(tmp_path):
    """靜默取後面那筆的話，前面那條判準會安靜地不生效。"""
    path = rubric_file(tmp_path, [{"turn": 1, "expect": "甲"}, {"turn": 1, "expect": "乙"}])

    with pytest.raises(JudgeError, match="兩次"):
        load_rubrics(path)


def test_空判準不算判準(tmp_path):
    path = rubric_file(tmp_path, [{"turn": 1, "expect": "   "}])

    with pytest.raises(JudgeError, match="空"):
        load_rubrics(path)


def test_判準指到不存在的_turn_要拒絕():
    """症狀會是「有幾題永遠沒被評到」，安靜到不會有人發現。"""
    with pytest.raises(JudgeError, match="不存在"):
        rubrics_for({1: "甲", 5: "乙"}, [1, 2])


def test_檔案不見了要說清楚(tmp_path):
    with pytest.raises(JudgeError, match="讀不到"):
        load_rubrics(tmp_path / "沒有這個.json")


# ── 統計 ────────────────────────────────────────────────────────────────


class _Verdict:
    def __init__(self, passed, missing=(), reason="因為"):
        self.passed, self.missing, self.reason = passed, missing, reason


class _Diff:
    def __init__(self, index=1):
        self.index, self.prompt, self.verdict = index, "不良率多少", "same"
        self.produced_calls = ("data_query({})",)
        self.produced_reply, self.similarity = "答案", 1.0
        self.changed = False


class _Comparison:
    def __init__(self):
        self.turns = (_Diff(),)
        self.replay = type("R", (), {"misses": [], "diverged": False})()
        self.produced = type("T", (), {"turns": (type("X", (), {"calls": ()})(),)})()
        self.clean = True


def test_答對率跟一致率是兩件事():
    """五次都跟原始一致，但**原始本來就是錯的**——一致率 100%、答對率 0%。"""
    comparisons = [_Comparison() for _ in range(3)]
    verdicts = [{1: _Verdict(False, ("數字算錯",))} for _ in range(3)]

    report = summarize(comparisons, runs=3, verdicts=verdicts)
    text = render(report)

    assert report.clean_rate == 1.0
    assert report.passed_runs == 0
    assert "判準通過（每個 turn 都過）：0/3" in text
    assert "數字算錯" in text


def test_評審出錯不算成不通過():
    """評審掛掉不等於回答錯了。混在一起，一次 API 逾時會看起來像模型退步。"""
    report = summarize(
        [_Comparison()],
        runs=1,
        verdicts=[{1: _Verdict(True)}],
        judge_errors=("turn 1：評審回了空的",),
    )

    assert report.passed_runs == 1
    assert "評審自己出錯 1 次（不計入通過率）" in render(report)


# ── CLI 的單跑路徑 ──────────────────────────────────────────────────────


async def test_單跑也評得到而且以評審為準(tmp_path):
    """⚠️ 這條路徑跟 `--repeat` 是分開寫的，所以要分開測。

    離開碼**以評審為準**：一致率只講「跟當初一不一樣」，而當初可能就是錯的
    （實測的基準自己算錯了）。
    """
    from harness_core.eval.__main__ import _judge_once

    class Args:
        judge = True
        rubric = str(rubric_file(tmp_path, [{"turn": 1, "expect": "要有 4.37%"}]))
        judge_model = "m"
        judge_provider = "replay"

    ctx = Context()
    ctx.use(LlmRegistry)
    await ctx.start()
    ctx.llm.register(
        "replay",
        ReplayAdapter([reply(json.dumps({"passed": False, "missing": ["算錯了"], "reason": "數字不對"}))]),
    )

    source = type("S", (), {"turns": (type("T", (), {"index": 1})(),)})()
    passed = await _judge_once(ctx, Args(), source, _Comparison())

    assert passed is False


async def test_沒開評審時回_None(tmp_path):
    """`None` 跟 `False` 要分得開——沒評不等於沒過。"""
    from harness_core.eval.__main__ import _judge_once

    class Args:
        judge = False
        rubric = None
        judge_model = None
        judge_provider = None

    ctx = Context()
    ctx.use(LlmRegistry)
    await ctx.start()
    source = type("S", (), {"turns": (type("T", (), {"index": 1})(),)})()

    assert await _judge_once(ctx, Args(), source, _Comparison()) is None
