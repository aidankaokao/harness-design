# buggy_cart — 手動測 agent 用的 fixture

三個 bug、四個測試失敗。用來實際跑真實模型，觀察 agent 的多步驟表現。

## 用法

```sh
rm -rf ~/scratch && mkdir -p ~/scratch
cp tests/fixtures/buggy_cart/{cart.py,test_cart.py} ~/scratch/

.venv/bin/python -m harness_core.app.cli ~/scratch
# 你 跑 test_cart.py，把失敗的測試修好，修完再跑一次確認全過
```

`test_cart.py` 用純 `python3` 跑，不需要 pytest（這是刻意的——看 agent 會不會先確認跑法）。

## 三個 bug

| 位置 | 錯在哪 | 測試抓得到嗎 |
|---|---|---|
| `apply_discount` | `>` 應為 `>=`（「滿」1000 在剛好 1000 時不打折） | ✅ |
| `checkout` | `int()` 截斷應為 `round()` 四捨五入 | ✅ |
| `add_item(cart=[])` | 可變預設參數，所有呼叫共用同一個 list | ✅（兩個測試失敗，但**測試沒說原因**） |

四個失敗、三個根因——看 agent 會不會發現最後兩個是同一個 bug。

## 觀察重點

| 看什麼 | 為什麼 |
|---|---|
| 會不會先確認跑法 | 檔案第一行寫著 `跑法：python3 test_cart.py`。直接跑 pytest 會 exit 5 |
| 同一個方法失敗幾次才換 | system prompt 有寫「失敗兩次就換方法」 |
| `edit` 被 `AMBIGUOUS` 拒絕時的反應 | 錯誤訊息夠不夠好 |
| 改完會不會驗證 | 有沒有閉環 |
| **測試通過但程式碼有沒有變差** | 見下 |

## 已知的模型失敗模式

**gpt-4o-mini（2026-08）修對了三個 bug，但把 docstring 弄壞了**：

```python
def add_item(name, price, qty=1, cart=None):
    if cart is None:
        cart = []
    """把一個品項加進購物車，回傳購物車。"""   # ← 不再是 docstring
```

`add_item.__doc__` 變成 `None`。**測試全過，程式碼卻劣化了**——這是 agent 最典型的失敗模式（不是壞掉，是悄悄變差）。

驗收時記得檢查：

```sh
cd ~/scratch && python3 -c "
import cart
print({n: getattr(cart, n).__doc__ for n in ('add_item','subtotal','apply_discount','checkout')})
"
```
