from depot import stock
from kit1 import dates, events, money, store
from kit1.conf import conf


def allowed(order, today):
    o = store.get("orders", order)
    if o is None or o["status"] != "closed":
        return False
    bought, now = dates.parse(o["date"]), dates.parse(today)
    return bool(bought and now) and dates.days(now, bought) <= int(conf("return_days") or 30)


def take_back(line, count, today):
    """Puts the goods back in stock and returns the refund in euros."""
    x = store.get("lines", line)
    if x is None or count > x["qty"] or not allowed(x["order"], today):
        return None
    stock.receive(x["product"], count)
    store.put("lines", {**x, "qty": x["qty"] - count})
    refund = round(money.parse(x["price"]) * count, 2)
    fee = money.percent(refund, float(conf("return_fee"))) if conf("return_fee") else 0
    events.emit("returned", line=line, refund=round(refund - fee, 2))
    return round(refund - fee, 2)
