# brick

`brick` builds files from other files. It needs only Python 3.11 and reads a
file named `Brickfile` in the current directory.

    python brick.py TARGET [TARGET ...]   build these bricks (and what they need)
    python brick.py --list                list every brick and its dependencies

Every run rebuilds what it is asked for; there is no "up to date" check.
Errors print `brick: error: ...` and exit with status 1.

## The Brickfile

A Brickfile has two kinds of top-level lines, which start in column 1:

    let NAME := VALUE
    brick NAME <- DEP, DEP

Lines starting with `#` (after optional spaces) and blank lines are ignored.

### Variables

    let out := build
    let book := {out}/book.txt

`:=` (with a space on each side) is required. A variable is used as `{NAME}`
and is replaced when the line is read, so a variable can only use variables
defined above it. Using an unknown variable is an error. `{item}` and
`{stem}` are reserved (see "each" below).

### Bricks

    brick NAME
    brick NAME <- DEP, DEP

Brick names are lower case letters, digits and `-`, starting with a letter.
The bricks after `<-` are built first, in the order given, each at most once
per run. Dependencies are separated by commas. A dependency cycle is an error.

The lines that follow, indented by any amount, describe the brick. Each line
is a keyword and a value:

| keyword | meaning |
|---------|---------|
| `take PATH PATH ...` | input files, in order. May repeat; each `take` line adds more inputs. |
| `emit PATH` | the one file this brick writes. At most one per brick. |
| `via ACTION` | how to make the emit from the takes (see "Actions"). |
| `with KEY = VALUE` | a value for a `template` slot. May repeat. |
| `each PATTERN` | run the brick once per matching file (see "each"). |

A brick with no `via` and no `emit` is a group: it only builds its
dependencies. A brick with `via` must have an `emit`, and the other way round.

Paths are relative to the directory holding the Brickfile and use `/` on
every platform. Parent directories of an emit are created as needed.

A `take` path may be a pattern with `*`, `?`, `[...]` or `**`. It expands, when
the brick runs, to the matching files sorted by path; a pattern that matches
nothing is an error.

### Rules brick enforces before building anything

1. Every dependency must name a brick in the Brickfile.
2. There must be no dependency cycle.
3. Two bricks may not emit the same path, and a brick may not take its own emit.
4. If a brick takes a path that another brick emits, that other brick must be
   among its dependencies (directly or through other dependencies). brick
   never works this out for you: it reports the missing `<-` instead.

Rule 4 only sees literal paths. A take pattern, or a file made by an `each`
brick, must still be covered by a `<-`, or it won't exist yet when needed.

## Actions

| action | inputs | writes |
|--------|--------|--------|
| `copy` | exactly 1 | the input unchanged |
| `concat` | 1 or more | the inputs one after the other. An input that is not empty and does not end in a newline gets one added. |
| `sortlines` | 1 or more | every line of every input with surrounding spaces removed, blank lines and duplicates dropped, sorted (plain code-point order), one per line |
| `template` | exactly 1 | the input with every `[[key]]` slot replaced by the value of `with key = ...` |
| `manifest` | 1 or more | one line per input: its SHA-256 in hex, two spaces, its path as taken (after pattern expansion), in take order |

All files are read and written as UTF-8. Line endings are kept as they are.

### template

Slots are `[[key]]`: lower case letters, digits and `_`, no spaces inside the
brackets. Every slot in the template must have a `with` line, otherwise the
build fails. Extra `with` lines are ignored.

A `with` value is used as written, after variables are replaced. A value
starting with `@` is a path instead: the slot gets that file's whole contents,
including its final newline.

    brick title
      take  tpl/title.tpl
      emit  {out}/title.txt
      via   template
      with  name = Handbook
      with  intro = @src/intro.txt

## each

`each PATTERN` must be the first line of its brick. The brick runs once for
every file matching the pattern (sorted by path). On those runs, `{item}` is
the matched path and `{stem}` its file name without the extension. They can be
used in `take`, `emit` and `with` lines of that brick, and nowhere else.

    brick cards
      each  src/cards/*.txt
      take  tpl/card.tpl
      emit  {out}/cards/{stem}.html
      via   template
      with  title = {stem}
      with  body = @{item}

A brick that needs these outputs lists `cards` after `<-` and takes them with a
pattern such as `{out}/cards/*.html`.

## Example

    let out := build

    brick notes
      take  src/header.txt src/body.txt
      emit  {out}/notes.txt
      via   concat

    brick sums <- notes
      take  {out}/notes.txt
      emit  {out}/SUMS
      via   manifest

    brick all <- notes, sums

`python brick.py all` writes `build/notes.txt`, then `build/SUMS`.
