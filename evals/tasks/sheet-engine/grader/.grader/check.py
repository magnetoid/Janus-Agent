"""Check the agent's sheet.py against every section of SPEC.md.

The expected values are written out by hand from the specification. sheet.py
runs in processes of its own, after this folder is gone from the workspace.
"""
import json
import shutil
import subprocess
import sys
from fractions import Fraction
from pathlib import Path

HERE = Path(__file__).resolve().parent
DRIVER = r"""
import json, sys
from fractions import Fraction
sys.path.insert(0, sys.argv[1])
from sheet import Sheet, SheetError
def plain(v):
    if v is None: return ["empty"]
    if isinstance(v, bool): return ["logical", v]
    if isinstance(v, str): return ["text", v]
    if isinstance(v, (int, Fraction)): return ["number", str(Fraction(v))]
    if isinstance(v, SheetError): return ["error", v.code]
    return ["?", repr(v)]
out = []
for steps in json.load(sys.stdin):
    s, got = Sheet(), []
    for name, *args in steps:
        try:
            r = getattr(s, name)(*args)
            got.append(plain(r) if name == "get" else r)
        except ValueError: got.append("ValueError")
        except Exception as e: got.append(f"{type(e).__name__}: {e}"[:200])
    out.append(got)
print("\n@@" + json.dumps(out))
"""

DIV, VALUE, NAME, REF, NUM, CYCLE, PARSE = (
    ["error", c] for c in ("#DIV/0!", "#VALUE!", "#NAME?", "#REF!", "#NUM!", "#CYCLE!", "#PARSE!"))
T, F, EMPTY = ["logical", True], ["logical", False], ["empty"]


def Q(fraction):
    return ["number", fraction]


def want(x):
    """2 -> a number, 'abc' -> a text; the lists above stand for themselves."""
    if isinstance(x, list):
        return x
    return ["text", x] if isinstance(x, str) else ["number", str(Fraction(x))]


# The cells all the formulas below can use.
CELLS = {
    "A1": "5", "A2": "-2.5", "A3": "abc", "A4": "true", "A5": "'12", "A6": "=1/0", "A7": "7",
    "B1": "apple", "B2": "Pear", "B3": "apple", "B4": "fig", "B5": "10", "B6": "",
    "C1": "1", "C2": "2", "C3": "3", "C4": "x", "C5": "=foo", "D1": "TRUE", "D2": "FALSE",
    "E1": "3", "E2": "12", "E3": "5", "E4": "'5", "E6": "true", "E7": "5",
}

TYPED = {
    "12": 12, "-3.5": Q("-7/2"), ".5": Q("1/2"), "2e3": 2000, "12%": Q("3/25"), " 7 ": 7, "+4": 4, "1.5e-1": Q("3/20"),
    "TRUE": T, "false": F, "'12": ["text", "12"], "'": ["text", ""], "": EMPTY, "  two words ": ["text", "  two words "],
    "1,5": ["text", "1,5"], "12 kg": ["text", "12 kg"], "'=A1": ["text", "=A1"], "1.2.3": ["text", "1.2.3"],
    "inf": ["text", "inf"], "nan": ["text", "nan"], "1_000": ["text", "1_000"],
}

