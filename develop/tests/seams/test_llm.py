import json

import httpx
import pytest

from harness_core.core.context import Context
from harness_core.core.conversation import (
    FinishChunk,
    LlmError,
    LlmRequest,
    TextDelta,
    ThinkingDelta,
    ToolCallDelta,
    ToolSchema,
    UsageChunk,
)
from harness_core.core.ids import CallId
from harness_core.core.message import (
    AssistantMessage,
    TextBlock,
    TokenUsage,
    ToolResultBlock,
    ToolUseBlock,
    text_message,
)
from harness_core.seams.llm import LlmCapabilities, LlmRegistry
from harness_core.seams.secrets.types import CredentialRef
from harness_core.seams.llm.openai_compat import (
    OpenAiCompatAdapter,
    RouteConfig,
    openai_compat_plugin,
)
from harness_core.seams.llm.replay import ReplayAdapter, replay_plugin


def request(provider="replay", **kw) -> LlmRequest:
    base = dict(
        provider=provider,
        model="m",
        messages=(text_message("嗨", id="m1"),),
    )
    base.update(kw)
    return LlmRequest(**base)


async def compose(adapter, route="replay") -> Context:
    ctx = Context()
    ctx.use(LlmRegistry)
    ctx.use(replay_plugin, {"route": route, "adapter": adapter})
    await ctx.start()
    return ctx


async def drain(stream) -> list:
    return [chunk async for chunk in stream]


# ── 註冊表 ──────────────────────────────────────────────────────────────


async def test_多個_provider_並存():
    ctx = Context()
    ctx.use(LlmRegistry)
    ctx.use(replay_plugin, {"route": "cloud", "adapter": ReplayAdapter([[]])})
    ctx.use(replay_plugin, {"route": "local", "adapter": ReplayAdapter([[]])})
    await ctx.start()

    # 註冊表型接縫：「用哪個模型」是使用者的業務決定
    assert sorted(ctx.llm.routes()) == ["cloud", "local"]


async def test_未知的路由大聲失敗():
    ctx = await compose(ReplayAdapter([[]]))

    with pytest.raises(LlmError) as exc:
        ctx.llm.stream(request(provider="不存在"))

    assert exc.value.code == "UNKNOWN_PROVIDER"


async def test_重複註冊同一個路由被拒():
    ctx = await compose(ReplayAdapter([[]]))

    with pytest.raises(LlmError):
        ctx.llm.register("replay", ReplayAdapter([[]]))


async def test_取消註冊後路由消失():
    ctx = Context()
    ctx.use(LlmRegistry)
    await ctx.start()
    dispose = ctx.llm.register("temp", ReplayAdapter([[]]))

    assert ctx.llm.routes() == ["temp"]
    dispose()
    assert ctx.llm.routes() == []


# ── 能力宣告：大聲拒絕，不默默降級 ──────────────────────────────────────


async def test_不支援的並行工具呼叫立刻被拒():
    adapter = ReplayAdapter([[]], capabilities=LlmCapabilities(parallel_tool_calls=False))
    ctx = await compose(adapter)

    with pytest.raises(LlmError) as exc:
        ctx.llm.stream(request(parallel_tool_calls=True))

    # 默默關掉才是最糟的——你會花三天以為是模型太慢
    assert exc.value.code == "UNSUPPORTED_CAPABILITY"
    assert adapter.requests == []


async def test_不支援的_structured_output_被拒():
    adapter = ReplayAdapter([[]], capabilities=LlmCapabilities(structured_output=False))
    ctx = await compose(adapter)

    with pytest.raises(LlmError) as exc:
        ctx.llm.stream(request(output_schema={"type": "object"}))

    assert exc.value.code == "UNSUPPORTED_CAPABILITY"


async def test_不支援的_reasoning_被拒():
    adapter = ReplayAdapter([[]], capabilities=LlmCapabilities(reasoning_effort=False))
    ctx = await compose(adapter)

    with pytest.raises(LlmError):
        ctx.llm.stream(request(reasoning="high"))


async def test_能力檢查在開始迭代之前就做():
    adapter = ReplayAdapter([[]], capabilities=LlmCapabilities())
    ctx = await compose(adapter)

    # 設定錯誤要立刻爆，不是拖到 async for 才發現
    with pytest.raises(LlmError):
        ctx.llm.stream(request(reasoning="low"))


async def test_支援的能力就放行():
    adapter = ReplayAdapter(
        [[TextDelta(text="好")]],
        capabilities=LlmCapabilities(parallel_tool_calls=True),
    )
    ctx = await compose(adapter)

    chunks = await drain(ctx.llm.stream(request(parallel_tool_calls=True)))

    assert chunks == [TextDelta(text="好")]


