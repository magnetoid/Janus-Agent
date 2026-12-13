# sift

`sift` runs a pipeline over records and prints the result:

    python sift.py PIPELINE.sift

It needs only Python 3.11. Paths in a pipeline are relative to the current
directory. Errors print `sift: line N: ...` and exit with status 1.

A pipeline has one stage per line. Each stage takes all the records of the one
before it. Blank lines and lines starting with `#` are ignored.

## Stages

| stage | what it does |
|-------|--------------|
| `from FILE FILE ...` | reads `.csv` (with a header line) or `.jsonl` files, one after the other |
| `keep CONDITION` / `drop CONDITION` | keeps or drops the records for which the condition holds |
| `let NAME = VALUE` | adds a field, or replaces one |
| `pick NAME, NAME` | keeps only these fields, in this order |
| `sort NAME, -NAME` | sorts by the first field, then the next; `-` means descending |
| `group NAME, NAME : NAME = AGGREGATE, ...` | one record per combination of the fields before the `:` |
| `join FILE on NAME` | adds the other fields of the record in FILE with the same NAME |
| `limit N` / `limit N per NAME, NAME` | the first N records, or the first N of each combination |
| `to csv` / `to jsonl` | how to print the result; `csv` if there is no `to` |

Details:

- `sort` keeps the order of equal records. Records without a value come last,
  also when descending. Numbers sort before text.
- `group` gives the groups in the order in which each first appears. Its output
  has only the fields before the `:` and the aggregates.
- `join` keeps every record. If FILE has no match, the added fields are empty;
  if it has several, the first one counts. An added field replaces a field of
  the same name.

## Values

A value is a number, a text or **empty**. Everything read from a CSV file is
text, also when it looks like a number; an empty cell is empty. Numbers in
`.jsonl` files are numbers.

- Names are lower case letters, digits and `_`. Text is written `'like this'`;
  there is no way to write a `'` inside it.
- `+ - * /` work on numbers. `+` also joins two texts. Anything with an empty
  value is empty, and so is dividing by zero.
- `=`, `!=`, `<`, `>`, `<=`, `>=` compare two numbers or two texts. **A number
  and a text are never equal, and `<` or `>` between them is simply false**:
  `price > 100` drops every record of a CSV file unless you write
  `num(price) > 100`. An empty value equals only another empty value.
- `and`, `or`, `not` combine comparisons. Both sides are always worked out.

Arithmetic is exact decimal. Numbers are printed without trailing zeros: 2.50
is printed as `2.5`.

## Functions

| function | gives |
|----------|-------|
| `num(x)` | the number in a text; empty if it isn't one |
| `text(x)` | a number as text, as it would be printed |
| `lower(x)`, `len(x)` | lower case; length |
| `cut(x, A, B)` | characters A up to, not including, B; the first is 0 |
| `round(x, N)` | rounded to N decimals, half up |
| `if(CONDITION, A, B)` | A or B; only the one chosen is worked out |
| `or_else(x, A)` | x, or A when x is empty |
| `row()` | the record's number in this stage, from 1 |
| `prev(x)` | what x was for the record before this one; empty for the first |
| `running(x)` | the sum of x so far, this record included; empty counts as 0 |

`prev` and `running` follow the order of the records at that stage, so sort
first. They don't start again for each group.

There is no way to write "empty" itself. `prev(x)` is empty on the first
record, and `num('')` is always empty.

## Aggregates

Used only in `group`: `count()` counts records and `count(x)` those where x is
not empty; `sum(x)`, `min(x)` and `max(x)` leave out empty values, and `sum` of
nothing is 0; `first(x)` and `last(x)` take the first and last record's value,
empty or not. Any value can stand inside the brackets, such as
`sum(num(price) * num(qty))`, but an aggregate can't be part of a larger value:
use a `let` after the `group`.

## Example

    # the three largest cities of each country
    from cities.csv
    let people = num(population)
    keep people > 0
    sort country, -people
    limit 3 per country
    pick country, name, people