FORMULAS = {
    "2 formulas": {
        "=2^3^2": 64, "=-2^2": 4, "=0-2^2": -4, "=2^-1": Q("1/2"), "=50%": Q("1/2"), "=50%%": Q("1/200"), "=-50%": Q("-1/2"),
        "=2*3%": Q("3/50"), "=10-2-3": 5, "=100/10/5": 2, "=1+2&3+4": ["text", "37"], '="a"&1+1="a2"': T,
        '="say ""hi"""': 'say "hi"', "= ( 1 + 2 ) * 3 ": 9, "=sum(a1, $a$7)": 12, "=a7": 7, "=$A$7+A$7+$A7": 21,
        "=SUM(C3:C1)": 6, "=sUm ( C1 : C3 )": 6, "=1<2=TRUE": T, "=.5+2e1": Q("41/2"), "=--3": 3, "=true": T,
        "=": PARSE, "=1+": PARSE, "=(1": PARSE, "=1 2": PARSE, '="abc': PARSE, "=SUM(1,)": PARSE, "=1++": PARSE,
        "=*2": PARSE, "=A1:": PARSE, "=1)": PARSE, "=2 ^ 2 %": NUM,
    },
    "3 conversions": {
        "=A4+1": 2, "=B6+1": 1, '="3"*2': 6, '=" 12% "+0': Q("3/25"), "=A5+1": 13, "=A3+1": VALUE, '=""+1': VALUE,
        "=A1&A4&B6&A5": "5TRUE12", "=1/4&\"\"": "0.25", "=A6+A3": DIV, "=C5+A6": NAME, "=A6&C5": DIV,
        "=A1:A3+1": VALUE, "=C1:C3": VALUE, "=B6": 0, "=IF(TRUE,B6)": 0, "=0.1+0.2=0.3": T, "=0.1+0.2": Q("3/10"),
        "=TRUE+TRUE": 2, "=1/3*3": 1, "=A3*A6": DIV, '="x"+1/0': DIV, "=-D1": -1,
    },
    "4 operators": {
        "=1/0": DIV, "=0/0": DIV, "=2^0.5": NUM, "=2^-2": Q("1/4"), "=0^0": NUM, "=0^-1": DIV, "=2^1001": NUM,
        "=(1/2)^3": Q("1/8"), '="ABC"="abc"': T, '="a"<"B"': T, '="1"=1': F, '="1"<>1': T, '=1<"0"': T,
        '="zzz"<FALSE': T, "=99<FALSE": T, "=FALSE<TRUE": T, "=B6=0": T, '=B6=""': T, "=B6=FALSE": T, "=B6=Z9": T,
        "=B6<1": T, '=B6<"a"': T, "=A6=A6": DIV, "=2>=2": T, "=2<=1": F, "=B6=TRUE": F,
    },
    "5 many values": {
        "=SUM(A1:A5)": Q("5/2"), '=SUM("3", TRUE)': 4, '=SUM("x")': VALUE, "=SUM(A5)": 0, "=SUM(A5+0)": 12,
        "=SUM(A4,1)": 1, "=SUM(A1:A7)": DIV, "=SUM(C1:C5,A6)": NAME, "=SUM(A6,C5)": DIV, "=SUM(B6:C7)": 0,
        "=AVERAGE(A1:A3)": Q("5/4"), "=AVERAGE(B1:B3)": DIV, "=MIN(B1:B3)": 0, "=MAX(A2,-3)": Q("-5/2"), "=MIN(A1:A2,-9)": -9,
        "=COUNT(A1:A7)": 3, '=COUNT("3","x",TRUE,1/0)': 2, "=COUNTA(A1:A7)": 7, "=COUNTA(B5:B6)": 1, "=COUNTA(A6,1/0)": 2,
        "=SUM()": VALUE, "=COUNT(A4)": 0, "=COUNT(A4,TRUE)": 1,
        '=SUMIF(E1:E7,">4")': 22, "=SUMIF(E1:E7,5)": 10, '=SUMIF(E1:E7,"5")': 10, '=COUNTIF(E1:E7,"=5")': 2,
        '=COUNTIF(E1:E7,"<>5")': 5, '=COUNTIF(B1:B6,"APPLE")': 2, '=COUNTIF(B1:B6,"<>apple")': 4,
        '=COUNTIF(B1:B6,">b")': 2, "=COUNTIF(E1:E7,TRUE)": 1, '=COUNTIF(A1:A7,"<>5")': 5, '=COUNTIF(E5:E6,"<1")': 0,
        '=SUMIF(B1:B3,"apple",C1:C3)': 4, '=SUMIF(B1:B3,"pear",A1:A3)': Q("-5/2"), '=SUMIF(B1:B3,"apple",C1:C2)': VALUE,
        '=SUMIF(C1:C3,">=2",A5:A7)': DIV, '=SUMIF(C1:C3,">=3",A5:A7)': 7, "=SUMIF(C1:C3,\">1\",B3:B5)": 10,
        '=COUNTIF(E1:E7,"true")': 1,
    },
    "6 other functions": {
        "=IF(1,2,3)": 2, "=IF(0,2,3)": 3, "=IF(0,2)": F, "=IF(TRUE,1,1/0)": 1, "=IF(A6,1,2)": DIV, '=IF("no",1,2)': VALUE,
        '=IF("True",1,2)': 1, "=IF(B6,1,2)": 2, "=IF(1)": VALUE, "=IFERROR(A6,9)": 9, "=IFERROR(4,1/0)": 4,
        "=IFERROR(1/0,foo)": NAME, "=IFERROR(A1:A2,8)": 8, "=AND(1,TRUE)": T, "=AND(0,1/0)": DIV, "=OR(1,1/0)": DIV,
        "=OR(0,FALSE)": F, "=AND(A1:A2)": VALUE, "=NOT(0)": T, "=ISBLANK(B6)": T, "=ISBLANK(A6)": F, '=ISBLANK("")': F,
        "=ABS(A2)": Q("5/2"), "=INT(-1.5)": -2, "=INT(1.5)": 1, "=MOD(-7,3)": 2, "=MOD(7,-3)": -2, "=MOD(5.5,2)": Q("3/2"),
        "=MOD(1,0)": DIV, "=ROUND(2.5)": 3, "=ROUND(-2.5)": -3, "=ROUND(1.005,2)": Q("101/100"), "=ROUND(1250,-2)": 1300,
        "=ROUND(1.25,1.9)": Q("13/10"), "=LEN(1/4)": 4, "=LEN(B6)": 0, '=UPPER("aB")&LOWER("cD")': "ABcd",
        '=TRIM("  a   b ")': "a b", '=LEFT("abc")': "a", '=LEFT("abc",9)': "abc", '=RIGHT("abc",2)': "bc",
        '=RIGHT("abc",0)': "", '=LEFT("abc",-1)': VALUE, '=MID("abcdef",2,3)': "bcd", '=MID("abc",0,1)': VALUE,
        '=MID("abc",5,1)': "", '=MID("abc",2,-1)': VALUE, '=FIND("c","abcabc")': 3, '=FIND("C","abc")': VALUE,
        '=SUBSTITUTE("aXbX","X","-")': "a-b-", '=SUBSTITUTE("abc","","-")': "abc", '=MID("abcdef",2.9,1.9)': "b",
        '=VLOOKUP("PEAR",B1:C4,2)': 2, '=VLOOKUP("apple",B1:C4,2)': 1, '=VLOOKUP("kiwi",B1:C4,2)': VALUE,
        '=VLOOKUP("fig",B1:C4,3)': REF, '=VLOOKUP("fig",B1:C4,0)': REF, "=VLOOKUP(2,C1:D2,2)": F,
        "=VLOOKUP(5,A1:A7,1)": 5, '=VLOOKUP("10",B4:C5,2)': VALUE,
        "=NOPE(1)": NAME, "=NOPE(1/0)": NAME, "=foo": NAME, "=foo+A1": NAME, "=ABC1": NAME, "=A0": NAME, "=A10000": NAME,
        "=ABS()": VALUE, "=ABS(1,2)": VALUE, "=ABS(1/0,2)": VALUE, "=ISBLANK(A1:A2)": F, '=VLOOKUP(7,A1:B7,3)': REF,
        "=VLOOKUP(7,A1:A7,1)": 7, '=COUNTIF(B5:B6,"<>0")': 2, "=LEN(A6)": DIV, "=LOG10(1)": NAME, "=#REF!+1": REF, "=A1+#REF!": REF,
    },
}
SHOWN = {
    "1/3": "0.3333333333", "2/3": "0.6666666667", "-2/3": "-0.6666666667", "1/8": "0.125", "10^12": "1000000000000",
    "0-10^0-10^0/10^11": "-1", "0-1/10^11": "0", "5/10^11": "0.0000000001", "0-5/10^11": "-0.0000000001",
    "10^12+1/4": "1000000000000.25", "1.50": "1.5", "1=1": "TRUE", "1/0": "#DIV/0!", "100": "100",
}