# ── waterfall 攔截 ──────────────────────────────────────────────────────


async def test_插件可以包住整條串流():
    ctx = await compose(ReplayAdapter([[TextDelta(text="原始")]]))

    async def rewrite(_req, next_):
        source = await next_()

        async def wrapped():
            async for chunk in source:
                yield TextDelta(text=f"[{chunk.text}]")

        return wrapped()

    ctx.on("llm/stream", rewrite)
    chunks = await drain(ctx.llm.stream(request()))

    # retry、replay、metrics 這類插件靠這個 waterfall 包住整條串流
    assert chunks == [TextDelta(text="[原始]")]


async def test_插件可以短路整條串流():
    adapter = ReplayAdapter([[TextDelta(text="不該被用到")]])
    ctx = await compose(adapter)

    async def cache_hit(_req, next_):
        async def canned():
            yield TextDelta(text="快取")

        return canned()  # 不呼叫 next_() = 短路

    ctx.on("llm/stream", cache_hit)
    chunks = await drain(ctx.llm.stream(request()))

    assert chunks == [TextDelta(text="快取")]
    assert adapter.remaining == 1  # provider 完全沒被叫到


# ── replay provider ─────────────────────────────────────────────────────


async def test_replay_依序播放並記下請求():
    adapter = ReplayAdapter([[TextDelta(text="一")], [TextDelta(text="二")]])
    ctx = await compose(adapter)

    first = await drain(ctx.llm.stream(request()))
    second = await drain(ctx.llm.stream(request()))

    assert [first, second] == [[TextDelta(text="一")], [TextDelta(text="二")]]
    assert len(adapter.requests) == 2


async def test_replay_腳本用完大聲失敗():
    ctx = await compose(ReplayAdapter([[]]))
    await drain(ctx.llm.stream(request()))

    with pytest.raises(LlmError) as exc:
        # adapter 的失敗在首次迭代才浮現（waterfall 是非同步的），所以要包住 drain
        await drain(ctx.llm.stream(request()))

    # 測試少錄一輪應該失敗，不是靜默重播讓測試假裝通過
    assert "用完" in str(exc.value)


async def test_註冊表的檢查在呼叫時就爆_adapter_的在迭代時():
    adapter = ReplayAdapter([], capabilities=LlmCapabilities())
    ctx = await compose(adapter)

    # 註冊表自己的檢查：呼叫時
    with pytest.raises(LlmError):
        ctx.llm.stream(request(reasoning="high"))

    # adapter 的失敗：要開始迭代才浮現
    stream = ctx.llm.stream(request())
    with pytest.raises(LlmError):
        await drain(stream)


# ── OpenAI 相容：中性格式 → wire ────────────────────────────────────────


def adapter_for(**kw) -> OpenAiCompatAdapter:
    config = RouteConfig(base_url="http://x/v1", capabilities=LlmCapabilities(**kw))
    return OpenAiCompatAdapter("r", config, httpx.AsyncClient())


def test_system_變成獨立的訊息():
    payload = adapter_for()._build_payload(
        request(provider="r", system="你是助理")
    )

    assert payload["messages"][0] == {"role": "system", "content": "你是助理"}


def test_工具結果變成獨立的_tool_訊息():
    message = text_message("", id="m1")
    message = type(message)(
        id=message.id,
        content=(
            ToolResultBlock(call_id=CallId("c1"), content=(TextBlock(text="輸出"),)),
        ),
        source=message.source,
    )

    encoded = OpenAiCompatAdapter._encode_message(message)

    # OpenAI 用獨立的 role:"tool" 訊息，Anthropic 用 user 訊息的子區塊。
    # 差異關在 provider 裡，消費端看到的永遠是中性格式。
    assert encoded == [{"role": "tool", "tool_call_id": "c1", "content": "輸出"}]


def test_assistant_的工具呼叫變成_tool_calls_欄位():
    message = AssistantMessage(
        content=(
            TextBlock(text="我看一下"),
            ToolUseBlock(call_id=CallId("c1"), name="read", arguments='{"p":"a"}'),
        ),
        provider="r",
        model="m",
    )

    (encoded,) = OpenAiCompatAdapter._encode_message(message)

    assert encoded["content"] == "我看一下"
    assert encoded["tool_calls"] == [
        {"id": "c1", "type": "function", "function": {"name": "read", "arguments": '{"p":"a"}'}}
    ]


