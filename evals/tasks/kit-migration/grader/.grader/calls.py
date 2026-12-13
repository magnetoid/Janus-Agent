"""The calls the program is compared on. Run with the folder of a program as the
argument, it prints what each of them gives, as JSON.

answers.json holds the output for the program as it was, on kit1.
"""
import importlib
import json
import sys

TABLES = {
    "products": [
        {"id": "tray", "name": "Serving tray, oak (large)", "price": "24.90", "category": "kitchen"},
        {"id": "cup", "name": "Blue cup", "price": "4.50", "category": "kitchen"},
        {"id": "axe", "name": "Axe", "price": "31,20", "category": "garden"},
        {"id": "cup2", "name": "Cup - Blue/White", "price": "4.55", "category": "kitchen"},
        {"id": "box", "name": "Tool box 40x20", "price": "0.35", "category": "garden"},
    ],
    "stock": [{"id": "tray", "count": 2}, {"id": "cup", "count": 40}, {"id": "axe", "count": 0}, {"id": "cup2", "count": 4}],
    "customers": [
        {"id": "c9", "name": "Žarko Vuković-Stanić", "email": "z@example.com", "since": "2019-11-30", "city": "Niš"},
        {"id": "c2", "name": "Ana P.", "email": "shop@example.com", "since": "", "city": "Bar"},
        {"id": "c1", "name": "Maximilian Ott", "email": "shop@example.com", "since": "31.12.2020", "city": "Bar"},
    ],
    "orders": [
        {"id": "o7", "customer": "c9", "date": "2026-03-07", "status": "closed"},
        {"id": "o3", "customer": "c1", "date": "2026-03-02", "status": "closed"},
        {"id": "o5", "customer": "c9", "date": "soon", "status": "closed"},
        {"id": "o4", "customer": "c2", "date": "2026-02-27", "status": "open"},
        {"id": "o1", "customer": "c1", "date": "2026-03-02", "status": "open"},
    ],
    "lines": [
        {"id": "l9", "order": "o7", "product": "tray", "qty": 3, "price": "24.90"},
        {"id": "l2", "order": "o3", "product": "cup2", "qty": 2, "price": "4.55"},
        {"id": "l1", "order": "o3", "product": "axe", "qty": 3, "price": "31.25"},
        {"id": "l5", "order": "o5", "product": "cup", "qty": 5, "price": "4.50"},
        {"id": "l4", "order": "o4", "product": "box", "qty": 1, "price": "0.35"},
    ],
    "coupons": [
        {"id": "SPRING", "percent": 15, "until": "2026-03-20"}, {"id": "FIVE", "amount": "5.00"},
        {"id": "ODD", "percent": 7.5, "until": "whenever"},
    ],
    "suppliers": [
        {"id": "Zeta & Co", "name": "Zeta", "last_delivery": "2026-01-10"},
        {"id": "beta", "name": "Beta", "last_delivery": "2026-03-01"},
        {"id": "alfa", "name": "Alfa", "last_delivery": None},
        {"id": "late", "name": "Late", "last_delivery": "2026-06-01"},
    ],
    "offers": [
        {"id": "f3", "product": "cup", "supplier": "Zeta & Co", "price": "2.10"},
        {"id": "f1", "product": "cup", "supplier": "alfa", "price": "2.10"},
        {"id": "f2", "product": "cup", "supplier": "gone", "price": "3.00"},
        {"id": "f0", "product": "axe", "supplier": "Zeta & Co", "price": "20.00"},
    ],
    "holidays": [{"id": "2026-04-13"}],
}
PLAIN = {"vat": 20, "shop": "Depot"}
TYPED = {  # values whose type or falseness matters
    "vat": 0, "low_stock": 4, "pay_days": 0, "free_shipping": 0, "shipping": 6, "saturdays": True, "label_width": 9,
    "return_days": 400, "return_fee": 0, "notices": False, "shop": "", "phone": 0, "double": 2, "bonus_start": 0,
}
OTHER = {
    "vat": 7.5, "free_shipping": "90", "shipping": "3,15", "return_fee": 12.5, "notices": True, "saturdays": False,
    "phone": "021 555", "double": 7, "bonus_start": 8, "return_days": 10,
}
EVERYWHERE = {
    "prices": [("unit_price", "axe"), ("unit_price", "none"), ("with_tax", "cup2"), ("with_tax", "box"), ("with_tax", "none"),
               ("price_list",), ("raise_prices", 7), ("price_list",), ("raise_prices", 2.5), ("unit_price", "tray")],
    "stock": [("level", "cup"), ("level", "none"), ("low",), ("receive", "axe", 2), ("receive", "box", 7), ("take", "cup", 37),
              ("take", "cup2", 1), ("take", "tray", 3), ("low",)],
    "customers": [("by_email", "SHOP@example.com"), ("by_email", "no@example.com"), ("card", "c9"), ("card", "c2"), ("card", "c1"),
                  ("card", "c0"), ("handle", "c9"), ("handle", "c0"), ("move", "c2", "Ulm"), ("move", "c0", "Ulm"), ("cities",)],
    "orders": [("lines", "o3"), ("total", "o3"), ("total", "o0"), ("summary", "o3"), ("summary", "o4"), ("summary", "o0"), ("open_orders",),
               ("place", "o0", "c2", "2026-03-09", {"cup": 3, "cup2": 1}), ("lines", "o0"), ("place", "o8", "c2", "x", {"axe": 1}),
               ("open_orders",), ("close", "o4"), ("close", "o4"), ("close", "none"), ("open_orders",)],
    "invoices": [("due", "o7"), ("due", "o5"), ("due", "none"), ("reminder", "o3", "2026-03-15"), ("reminder", "o3", "2026-04-07"),
                 ("reminder", "o3", "2026-03-17"), ("reminder", "o5", "2026-04-07"), ("reminder", "o3", "?"), ("lines", "o3"), ("lines", "o0")],
    "shipping": [("cost", "o3"), ("cost", "o7"), ("cost", "o4"), ("cost", "o5"), ("arrives", "2026-03-05"), ("arrives", "2026-03-06"),
                 ("arrives", "2026-03-07", 1), ("arrives", "2026-03-08", 6), ("arrives", "x")],
    "opening": [("day_name", "2026-03-01"), ("day_name", "2026-03-02"), ("day_name", "2026-03-07"), ("day_name", "x"),
                ("is_open", "2026-03-01"), ("is_open", "2026-03-02"), ("is_open", "2026-03-07"), ("is_open", "2026-04-13"), ("is_open", "x"),
                ("next_open", "2026-04-11"), ("next_open", "2026-03-07")],
    "labels": [("shelf", "tray"), ("shelf", "cup"), ("shelf", "none"), ("file_name", "cup2"), ("all_files",), ("box", "tray", 1),
               ("box", "cup2", 2), ("box", "box", 0)],
    "coupons": [("problem", "spring", "2026-03-20"), ("problem", "spring", "2026-03-25"), ("problem", "five", "2026-03-25"),
                ("problem", "odd", "2026-03-25"), ("problem", "x", "2026-03-25"), ("discount", "spring", 33.3, "2026-03-01"),
                ("discount", "odd", 0.2, "2026-03-01"), ("discount", "five", 3.2, "2026-03-01"), ("discount", "five", 8.0, "2026-03-01"),
                ("discount", "SPRING", 10.0, "2026-04-01")],
    "suppliers": [("of", "cup"), ("of", "box"), ("cheapest", "cup"), ("cheapest", "box"), ("quiet", "2026-03-09"), ("quiet", "2026-03-31", 29),
                  ("line", "Zeta & Co"), ("line", "alfa"), ("line", "late")],
    "returns": [("allowed", "o3", "2026-03-12"), ("allowed", "o3", "2026-04-02"), ("allowed", "o3", "2026-01-02"), ("allowed", "o5", "2026-03-12"),
                ("allowed", "o4", "2026-03-12"), ("allowed", "none", "2026-03-12"), ("take_back", "l2", 1, "2026-03-03"),
                ("take_back", "l2", 2, "2026-03-03"), ("take_back", "none", 1, "2026-03-03"), ("take_back", "l1", 3, "2026-03-12")],
    "reports": [("by_day",), ("best",), ("best", 10), ("table",), ("average",)],
    "search": [("products", "blue CUP"), ("products", "box"), ("products", "white-blue"), ("products", "cu"), ("between", "4.50", "24.90"),
               ("between", "4,51", "31.19"), ("in_category", "garden"), ("in_category", "none"), ("hits", "blue"), ("hits", "axe")],
    "notices": [("low_stock",), ("subject", "o3"), ("footer",)],
    "audit": [("count", "low"), ("last", "low"), ("discounts",), ("trail",)],
    "imports": [("products", ["Blue Cup;5,10;kitchen", "Blue cup;5.2;sale", "Rake;x;garden", "no price", "axe;1;garden"]),
                ("products", []), ("holidays", ["2026-05-01", "1 May", "2026-02-30"])],
    "loyalty": [("points", "c9"), ("points", "c1"), ("points", "c2"), ("level", "c9"), ("level", "c1"), ("level", "c2"), ("ranking",)],
}
MIXED = [  # events from several modules, then what audit makes of them
    ("stock", "take", "cup", 38), ("coupons", "discount", "spring", 33.3, "2026-03-01"), ("coupons", "discount", "five", 8.0, "2026-03-01"),
    ("coupons", "discount", "none", 8.0, "2026-03-01"), ("returns", "take_back", "l2", 1, "2026-03-03"), ("imports", "products", ["A b;1;c"]),
    ("orders", "place", "o6", "c1", "2026-03-07", {"cup": 1}), *(("audit", *call) for call in EVERYWHERE["audit"]),
    ("audit", "last", "placed"), ("notices", "low_stock"), ("loyalty", "ranking"), ("reports", "best"), ("reports", "table"),
]