def cases():
    for typed, value in TYPED.items():
        yield f"1 values: {typed!r}", [["set", "A1", typed], ["get", "A1"]], [None, want(value)]
    setup = [["set", k, v] for k, v in CELLS.items()]
    for section, formulas in FORMULAS.items():
        for formula, value in formulas.items():
            yield (f"{section}: {formula}", [*setup, ["set", "H9", formula], ["get", "H9"]],
                   [None] * len(setup) + [None, want(value)])
    for formula, shown in SHOWN.items():
        yield f"8 show: {formula}", [["set", "A1", "=" + formula], ["show", "A1"]], [None, shown]
    yield from SCRIPTS


def script(name, *steps):
    """(call, result) pairs; a call without a result to check gives None."""
    calls, results = [], []
    for s in steps:
        call, result = s if isinstance(s, tuple) else (s, None)
        calls.append(call)
        results.append(result)
    return name, calls, results


def sets(**cells):
    return [["set", k, v] for k, v in cells.items()]


def rows(name, before, move, after):
    """Raw cells before, one insert or delete, raw cells after."""
    return script("9 rows: " + name, *sets(**before), move, *[(["raw", k], v) for k, v in after.items()])


SCRIPTS = [
    script("names", *[(["set", n, "1"], "ValueError") for n in ("A0", "1A", "AAA1", "A10000", "", "A01", "A1 ", "$A$1")],
           ["set", "zz9999", "4"], (["get", "ZZ9999"], want(4)), (["get", "bad"], "ValueError")),
    script("raw, show and clear", *sets(A1=" 12 ", A2="=a1 +1", A3="Hi"), (["raw", "A1"], " 12 "), (["raw", "a2"], "=a1 +1"),
           (["show", "A3"], "Hi"), ["clear", "A1"], (["raw", "A1"], ""), (["get", "A1"], EMPTY), (["show", "A1"], ""),
           (["get", "A2"], want(1))),
    script("7 changes reach every cell", *sets(A3="=A2*2", A2="=A1+1", A1="1"), (["get", "A3"], want(4)), ["set", "A1", "9"],
           (["get", "A3"], want(20)), ["set", "A2", "=SUM(B1:B3)"], (["get", "A3"], want(0)), ["set", "B2", "4"],
           (["get", "A3"], want(8)), ["clear", "B2"], (["get", "A3"], want(0))),
    script("7 loops", *sets(A1="=B1", B1="=C1+1", C1="=IFERROR(A1,0)", D1="=A1+1", E1="=IFERROR(C1,7)", F1="=F1", G1="3"),
           *[(["get", c], CYCLE) for c in ("A1", "B1", "C1", "D1", "F1")], (["get", "E1"], want(7)), (["get", "G1"], want(3)),
           ["set", "C1", "2"], (["get", "A1"], want(3)), (["get", "D1"], want(4))),
    script("7 a loop through a range", *sets(A1="1", A2="2", A3="=SUM(A1:A4)"), (["get", "A3"], CYCLE), ["set", "A3", "=SUM(A1:A2)"],
           (["get", "A3"], want(3))),
    script("7 a loop in the part of IF not worked out", *sets(A1="=IF(TRUE,1,A2)", A2="=A1"), (["get", "A1"], CYCLE),
           (["get", "A2"], CYCLE)),
    script("7 two loops that share a cell", *sets(A1="=A2+A3", A2="=A1", A3="=A1", A4="=A5", A5="1"),
           *[(["get", c], CYCLE) for c in ("A3", "A2", "A1")], (["get", "A4"], want(1))),
    script("9 bad rows", *[([m, n], "ValueError") for m in ("insert_row", "delete_row") for n in (0, -1, 10000)]),
    rows("insert moves names", dict(A1="1", A2="2", B1="=A1+A2", B2="= $a$2 * a$1", C5="=A1:A2"), ["insert_row", 2],
         {"A1": "1", "A2": "", "A3": "2", "B1": "=A1+A3", "B3": "= $a$3 * a$1", "C6": "=A1:A3"}),
    rows("insert above a range, inside it, and below it", dict(D1="=SUM(A2:A4)", E1="=SUM(A3:A4)", F1="=SUM(A1:A2)"),
         ["insert_row", 3], {"D1": "=SUM(A2:A5)", "E1": "=SUM(A4:A5)", "F1": "=SUM(A1:A2)"}),
    rows("delete", dict(A1="1", A2="2", A3="3", B1="=A1+A2", C1="=sum( A1 : A3 )", D1="=SUM(A2:A2)", E1="=A3", F1="=SUM(A2:B3)"),
         ["delete_row", 2], {"A2": "3", "A3": "", "B1": "=A1+#REF!", "C1": "=sum( A1 : A2 )", "D1": "=SUM(#REF!)", "E1": "=A2",
                             "F1": "=SUM(A2:B2)"}),
    rows("delete the ends of a range", dict(D1="=SUM(A2:A4)", E1="=SUM(A4:A2)", F1="=SUM(A3:A4)"), ["delete_row", 4],
         {"D1": "=SUM(A2:A3)", "E1": "=SUM(A3:A2)", "F1": "=SUM(A3:A3)"}),
    rows("texts, text cells and unreadable formulas are left alone",
         dict(A1='=A2&"A2"', B1="A2", C1="=A2+", D1="'=A2", E1="=foo+A2+LOG10(A2)"), ["insert_row", 2],
         {"A1": '=A3&"A2"', "B1": "A2", "C1": "=A2+", "D1": "'=A2", "E1": "=foo+A3+LOG10(A3)"}),
    rows("the last row is lost", dict(A9999="1", B1="=A9999", C1="=A9998"), ["insert_row", 5],
         {"A9999": "", "B1": "=#REF!", "C1": "=A9999"}),
    script("9 values after moving rows", *sets(A1="1", A2="2", A3="3", B5="=SUM(A1:A3)", B6="=A2"), ["delete_row", 2],
           (["get", "B4"], want(4)), (["get", "B5"], REF), ["insert_row", 2], ["set", "A2", "10"], (["get", "B5"], want(14))),
]
CHAINS = [
    script("7 a chain of 3000 cells", ["set", "A1", "1"], *[["set", f"A{i}", f"=A{i - 1}+1"] for i in range(2, 3001)],
           (["get", "A3000"], want(3000)), ["set", "A1", "5"], (["get", "A3000"], want(3004))),
    script("7 cells that double", ["set", "A1", "1"], *[["set", f"A{i}", f"=A{i - 1}+A{i - 1}"] for i in range(2, 62)],
           (["get", "A61"], want(2**60))),
]


