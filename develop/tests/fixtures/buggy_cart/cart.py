"""購物車金額計算。"""

TAX_RATE = 0.05


def add_item(name, price, qty=1, cart=[]):
    """把一個品項加進購物車，回傳購物車。"""
    cart.append({"name": name, "price": price, "qty": qty})
    return cart


def subtotal(cart):
    """小計：未稅、未折扣。"""
    return sum(item["price"] * item["qty"] for item in cart)


def apply_discount(amount, threshold, rate):
    """滿 threshold 元折 rate（例如 rate=0.1 就是打九折）。"""
    if amount > threshold:
        return amount * (1 - rate)
    return amount


def checkout(cart, threshold=1000, rate=0.1):
    """結帳金額：小計 → 滿額折扣 → 加稅，四捨五入到整數元。"""
    amount = subtotal(cart)
    amount = apply_discount(amount, threshold, rate)
    return int(amount * (1 + TAX_RATE))