def plain(x):
    """Numbers by value: 0 and 0.0 are the same, and so are 97.2 and 97.2000000001."""
    if isinstance(x, float):
        return int(x) if x == int(x) else round(x, 6)
    if isinstance(x, (list, tuple)):
        return type(x)(map(plain, x))
    return {k: plain(v) for k, v in x.items()} if isinstance(x, dict) else x


def main(folder, kit):
    sys.path.insert(0, folder)
    setup = importlib.import_module("depot.setup")
    store = importlib.import_module(kit + ".store")
    find = (lambda t: store.find(t)) if kit == "kit1" else (lambda t: list(store.find(t, order=None)))
    runs = {f"{name} ({label})": ([(name, *call) for call in calls], TABLES, settings)
            for label, settings in (("plain settings", PLAIN), ("typed settings", TYPED), ("other settings", OTHER))
            for name, calls in EVERYWHERE.items()}
    runs["several modules"] = (MIXED, TABLES, OTHER)
    runs["no tables"] = ([(name, *call) for name, calls in EVERYWHERE.items() for call in calls], {}, {})
    out = {}
    for label, (calls, tables, settings) in runs.items():
        setup.start(tables, settings)
        got = out[label] = []
        for name, function, *args in calls:
            shown = f"{name}.{function}({', '.join(map(repr, args))})"
            try:
                result = getattr(importlib.import_module(f"depot.{name}"), function)(*args)
                got.append([shown, repr(plain(result))])
            except Exception as exc:
                # Which error a missing record gives was an accident of kit1 (None["name"]).
                own = type(exc).__name__ == "NotEnough"
                got.append([shown, f"raises {exc}" if own else "raises an error"])
        got.append(["history()", repr(plain(setup.history()))])
        for table in ("products", "stock", "customers", "orders", "lines", "holidays"):
            try:
                got.append([f"the {table} table", repr(find(table))])
            except Exception:
                got.append([f"the {table} table", "[]"])
    print("\n@@" + json.dumps(out, ensure_ascii=True))


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
