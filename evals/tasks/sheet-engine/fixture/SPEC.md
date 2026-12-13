# The sheet engine

`sheet.py` has one class, `Sheet`:

```python
s = Sheet()
s.set("A1", "12")          # what a person types into a cell
s.set("A2", "=A1*2 + 1")
s.get("A2")                # the value: 25
s.show("A2")               # the value as text: "25"
s.raw("A2")                # what was typed: "=A1*2 + 1"; "" for an empty cell
s.clear("A1")              # empties a cell
s.insert_row(1)            # section 9
s.delete_row(1)
```

Cells have names such as `A1` and `BC20`: column letters (`A` to `ZZ`) and a
row from 1 to 9999, without leading zeros. Names in method calls and in
formulas may be lower case. A method called with a bad name raises
`ValueError`.

## 1. Values

A value is one of:

| kind | in Python | typed as |
|------|-----------|----------|
| number | `Fraction` or `int` | `12`, `-3.5`, `.5`, `2e3`, `12%` |
| text | `str` | anything else |
| logical | `bool` | `true`, `FALSE` (any case) |
| empty | `None` | a cell that was never set, or was cleared or set to `""` |
| error | `SheetError` | only from formulas |

Arithmetic is exact, so `=0.1+0.2` is three tenths. `get` may return a whole
number as an `int` or as a `Fraction`.

Typed numbers may have spaces around them, a sign, and one `%` at the end,
which divides by 100. Text starting with `'` is always text, without that
`'`: `'12` is the text `12`. Text is kept as typed, spaces included.

`SheetError` is a class in `sheet.py` with the attribute `code`. Two errors
with the same code are equal. The codes are `#DIV/0!`, `#VALUE!`, `#NAME?`,
`#REF!`, `#NUM!`, `#CYCLE!` and `#PARSE!`.

## 2. Formulas

Anything starting with `=` is a formula. It has:

- numbers (`12`, `.5`, `2e3`), texts in double quotes, where `""` stands for
  one quote (`"say ""hi"""`), and `TRUE` / `FALSE`;
- cell names, also with `$` as in `$A$1` (see section 9), and ranges `A1:B3`,
  whose corners can be given in any order;
- operators and parentheses, and function calls, with arguments separated by
  `,`. Function names may be in any case. Spaces are allowed between any two
  of these parts.

The operators, from the strongest to the weakest:

1. `-x`, `+x` (before a value)
2. `x%`
3. `^`
4. `*` `/`
5. `+` `-`
6. `&`, which joins texts
7. `=` `<>` `<` `>` `<=` `>=`

Operators of one level work from left to right, `^` too: `=2^3^2` is 64. A
minus sign binds more strongly than `^`: `=-2^2` is 4, while `=0-2^2` is -4.

A formula that can't be read gives `#PARSE!`. `set` never raises because of a
bad formula.

## 3. Conversions

**To a number**, for arithmetic, `^` and `%`: empty is 0, `TRUE` is 1, `FALSE`
is 0. Text that could be typed as a number (section 1) becomes that number;
any other text, the empty text `""` too, gives `#VALUE!`.

**To text**, for `&` and text functions: as `show` prints it (section 8).
Empty is the empty text.

**To a logical**, for conditions: a number is true unless it is 0, empty is
false, the texts `true` and `false` count in any case, and other text gives
`#VALUE!`.

**Errors** pass through: an operator or function that uses an error gives that
error. With two, the left one wins. All values that an operator uses are
worked out before any is converted, so `="x"+1/0` is `#DIV/0!`. Sections 5 and
6 name the exceptions.

A range where a single value is needed gives `#VALUE!`. So does a formula that
is only a range, such as `=A1:A3`.

A formula whose result is an empty cell gives 0: `=A1` is 0 when A1 is empty.

## 4. Operators

- `x/0` is `#DIV/0!`.
- `x^y` needs a whole `y`, otherwise `#NUM!`; a negative `y` is allowed;
  `0^0` is `#NUM!`, and 0 to a negative power is `#DIV/0!`. A `y` above 1000
  or below -1000 is `#NUM!`.
- Comparing: numbers by size; texts without regard to case; `FALSE` is less
  than `TRUE`. Different kinds are never equal, and are ordered number < text
  < logical. An empty cell compared with a number counts as 0, with a text as
  `""`, with a logical as `FALSE`, and equals another empty cell. Nothing is
  converted: `="1"=1` is `FALSE`.

## 5. Functions over many values

`SUM`, `AVERAGE`, `MIN`, `MAX`, `COUNT`, `COUNTA` take one or more arguments,
each a value or a range.

- In a **range**, and for an argument that is just a **cell name**, only
  numbers count. Texts, logicals and empty cells are skipped, texts that look
  like numbers too.
- Any **other argument** is converted to a number, so `=SUM("3", TRUE)` is 4.
- An error anywhere is the result. The first one wins: arguments from left to
  right, and a range row by row.