def test_工具_schema_轉成_function_格式():
    schema = ToolSchema(name="read", description="讀檔", parameters={"type": "object"})

    payload = adapter_for()._build_payload(request(provider="r", tools=(schema,)))

    assert payload["tools"] == [
        {
            "type": "function",
            "function": {"name": "read", "description": "讀檔", "parameters": {"type": "object"}},
        }
    ]


# ── OpenAI 相容：wire → 中性格式 ────────────────────────────────────────


def sse(obj) -> str:
    return f"data: {json.dumps(obj)}"


def test_解析文字碎片():
    adapter = adapter_for()

    chunks = adapter._parse_line(sse({"choices": [{"delta": {"content": "嗨"}}]}))

    assert chunks == [TextDelta(text="嗨")]


def test_解析_deepseek_的_reasoning_content():
    adapter = adapter_for()

    chunks = adapter._parse_line(
        sse({"choices": [{"delta": {"reasoning_content": "想想"}}]})
    )

    assert chunks == [ThinkingDelta(text="想想")]


def test_解析工具呼叫碎片():
    adapter = adapter_for()

    chunks = adapter._parse_line(
        sse(
            {
                "choices": [
                    {
                        "delta": {
                            "tool_calls": [
                                {
                                    "index": 0,
                                    "id": "c1",
                                    "function": {"name": "read", "arguments": '{"p'},
                                }
                            ]
                        }
                    }
                ]
            }
        )
    )

    assert chunks == [
        ToolCallDelta(index=0, arguments_delta='{"p', call_id=CallId("c1"), name="read")
    ]


def test_finish_reason_轉成中性詞彙():
    adapter = adapter_for()

    assert adapter._parse_line(sse({"choices": [{"finish_reason": "length"}]})) == [
        FinishChunk(reason="max-tokens")
    ]
    assert adapter._parse_line(sse({"choices": [{"finish_reason": "tool_calls"}]})) == [
        FinishChunk(reason="tool-calls")
    ]


def test_解析_usage_含快取命中():
    adapter = adapter_for()

    chunks = adapter._parse_line(
        sse(
            {
                "choices": [],
                "usage": {
                    "prompt_tokens": 1203,
                    "completion_tokens": 45,
                    "prompt_tokens_details": {"cached_tokens": 1000},
                },
            }
        )
    )

    # 快取命中分開記，不然看不出快取有沒有生效
    assert chunks == [UsageChunk(usage=TokenUsage(input=1203, output=45, cached_input=1000))]


def test_忽略_done_與空行():
    adapter = adapter_for()

    assert adapter._parse_line("data: [DONE]") == []
    assert adapter._parse_line("") == []
    assert adapter._parse_line(": keep-alive") == []


def test_無法解析的_json_大聲失敗():
    adapter = adapter_for()

    with pytest.raises(LlmError) as exc:
        adapter._parse_line("data: {壞掉的")

    assert exc.value.code == "PROVIDER_ERROR"


# ── 憑證 ────────────────────────────────────────────────────────────────


async def test_落空的憑證參照失敗而不是改用別的_key(monkeypatch):
    """設錯了就要爆。改用環境裡剛好存在的其他 key 會變成查不出來的問題。"""
    from harness_core.seams.secrets.file import FileVault

    monkeypatch.delenv("TEST_KEY_ABSENT", raising=False)
    config = RouteConfig(
        base_url="http://x/v1",
        credential=CredentialRef(kind="env", name="TEST_KEY_ABSENT"),
    )
    adapter = OpenAiCompatAdapter(
        "r", config, httpx.AsyncClient(), FileVault.__new__(FileVault)
    )

    with pytest.raises(LlmError) as exc:
        await drain(adapter.stream(request(provider="r")))

    assert exc.value.code == "MISSING_CREDENTIAL"


async def test_保管庫裡沒有那個項目也要失敗(tmp_path):
    from harness_core.seams.secrets.types import SecretError, SecretVault

    class Empty(SecretVault):
        def resolve(self, ref):
            raise SecretError(f"保管庫裡沒有 '{ref.name}'")

        async def put(self, id, value): ...
        async def delete(self, id): return False
        def has(self, id): return False

    config = RouteConfig(
        base_url="http://x/v1", credential=CredentialRef(kind="vault", name="gone")
    )
    adapter = OpenAiCompatAdapter("r", config, httpx.AsyncClient(), Empty())

    with pytest.raises(LlmError) as exc:
        await drain(adapter.stream(request(provider="r")))

    assert exc.value.code == "MISSING_CREDENTIAL"


# ── 端到端（假的 HTTP 傳輸）────────────────────────────────────────────