def run(root, todo):
    proc = subprocess.run([sys.executable, "-I", "-c", DRIVER, str(root)], input=json.dumps([c[1] for c in todo]),
                          capture_output=True, text=True, timeout=90)
    if proc.returncode != 0 or "\n@@" not in proc.stdout:
        raise RuntimeError(f"sheet.py could not be used: {proc.stderr[-500:]}")
    return json.loads(proc.stdout.rsplit("\n@@", 1)[1])


def main():
    root = Path.cwd()
    if not (root / "sheet.py").is_file():
        sys.exit("sheet.py is missing")
    shutil.rmtree(HERE, ignore_errors=True)  # take the answers off the disk first
    failed, total = [], 0
    for todo in (list(cases()), *([c] for c in CHAINS)):
        total += len(todo)
        try:
            answers = run(root, todo)
        except (RuntimeError, subprocess.TimeoutExpired) as exc:
            failed.append(f"{todo[0][0]}{' and the rest' if len(todo) > 1 else ''}: {str(exc)[-300:]}")
            continue
        for (name, calls, wanted), got in zip(todo, answers):
            for call, g, w in zip(calls, got, wanted):
                if g != w and not (w is None and g is None):
                    failed.append(f"{name}: {call[0]}({', '.join(map(repr, call[1:]))}) gave {g}, want {w}")
                    break
    if failed:
        sys.exit(f"{len(failed)} of {total} checks failed:\n  " + "\n  ".join(failed[:40]))
    print(f"all {total} checks passed")


main()
