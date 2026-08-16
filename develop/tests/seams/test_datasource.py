"""結構化資料來源接縫（`ctx.datasource`）。

這批測試的重心在**「做不到」**而不是「做得到」：唯讀是不是真的唯讀、截斷會不會被
說出來、資料庫能不能被 agent 整個讀走。查得到資料只要一個測試就夠了。
"""

import sqlite3

import pytest

from harness_core.app.compose import compose, create_agent
from harness_core.app.config import AppConfig, DataSourceSettings
from harness_core.core.agent import AgentOptions
from harness_core.core.conversation import FinishChunk, TextDelta, ToolCallDelta
from harness_core.core.ids import CallId
from harness_core.core.message import text_message
from harness_core.seams.datasource.registry import DataSourceRegistry
from harness_core.seams.datasource.sqlite import (
    MAX_ROWS,
    SqliteSource,
    SqliteSourceConfig,
    sqlite_source_plugin,
)
from harness_core.seams.datasource.types import DataSourceError
from harness_core.seams.llm.replay import ReplayAdapter
from harness_core.seams.world import WorldError

REPLAY = AgentOptions(provider="replay", model="m")


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "outside" / "demo.db"
    path.parent.mkdir()
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE production_log (
            date TEXT, line TEXT, output_qty INTEGER, defect_qty INTEGER
        );
        INSERT INTO production_log VALUES ('2026-08-01', 'L1', 1000, 18);
        INSERT INTO production_log VALUES ('2026-08-01', 'L3', 800, 80);
        INSERT INTO production_log VALUES ('2026-08-02', 'L1', 1010, 20);
        """
    )
    conn.commit()
    conn.close()
    return path


def source(db, **kw) -> SqliteSource:
    return SqliteSource(SqliteSourceConfig(name="production", path=db, **kw))


# ── 唯讀 ────────────────────────────────────────────────────────────────


async def test_查得到資料(db):
    result = await source(db).query("SELECT line, output_qty FROM production_log", 10)

    assert result.columns == ("line", "output_qty")
    assert ("L3", 800) in result.rows
    assert result.truncated is False


@pytest.mark.parametrize(
    "sql",
    [
        "DELETE FROM production_log",
        "UPDATE production_log SET output_qty = 0",
        "DROP TABLE production_log",
        "INSERT INTO production_log VALUES ('x','y',1,1)",
    ],
)
async def test_寫入語句被擋掉(db, sql):
    with pytest.raises(DataSourceError):
        await source(db).query(sql, 10)


async def test_連線本身就是唯讀的(db):
    """**這才是主線。** 關鍵字檢查只是保險——它擋掉一部分明顯的東西，
    但「那件事在這條連線上做不到」才是防護。"""
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        with pytest.raises(sqlite3.OperationalError):
            conn.execute("DELETE FROM production_log")
    finally:
        conn.close()


async def test_ATTACH_被擋掉(db):
    """唯讀連線擋得住寫入，但 ATTACH 可以掛上**另一個**資料庫檔案，
    那是繞過「只能看這一份資料」的路。"""
    with pytest.raises(DataSourceError, match="(?i)attach"):
        await source(db).query("SELECT * FROM x; ATTACH DATABASE '/etc/x' AS y", 10)


async def test_只接受_SELECT_與_WITH(db):
    with pytest.raises(DataSourceError, match="SELECT"):
        await source(db).query("EXPLAIN QUERY PLAN SELECT 1", 10)

    result = await source(db).query(
        "WITH t AS (SELECT line FROM production_log) SELECT * FROM t", 10
    )
    assert result.rows


# ── 截斷 ────────────────────────────────────────────────────────────────


async def test_截斷一定要說出來(db):
    """把截斷過的結果當成全部，模型會算出一個看起來很合理的錯誤平均值，
    而且沒有任何跡象顯示哪裡出錯。"""
    result = await source(db).query("SELECT * FROM production_log", 2)

    assert len(result.rows) == 2
    assert result.truncated is True


async def test_剛好等於上限不算截斷(db):
    result = await source(db).query("SELECT * FROM production_log", 3)

    assert result.truncated is False


async def test_limit_不能超過硬上限(db):
    result = await source(db).query("SELECT * FROM production_log", MAX_ROWS + 10000)

    assert result.truncated is False  # 只有三列，不是被砍的


# ── 結構 ────────────────────────────────────────────────────────────────


async def test_列得出表與欄位(db):
    tables = await source(db).describe()

    assert [t.name for t in tables] == ["production_log"]
    assert [c.name for c in tables[0].columns] == ["date", "line", "output_qty", "defect_qty"]


async def test_業務註解掛得上去(db):
    """欄位名叫 defect_qty，模型不知道它含不含重工——這種話只能人寫。"""
    tables = await source(
        db, notes={"production_log.defect_qty": "不良數，不含重工"}
    ).describe()

    note = next(c.note for c in tables[0].columns if c.name == "defect_qty")
    assert note == "不良數，不含重工"


async def test_資料庫不存在時說得清楚(tmp_path):
    with pytest.raises(DataSourceError, match="不存在"):
        await source(tmp_path / "沒有這個.db").query("SELECT 1", 10)


# ── 註冊表 ──────────────────────────────────────────────────────────────


async def test_沒有這個來源時把有哪些列出來(db):
    registry = DataSourceRegistry(_FakeCtx())
    registry.register("production", source(db))

    with pytest.raises(DataSourceError, match="production"):
        await registry.query("quality", "SELECT 1", 10)


# ── 工具（Consumer）────────────────────────────────────────────────────


async def build(tmp_path, db, script, **kw):
    workspace = tmp_path / "ws"
    workspace.mkdir(exist_ok=True)
    config = AppConfig(
        workspace=workspace,
        provider="replay",
        model="m",
        routes={},
        auto_approve=True,
        permission_mode="allow",
        auto_title=False,
        persistence=False,
        outbox=False,
        datasources=(
            {} if kw.pop("no_data", False) else {"production": DataSourceSettings(path=db)}
        ),
        **kw,
    )
    ctx = await compose(config)
    ctx.llm.register("replay", ReplayAdapter(script))
    return ctx, config


def call(name: str, arguments: str) -> list:
    return [
        ToolCallDelta(index=0, call_id=CallId("c1"), name=name, arguments_delta=arguments),
        FinishChunk(reason="tool-calls"),
    ]


async def test_agent_查得到資料(tmp_path, db):
    ctx, config = await build(
        tmp_path,
        db,
        [
            call(
                "data_query",
                '{"source":"production","sql":"SELECT line, SUM(defect_qty) d '
                'FROM production_log GROUP BY line"}',
            ),
            [TextDelta(text="L3 的不良數最高"), FinishChunk(reason="stop")],
        ],
    )
    agent = await create_agent(ctx, config, options=REPLAY)

    agent.followup(text_message("哪條線不良最多", id="m1"))
    await agent.when_idle()

    result = next(e for e in agent.session.events if e.type == "tool/result")
    assert result.data["is_error"] is False
    assert "L3" in result.data["content"][0]["text"]


async def test_沒有資料來源就不註冊那兩個工具(tmp_path, db):
    ctx, _ = await build(tmp_path, db, [], no_data=True)

    names = [t.name for t in ctx.tools.schemas()]
    assert "data_query" not in names and "data_describe" not in names


async def test_資料庫不能放在工作區裡(tmp_path, db):
    """放進去 agent 用 read 就整個讀走了，受控查詢這一層就白做。"""
    ctx, _ = await build(tmp_path, db, [], no_data=True)
    inside = tmp_path / "ws" / "leak.db"

    with pytest.raises(WorldError, match="工作區"):
        sqlite_source_plugin(ctx, SqliteSourceConfig(name="漏的", path=inside))


class _FakeCtx:
    def emit(self, *_args, **_kw) -> None:
        pass

    def effect(self, disposer):
        return disposer


# ── 猜錯名字時把答案接在錯誤後面 ────────────────────────────────────────


async def test_表名猜錯就把有哪些表列出來(db):
    """**實測三次、三次都先猜表名。** 工具描述裡寫「不要猜」沒有用——模型是照它學過的
    命名慣例猜，不是照描述填。

    擋不住猜，但可以讓一次撞牆就夠：把答案放進它一定會讀的那段文字裡。
    """
    with pytest.raises(DataSourceError) as caught:
        await source(db).query("SELECT * FROM l3_production", 10)

    assert "production_log" in str(caught.value)


async def test_欄位猜錯就列出那張表的欄位(db):
    with pytest.raises(DataSourceError) as caught:
        await source(db).query("SELECT status FROM production_log", 10)

    message = str(caught.value)
    assert "defect_qty" in message and "output_qty" in message


async def test_只列查詢提到的表的欄位(db):
    """把整個資料庫的欄位都倒出來，等於用另一種方式把 context 塞爆。"""
    with pytest.raises(DataSourceError) as caught:
        await source(db).query("SELECT nope FROM production_log", 10)

    assert "production_log(" in str(caught.value)


async def test_補充失敗不會蓋掉主要錯誤(db):
    """語法錯誤沒有「有哪些表」可以補，但錯誤本身還是要講清楚。"""
    with pytest.raises(DataSourceError, match="查詢失敗"):
        await source(db).query("SELECT FROM WHERE", 10)


# ── Postgres：不需要真的有一台 server 才驗得到的那些 ────────────────────


def test_連線字串裡有密碼要被擋下來():
    """⚠️ **settings.json 不加密。** 密碼寫進 DSN 就是一份明文躺在磁碟上，而使用者
    不會知道——他以為自己只是填了一個連線字串。"""
    from harness_core.seams.datasource.postgres import check_dsn

    with pytest.raises(DataSourceError, match="不要放密碼"):
        check_dsn("postgresql://ray:hunter2@10.0.0.5:5432/mes")


@pytest.mark.parametrize(
    "dsn,why",
    [
        ("mysql://x@h/db", "postgresql://"),
        ("postgresql:///db", "沒有主機"),
    ],
)
def test_連線字串的其他檢查(dsn, why):
    from harness_core.seams.datasource.postgres import check_dsn

    with pytest.raises(DataSourceError, match=why):
        check_dsn(dsn)


def test_密碼只在要連線的那一刻才組回去():
    from harness_core.seams.datasource.postgres import with_password

    full = with_password("postgresql://ray@10.0.0.5:5432/mes", "p@ss/word")

    # 密碼裡的 @ 與 / 要跳脫，不然 DSN 會被解析成另一台主機
    assert "p%40ss%2Fword" in full and "10.0.0.5:5432/mes" in full


def test_錯誤訊息不會夾帶連線字串():
    """驅動的例外常常把整條 DSN（含密碼）放進訊息裡。**自己組訊息**，不要原樣往外丟。"""
    from harness_core.seams.datasource.postgres import _safe

    assert _safe("postgresql://ray@10.0.0.5:5432/mes") == "10.0.0.5:5432/mes"


async def test_語句檢查對所有_provider_都一樣():
    """規矩住在 `base.py`，不是每個 provider 各寫一次——兩份會慢慢分岔。"""
    from harness_core.seams.datasource.base import check_statement

    for bad in ("COPY x TO '/tmp/a'", "DO $$ BEGIN END $$", "CALL f()", "GRANT ALL ON x TO y"):
        with pytest.raises(DataSourceError):
            check_statement(bad)
    assert check_statement("SELECT 1;") == "SELECT 1"


def test_儲存格轉_JSON_不掉精度():
    """Decimal 轉 float 會掉精度，而這裡最常見的就是金額與比率。"""
    import datetime
    import decimal

    from harness_core.seams.datasource.base import jsonable

    assert jsonable(decimal.Decimal("0.043712")) == "0.043712"
    assert jsonable(datetime.date(2026, 8, 16)) == "2026-08-16"
    assert jsonable(b"1234") == "<4 bytes>"


async def test_連不上的時候講得出是哪一台():
    """訊息要能讓人知道去修什麼——而且**不能有密碼**。"""
    from harness_core.seams.datasource.postgres import PostgresSource, PostgresSourceConfig

    source = PostgresSource(
        PostgresSourceConfig(
            name="mes",
            dsn="postgresql://ray@127.0.0.1:1/nope",
            timeout_seconds=2.0,
        )
    )

    with pytest.raises(DataSourceError) as caught:
        await source.query("SELECT 1")

    message = str(caught.value)
    assert "127.0.0.1:1/nope" in message and "ray" not in message


# ── 其他外部資料庫：形狀對不對（不需要真的有那台 server）────────────────


@pytest.mark.parametrize(
    "module,good,bad",
    [
        ("mysql", "mysql://ray@10.0.0.5:3306/mes", "mysql://ray:pw@10.0.0.5:3306/mes"),
        ("mssql", "mssql://ray@10.0.0.5:1433/mes", "mssql://ray:pw@10.0.0.5:1433/mes"),
        ("mongo", "mongodb://ray@10.0.0.5:27017/mes", "mongodb://ray:pw@10.0.0.5:27017/mes"),
    ],
)
def test_每一家的連線字串都不准放密碼(module, good, bad):
    """**規則只寫一次**（各自的 check_dsn），但每一家都要守——settings.json 不加密。"""
    check = __import__(f"harness_core.seams.datasource.{module}", fromlist=["check_dsn"]).check_dsn

    assert check(good) == good
    with pytest.raises(DataSourceError, match="不要放密碼"):
        check(bad)


@pytest.mark.parametrize("module", ["mysql", "mssql", "mongo"])
def test_連線字串一定要有資料庫名稱(module):
    """少了資料庫名稱的話，錯誤會在第一次查詢時才出現，而且訊息不會提到這件事。"""
    check = __import__(f"harness_core.seams.datasource.{module}", fromlist=["check_dsn"]).check_dsn
    scheme = "mongodb" if module == "mongo" else module

    with pytest.raises(DataSourceError, match="資料庫名稱"):
        check(f"{scheme}://ray@10.0.0.5:1234")


def test_flux_的寫入函式要擋掉():
    """`to()` 會把查詢結果寫進另一個 bucket——那是寫入，不是查詢。"""
    from harness_core.seams.datasource.influx import check_flux

    with pytest.raises(DataSourceError, match="只能讀"):
        check_flux('from(bucket:"a") |> range(start:-1h) |> to(bucket:"b")')
    assert check_flux('from(bucket:"a") |> range(start:-1h)').startswith("from")


def test_mongo_只認得幾個鍵():
    """⚠️ 悄悄忽略 `update` 會讓模型以為自己改了資料，然後把那件事當成已經發生。"""
    from harness_core.seams.datasource.mongo import parse_query

    parsed = parse_query('{"collection":"orders","filter":{"a":1},"limit":5}')
    assert parsed["collection"] == "orders" and parsed["limit"] == 5

    with pytest.raises(DataSourceError, match="不支援的查詢鍵"):
        parse_query('{"collection":"orders","update":{"$set":{"a":2}}}')
    with pytest.raises(DataSourceError, match="collection"):
        parse_query('{"filter":{}}')
    with pytest.raises(DataSourceError, match="JSON"):
        parse_query("這不是 JSON")


def test_influx_的_CSV_會攤平而且丟掉內務欄位():
    """Flux 回的是多張表 + `#` 註解列；模型要的是資料，不是 Flux 的內部結構。"""
    from harness_core.seams.datasource.influx import _parse_csv

    text = (
        "#datatype,string,long,dateTime:RFC3339,double,string\n"
        ",result,table,_time,_value,_measurement\n"
        ",_result,0,2026-08-16T00:00:00Z,23.5,溫度\n"
        ",_result,0,2026-08-16T01:00:00Z,24.1,溫度\n"
    )
    rows = _parse_csv(text, 10)

    assert "result" not in rows.columns and "table" not in rows.columns
    assert rows.columns == ("_time", "_value", "_measurement")
    assert len(rows.rows) == 2


async def test_工具依方言分開():
    """`data_query` 不該列出一個要用 Flux 查的來源——模型會很合理地對它寫 SQL。"""
    from harness_core.seams.datasource.influx import InfluxSource, InfluxSourceConfig
    from harness_core.seams.datasource.tool import tools_for

    registry = DataSourceRegistry(_FakeCtx())
    registry.register("ts", InfluxSource(InfluxSourceConfig(name="ts", url="http://x:8086", org="o", bucket="b")))

    names = [tool.name for tool in tools_for(registry)]

    assert "influx_query" in names and "data_query" not in names
    assert "data_describe" in names  # describe 對每一種來源都成立