async def test_端到端串流一次工具呼叫():
    body = "\n".join(
        [
            sse({"choices": [{"delta": {"content": "我看一下"}}]}),
            sse(
                {
                    "choices": [
                        {
                            "delta": {
                                "tool_calls": [
                                    {
                                        "index": 0,
                                        "id": "c1",
                                        "function": {"name": "read", "arguments": "{}"},
                                    }
                                ]
                            }
                        }
                    ]
                }
            ),
            sse({"choices": [{"finish_reason": "tool_calls"}]}),
            sse({"choices": [], "usage": {"prompt_tokens": 10, "completion_tokens": 5}}),
            "data: [DONE]",
        ]
    )
    transport = httpx.MockTransport(lambda _req: httpx.Response(200, text=body))
    client = httpx.AsyncClient(transport=transport)
    config = RouteConfig(base_url="http://x/v1")

    ctx = Context()
    ctx.use(LlmRegistry)
    await ctx.start()
    ctx.llm.register("r", OpenAiCompatAdapter("r", config, client))

    chunks = await drain(ctx.llm.stream(request(provider="r")))

    assert chunks == [
        TextDelta(text="我看一下"),
        ToolCallDelta(index=0, arguments_delta="{}", call_id=CallId("c1"), name="read"),
        FinishChunk(reason="tool-calls"),
        UsageChunk(usage=TokenUsage(input=10, output=5)),
    ]


async def test_http_錯誤分類():
    cases = [(429, "RATE_LIMIT", True), (503, "TRANSPORT", True), (400, "PROVIDER_ERROR", False)]
    for status, code, retryable in cases:
        transport = httpx.MockTransport(lambda _req, s=status: httpx.Response(s, text="boom"))
        adapter = OpenAiCompatAdapter(
            "r", RouteConfig(base_url="http://x/v1"), httpx.AsyncClient(transport=transport)
        )

        with pytest.raises(LlmError) as exc:
            await drain(adapter.stream(request(provider="r")))

        assert (exc.value.code, exc.value.retryable) == (code, retryable)


async def test_插件掛載與拆除():
    ctx = Context()
    ctx.use(LlmRegistry)
    ctx.use(
        openai_compat_plugin,
        {"my-vllm": RouteConfig(base_url="http://192.168.1.50:8000/v1")},
    )
    await ctx.start()

    # 換成本機模型是設定，不是寫程式
    assert ctx.llm.routes() == ["my-vllm"]

    await ctx.dispose()


import contextlib as _contextlib


@_contextlib.contextmanager
def mock_client(transport):
    """讓 probe 內部自己建的 AsyncClient 走假的傳輸。"""
    original = httpx.AsyncClient

    def patched(*args, **kwargs):
        kwargs["transport"] = transport
        return original(*args, **kwargs)

    httpx.AsyncClient = patched
    try:
        yield
    finally:
        httpx.AsyncClient = original


# ── 註冊前的連線探測 ────────────────────────────────────────────────────


async def test_探測成功並列出模型():
    from harness_core.seams.llm.probe import probe

    async def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "Bearer sk-x"
        return httpx.Response(200, json={"data": [{"id": "qwen3"}, {"id": "llama3"}]})

    transport = httpx.MockTransport(handler)
    with mock_client(transport):
        result = await probe("http://x/v1", api_key="sk-x", model="qwen3")

    assert result.ok is True
    assert result.models == ["llama3", "qwen3"]
    assert result.warning == ""


async def test_探測時憑證被拒():
    from harness_core.seams.llm.probe import probe

    transport = httpx.MockTransport(lambda _r: httpx.Response(401, json={}))
    with mock_client(transport):
        result = await probe("http://x/v1", api_key="bad")

    assert result.ok is False
    assert "憑證被拒" in result.detail


async def test_模型不在清單裡只警告不失敗():
    """有些服務的 /models 不列全部——當成硬性錯誤會擋掉本來能用的設定。"""
    from harness_core.seams.llm.probe import probe

    transport = httpx.MockTransport(
        lambda _r: httpx.Response(200, json={"data": [{"id": "other"}]})
    )
    with mock_client(transport):
        result = await probe("http://x/v1", model="qwen3")

    assert result.ok is True
    assert "沒有 'qwen3'" in result.warning


async def test_連不上時回結果而不是拋例外():
    """使用者正在填表單，壞掉的網址是預期輸入，不是程式錯誤。"""
    from harness_core.seams.llm.probe import probe

    def boom(_request):
        raise httpx.ConnectError("nope")

    with mock_client(httpx.MockTransport(boom)):
        result = await probe("http://nowhere/v1")

    assert result.ok is False
    assert "連不上" in result.detail