- `AVERAGE` of no numbers is `#DIV/0!`; `MIN` and `MAX` of none are 0.
- `COUNT` counts numbers. It doesn't pass errors on: they just don't count,
  and neither does an argument that can't be converted.
- `COUNTA` counts everything that isn't empty, errors included.

`SUMIF(range, condition)` and `COUNTIF(range, condition)`: the condition is a
value. If it is a text starting with `=`, `<>`, `<`, `>`, `<=` or `>=`, the
rest is compared with each cell as that operator would (section 4), and is
read as if typed into a cell (so `">5"` compares with the number 5). Any other
condition means "equal to", and a text is again read as if typed. Cells of
another kind than the condition match only with `<>`, and so do empty cells,
whatever the condition is (`"<>0"` counts them). Cells with errors never
match.
`SUMIF(range, condition, sums)` adds up the cells of `sums` at the same places
as the matching cells; ranges of different shape give `#VALUE!`. `SUMIF` adds
only numbers, and an error among the cells it would add is its result.

## 6. Other functions

| function | gives |
|----------|-------|
| `IF(c, a, b)` | a if c is true, otherwise b. `b` may be left out: then `FALSE`. Only the chosen one is worked out. |
| `IFERROR(x, y)` | x, or y if x is an error |
| `AND(...)`, `OR(...)` | one or more single values as logicals. All are worked out, and an error wins. |
| `NOT(x)` | the opposite |
| `ISBLANK(x)` | whether x is an empty cell; `FALSE` for anything else, errors and ranges too |
| `ABS(x)`, `INT(x)` | without its sign; rounded down, so `INT(-1.5)` is -2 |
| `MOD(x, y)` | `x - y * INT(x/y)`, so the sign is that of y; y 0 gives `#DIV/0!` |
| `ROUND(x, n)` | rounded to n decimals, halves away from 0. `n` may be negative or left out (0). A fraction of n is cut off. |
| `LEN(t)`, `UPPER(t)`, `LOWER(t)` | as their names say |
| `TRIM(t)` | without spaces at both ends, and single spaces inside |
| `LEFT(t, n)`, `RIGHT(t, n)` | the first or last n characters; `n` may be left out (1); below 0 is `#VALUE!` |
| `MID(t, start, n)` | n characters from `start`, which counts from 1; start below 1 or n below 0 is `#VALUE!` |
| `FIND(what, t)` | where `what` first is in t, from 1; case matters; `#VALUE!` if it isn't there |
| `SUBSTITUTE(t, old, new)` | every `old` replaced; an empty `old` changes nothing |
| `VLOOKUP(x, range, n)` | looks for x down the range's first column and gives the cell of that row in column n, from 1. Equal as in section 4; a cell with an error there is skipped. n below 1 or beyond the range is `#REF!`, found or not; not found is `#VALUE!`. |

An unknown function is `#NAME?`, and so is a name that is not a cell, such as
`=foo`. A wrong number of arguments is `#VALUE!`. Both hold even if an argument
is an error. `n` and `start` are cut to whole numbers where the table doesn't
say otherwise.

## 7. Working things out

Changing a cell changes every value that depends on it. The order in which the
cells are set doesn't matter.

A cell that depends on itself, directly or through others, is `#CYCLE!`, and
so is every cell of that loop. A cell outside the loop that uses one of them
gets the error the usual way (so `IFERROR` can catch it there, but not inside
the loop). A cell depends on every cell and range its formula names, also in
the part of an `IF` that isn't worked out.

Chains may be long: 3000 cells that each add 1 to the one before must work,
and so must a sheet in which each of 60 cells adds the one before it to
itself.

## 8. `show`

- A whole number is shown without a point. Others are shown with up to 10
  decimals, rounded with halves away from 0, without zeros at the end: one
  third is `0.3333333333`. What rounds to nothing is `0`, never `-0`. There is
  no exponent.
- Logicals are `TRUE` and `FALSE`, an error is its code, an empty cell is the
  empty text, and text is itself.

## 9. Inserting and deleting rows

`insert_row(n)` makes an empty row n: the cells of row n and below move down.
`delete_row(n)` removes row n, and those below move up. Formulas everywhere
are rewritten so that they still name the same cells:

- a cell name whose row moved gets the new row, with its `$` signs kept. `$`
  has no other effect;
- a name of a deleted cell becomes `#REF!` in the formula, which then gives
  `#REF!`: `=A1+A2` becomes `=A1+#REF!`;
- a range grows when a row is inserted inside it (below its first row, up to
  its last), and shrinks when one of its rows is deleted. When its only row is
  deleted it becomes `#REF!`.

Only the names change: `raw` gives the rest of the formula as it was typed,
spaces and letter case included (and the column letters of a changed name as
typed, too). Texts in quotes are never touched, nor are formulas that can't be
read. `#REF!` can also be typed in a formula. A row pushed beyond 9999 is
lost, and names of its cells become `#REF!`.

`n` must be a row from 1 to 9999, otherwise `ValueError`.
