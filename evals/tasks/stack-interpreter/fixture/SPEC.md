# Stak: a small stack language

`python stack.py <file>` runs the Stak program in `<file>` (UTF-8 text).
Use only the Python standard library (Python 3.11+).

A program works on one stack of integers. Integers have no size limit.

## 1. Running a program

Running a program has two phases:

1. **Check.** The whole file is read and checked for the syntax errors of
   section 9. If there is one, the first one (in source order, see sec. 9) is
   reported and **nothing** is run: there is no other output.
2. **Run.** The top-level code runs from the start of the file to its end.
   Output is written to stdout as it is produced. A run-time error (sec. 9)
   stops the program; output written before it stays.

When the program ends without an error, `stack.py` exits with status 0.
Whatever is left on the stack is ignored.

If `stack.py` is not given exactly one argument, or the file can't be read, it
prints `usage: python stack.py <file>` to stderr and exits with status 3.

## 2. Tokens, lines and comments

A program is a sequence of **tokens**: maximal runs of characters that are not
whitespace (space, tab, `\r`, `\n`). Lines end with `\n`; a `\r` before it is
just whitespace. Lines are numbered from 1. A token's line is the line it
starts on.

Tokens are case-sensitive: `DUP` is not `dup`.

Comments:

- `\` (a token on its own) starts a comment that runs to the end of its line.
- `(` (a token on its own) starts a comment that ends at the next `)`
  character, wherever it is: on a later line, or in the middle of a token.
  Scanning continues right after that `)`. If there is no `)`, that is the
  syntax error `unterminated comment`.

Only the tokens `\` and `(` start comments: `(foo` and `x\` are ordinary
tokens. Comments are skipped completely: everywhere below, "the next token"
means the next token that is not part of a comment.

## 3. Numbers

A token that is an optional `-` followed by one or more ASCII digits (`42`,
`-7`, `007`, `-0`) pushes that integer. Anything else (`+5`, `1.5`, `0x10`)
is a word.

## 4. Built-in words

The stack effect `( before -- after )` shows the top of the stack on the
right. A word that needs more values than the stack holds causes the run-time
error `stack underflow in <word>`.

| Word  | Effect                   | Meaning |
|-------|--------------------------|---------|
| `+`   | `( a b -- a+b )`         | |
| `-`   | `( a b -- a-b )`         | |
| `*`   | `( a b -- a*b )`         | |
| `/`   | `( a b -- q )`           | quotient, truncated toward zero: `7 2 /` is 3, `-7 2 /` is -3, `7 -2 /` is -3 |
| `mod` | `( a b -- r )`           | remainder with the sign of `a`, so that `a = b*q + r`: `-7 2 mod` is -1, `7 -2 mod` is 1 |
| `dup` | `( a -- a a )`           | |
| `drop`| `( a -- )`               | |
| `swap`| `( a b -- b a )`         | |
| `over`| `( a b -- a b a )`       | |
| `rot` | `( a b c -- b c a )`     | |
| `=` `<>` `<` `>` `<=` `>=` | `( a b -- flag )` | compares `a` with `b`; pushes 1 if true, 0 if false |
| `.`   | `( a -- )`               | prints `a` in decimal, then a newline |
| `cr`  | `( -- )`                 | prints a newline |
| `.s`  | `( -- )`                 | prints `<n>` (the depth), then each value from bottom to top, separated by single spaces, then a newline: `<3> 1 2 3`, or `<0>` when empty. The stack is unchanged. |
| `i`   | `( -- n )`               | pushes the index of the innermost running `do` loop (sec. 6). Outside any running loop it is the run-time error `i outside loop`. |

`/` and `mod` by zero is the run-time error `division by zero`. A word pops
its inputs only once it knows it can run; for errors the stack's state
afterwards does not matter, since the program stops.

## 5. Printing text

The token `."` prints text. The text starts after the single whitespace
character that follows `."` and ends just before the next `"` **on the same
line** (if that whitespace character is the line's `\n`, there is no such
`"`). The text is printed exactly as written (spaces included) with no
newline after it, each time the `."` runs. Scanning continues right after the
closing `"`, so `." hi"cr` is `." hi"` followed by the token `cr`.

If there is no `"` later on the same line (or `."` is the last thing in the
file), that is the syntax error `unterminated string`. Inside the text, `(`,
`)` and `\` have no special meaning. Tested programs print only ASCII text.

## 6. Control flow

Control words nest freely, inside definitions and at top level.

- `if ... then` and `if ... else ... then`: `if` pops a flag. If it is not
  zero, the part after `if` runs; otherwise the `else` part (if there is one).
  Running continues after `then`.
- `begin ... until`: runs the body, then `until` pops a flag; if it is zero,
  the body runs again, otherwise the loop ends.
- `do ... loop`: `do` pops `start` (the top) and then `limit`
  (`( limit start -- )`). The body runs once for each index from `start` up
  to `limit - 1`, in order; `i` gives the current index. If `start >= limit`
  the body does not run at all. Changing the stack inside the body does not
  change the index or the limit.

`i` refers to the innermost `do` loop that is running at that moment, even if
`i` is used inside a word that the loop body calls.

## 7. Defining words

`: name body ;` defines the word `name`. The token after `:` is the name. A
definition takes effect when the run reaches it, so a word can't be used
before the place where it is defined runs; the body runs each time the word
is used.

- Words are looked up when they **run**, not when they are defined: a body can
  use a word that is defined later, a word can call itself (recursion), and
  redefining a word changes what every caller does from then on.
- A user-defined word hides a built-in word of the same name from the point
  it is defined. Control words, `:`, `;` and `."` can't be redefined (see
  `invalid name`).
- A word that is never defined is the run-time error `unknown word: <word>`,
  raised only when that token runs. A body that mentions an unknown word is
  fine as long as that part never runs.
- Tested programs never have more than 500 word calls in progress at once.

Definitions can't nest, and `:` may only appear at top level, outside every
control structure.

## 8. Errors

Every error prints one line to **stderr**:

```
error: line <N>: <message>
```

where `<N>` is the line of the token named below. Then `stack.py` exits with
the status shown. Nothing else is written to stderr.

Run-time errors (exit status **1**); `<N>` is the line of the token that ran:

| Message | When |
|---------|------|
| `stack underflow in <word>` | a built-in word, `if`, `until` or `do` needs more values than the stack holds; `<word>` is that token (`dup`, `if`, ...) |
| `unknown word: <word>` | a token runs that is neither a number nor a defined word |
| `division by zero` | `/` or `mod` with `b = 0` |
| `i outside loop` | `i` runs while no `do` loop is running |

## 9. Syntax errors

Syntax errors exit with status **2**, before anything runs. The checker
reads the tokens from the start of the file and reports the first problem it
meets:

| Message | When; `<N>` is the line of |
|---------|------|
| `unterminated comment` | a `(` with no `)` after it; the `(` |
| `unterminated string` | a `."` with no closing `"` on its line; the `."` |
| `unterminated definition` | the file ends inside a definition (after any `unmatched` error below); the `:` |
| `nested definition` | a `:` inside a definition or inside a control structure; that `:` |
| `invalid name: <name>` | the token after `:` is a number or one of `: ; ." if else then begin until do loop`; the name token |
| `unexpected ;` | a `;` outside a definition; the `;` |
| `unmatched <word>` | see below; the token named |

`unmatched` errors: `then`, `else`, `until` and `loop` must close the
innermost open structure (`if`, `if`, `begin` and `do` respectively; an
`if` takes at most one `else`). A closing word that does not is
`unmatched <closing word>`, e.g. `unmatched loop`. When the `;` that ends a
definition, or the end of the file, is reached while structures are still
open, the error is `unmatched <opening word>` for the innermost open one,
e.g. `unmatched if`. A `;` outside a definition is always `unexpected ;`.

A `:` with no token after it is `unterminated definition`.

## 10. Examples

`examples/` holds example programs. For each `NAME.stk`, `NAME.out` is the
exact expected stdout. `examples/errors.stk` ends in a run-time error: its
stdout is `errors.out`, and it writes `errors.err` to stderr and exits with
status 1.
