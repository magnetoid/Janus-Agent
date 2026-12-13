from depot import stock
from depot.convert import euros, get, percent, setting, to_day
from kit2 import dates, events, store


def allowed(order, today):
    o = get("orders", order)
    if o is None or o["status"] != "closed":
        return False
    bought, now = to_day(o["date"]), to_day(today)
    return bool(bought and now) and abs(dates.days(bought, now)) <= int(setting("return_days") or 30)


def take_back(line, count, today):
    """Puts the goods back in stock and returns the refund in euros."""
    x = get("lines", line)
    if x is None or count > x["qty"] or not allowed(x["order"], today):
        return None
    stock.receive(x["product"], count)
    store.put("lines", {**x, "qty": x["qty"] - count})
    refund = round(euros(x["price"]) * count, 2)
    fee = percent(refund, float(setting("return_fee"))) if setting("return_fee") else 0
    events.emit(events.Event("returned", dict(line=line, refund=round(refund - fee, 2))))
    return round(refund - fee, 2)
