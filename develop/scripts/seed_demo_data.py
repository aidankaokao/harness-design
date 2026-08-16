"""生成示範用的生產資料庫（`develop/data/production.db`）。

一個月、三條產線的生產紀錄，裡面**故意埋了幾個異常**：某條線某幾天不良率暴增、
某一天停機特別久。沒有異常的資料看不出模型有沒有抓到重點——「一切正常」這種報告
誰寫都對。

資料是**固定亂數種子**產生的，所以每次跑出來一模一樣。這很重要：重跑（`eval/`）要
比對兩次執行的差異，資料一變差異就沒有意義了。

用法（在 `develop/` 裡）::

    .venv/bin/python scripts/seed_demo_data.py
"""

from __future__ import annotations

import random
import sqlite3
import sys
from datetime import date, timedelta
from pathlib import Path

SEED = 20260815
START = date(2026, 7, 16)
DAYS = 31

SHIFT_MINUTES = 480
"""一個班多長。停機會**按比例吃掉產量**——見 build()。"""

LINES = {
    "L1": ("A-100", 1200, 0.018),
    "L2": ("A-100", 1100, 0.022),
    "L3": ("B-200", 800, 0.035),
}
"""``產線: (產品, 日產能, 平常的不良率)``"""

ANOMALIES = {
    # 埋進去的異常：L3 從 8/8 起連續三天不良率跳到三倍（模具磨損那種）
    ("L3", date(2026, 8, 8)): {"defect_scale": 3.2},
    ("L3", date(2026, 8, 9)): {"defect_scale": 3.6},
    ("L3", date(2026, 8, 10)): {"defect_scale": 3.1},
    # 8/3 L1 大停機
    ("L1", date(2026, 8, 3)): {"downtime": 310},
}

SCHEMA = """
CREATE TABLE production_log (
    date        TEXT    NOT NULL,
    line        TEXT    NOT NULL,
    product     TEXT    NOT NULL,
    output_qty  INTEGER NOT NULL,
    defect_qty  INTEGER NOT NULL,
    downtime_min INTEGER NOT NULL,
    PRIMARY KEY (date, line)
);
CREATE TABLE line_master (
    line        TEXT PRIMARY KEY,
    area        TEXT NOT NULL,
    supervisor  TEXT NOT NULL
);
"""

AREAS = {"L1": ("一廠", "陳志明"), "L2": ("一廠", "陳志明"), "L3": ("二廠", "林淑芬")}


def build(path: Path) -> int:
    rng = random.Random(SEED)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.unlink(missing_ok=True)

    conn = sqlite3.connect(path)
    try:
        conn.executescript(SCHEMA)
        conn.executemany(
            "INSERT INTO line_master (line, area, supervisor) VALUES (?, ?, ?)",
            [(line, *AREAS[line]) for line in LINES],
        )

        rows = []
        for offset in range(DAYS):
            day = START + timedelta(days=offset)
            if day.weekday() == 6:  # 週日不開工
                continue
            for line, (product, capacity, defect_rate) in LINES.items():
                tweak = ANOMALIES.get((line, day), {})
                downtime = tweak.get("downtime", int(rng.triangular(0, 90, 25)))
                # ⚠️ **產量要跟著停機掉。** 原本這裡沒有這一項，結果埋的停機異常
                # （310 分鐘 = 五個多小時）配上高於平均的產量——一份自相矛盾的資料，
                # 任何拿它做的停機分析都是廢的。示範資料要能被追問。
                running = max(0.15, (SHIFT_MINUTES - min(downtime, SHIFT_MINUTES)) / SHIFT_MINUTES)
                output = int(capacity * rng.uniform(0.88, 1.05) * running)
                rate = defect_rate * tweak.get("defect_scale", 1.0) * rng.uniform(0.8, 1.2)
                rows.append(
                    (day.isoformat(), line, product, output, int(output * rate), downtime)
                )

        conn.executemany(
            "INSERT INTO production_log "
            "(date, line, product, output_qty, defect_qty, downtime_min) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            rows,
        )
        conn.commit()
        return len(rows)
    finally:
        conn.close()


if __name__ == "__main__":
    target = Path(sys.argv[1] if len(sys.argv) > 1 else "data/production.db")
    count = build(target)
    print(f"{target}：{count} 筆生產紀錄（{START} 起 {DAYS} 天，含埋好的異常）")
