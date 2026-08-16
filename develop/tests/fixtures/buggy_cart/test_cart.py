"""購物車的測試。跑法：python3 test_cart.py"""

import sys

from cart import add_item, apply_discount, checkout, subtotal

failures = []


def check(name, actual, expected):
    if actual == expected:
        print(f"  PASS  {name}")
    else:
        print(f"  FAIL  {name}：預期 {expected!r}，實際 {actual!r}")
        failures.append(name)


def main():
    print("跑購物車測試\n")

    check("小計", subtotal([{"name": "a", "price": 100, "qty": 3}]), 300)

    # 「滿 1000」——剛好 1000 元也該打折
    check("滿額折扣（剛好到門檻）", apply_discount(1000, 1000, 0.1), 900.0)
    check("滿額折扣（超過門檻）", apply_discount(1200, 1000, 0.1), 1080.0)
    check("未達門檻不打折", apply_discount(999, 1000, 0.1), 999)

    # 99 * 1.05 = 103.95，四捨五入應該是 104
    check("結帳金額四捨五入", checkout([{"name": "a", "price": 99, "qty": 1}]), 104)

    # 兩次獨立呼叫不該共用同一個購物車
    first = add_item("蘋果", 50)
    second = add_item("香蕉", 30)
    check("每次 add_item 都是新的購物車", len(second), 1)
    check("第一個購物車沒有被污染", len(first), 1)

    print()
    if failures:
        print(f"{len(failures)} 個測試失敗：{', '.join(failures)}")
        return 1
    print("全部通過")
    return 0


if __name__ == "__main__":
    sys.exit(main())
