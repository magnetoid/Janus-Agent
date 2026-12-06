# summarize.py: log folder report

`python summarize.py <folder>` reads the log files in `<folder>` and prints one
JSON object (the report) to stdout, then exits with status 0. Use only the
Python standard library (Python 3.11+).

If it is not given exactly one argument, or the argument is not an existing
directory, it prints `usage: summarize.py <folder>` to stderr and exits with
status 2.

## 1. Which files are read

Only regular files directly inside `<folder>` are read. Subfolders and their
contents are ignored. A file's format comes from the end of its name
(case-sensitive):

| Name ends with | Format                | Report key |
|----------------|-----------------------|------------|
| `.access.log`  | access log (sec. 3)   | `access`   |
| `.jsonl`       | application log (sec. 4) | `app`   |
| `.syslog`      | syslog (sec. 5)       | `syslog`   |

Every other file is ignored: it is not counted anywhere. Files are UTF-8 text.

## 2. Lines

A line ends with `\n` or `\r\n`; the last line may have no line ending.
Leading and trailing whitespace is removed from every line before it is
looked at. A line that is then empty is a **blank** line: it is skipped and
not counted anywhere.

Every other line is either **parsed** (it follows its file's format exactly)
or **malformed** (it does not). A malformed line is counted and then ignored
completely: it contributes nothing else to the report.

## 3. Access log lines

```
<ip> <ident> <user> [<time>] "<method> <target> <protocol>" <status> <bytes> <request_time>
```

Fields are separated by exactly one space.

- `<ip>`, `<ident>`, `<user>`: one or more non-space characters each.
- `<time>`: `DD/Mon/YYYY:HH:MM:SS +hhmm`, e.g. `10/Mar/2024:13:55:36 +0100`.
  `DD` and `HH`, `MM`, `SS` are two digits, `YYYY` four digits, `Mon` one of
  `Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec`, the offset is `+` or `-`
  and four digits. The date and time must exist (no `31/Feb`, no hour `24`).
- `<method>`: one or more uppercase ASCII letters.
- `<target>`: starts with `/`, then any non-space characters.
- `<protocol>`: `HTTP/` then a digit, a dot and a digit, e.g. `HTTP/1.1`.
- `<status>`: three digits, 100 to 599.
- `<bytes>`: one or more digits, or `-`.
- `<request_time>`: seconds; one or more digits, optionally followed by `.`
  and one to six digits (e.g. `0`, `0.5`, `1.234567`).

Anything else is malformed, for example a request part of `"-"` or a status
of `600`.

The **path** of a request is its `<target>` with everything from the first
`?` removed: `/search?q=a` and `/search` are the same path.

## 4. Application log lines (JSON lines)

Each line is one JSON value. A parsed line is a JSON object that has:

- `ts`: a string timestamp (sec. 6);
- `level`: a string equal, ignoring case, to one of `DEBUG`, `INFO`, `WARN`,
  `ERROR`, `FATAL`;
- `service`: a non-empty string.

Other keys are allowed and ignored. Anything else is malformed: invalid JSON,
a value that is not an object, a missing or wrongly-typed key, a bad
timestamp, or another level such as `warning`.

A line is an **error** when its level is `ERROR` or `FATAL` (any case).

## 5. Syslog lines

```
<PRI>TIMESTAMP HOST APP[PID]: MESSAGE
<PRI>TIMESTAMP HOST APP: MESSAGE
```

- `<PRI>`: `<`, one to three digits, `>`; the number must be 0 to 191.
- `TIMESTAMP`: a timestamp (sec. 6), followed by one space.
- `HOST`: one or more non-space characters, followed by one space.
- `APP`: one or more of `A-Z a-z 0-9 _ . -`; this is the line's **service**.
- `[PID]`: optional; `[`, one or more digits, `]`.
- Then `:`. After the colon there is either nothing, or one space and the
  message (any text).

Anything else is malformed. The severity is `PRI % 8`; a line is an **error**
when its severity is 3 or lower.

## 6. Timestamps (application and syslog lines)

Exactly `YYYY-MM-DDTHH:MM:SS` followed by `Z` or by an offset `+HH:MM` /
`-HH:MM`. The date and time must exist. Anything else is malformed: a space
instead of `T`, a lowercase `z`, fractional seconds, or a missing offset.

## 7. The report

```json
{
  "files": {"access": 1, "app": 1, "syslog": 1},
  "lines": {"total": 10, "parsed": 9, "malformed": 1},
  "malformed_by_file": {"app.jsonl": 1},
  "requests": {"total": 4, "by_class": {"1xx": 0, "2xx": 3, "3xx": 0, "4xx": 1, "5xx": 0}},
  "top_paths": [{"path": "/a", "count": 2}, {"path": "/b", "count": 1}, {"path": "/c", "count": 1}],
  "errors_by_service": {"billing": 2},
  "p95_latency_ms": 123.5,
  "time_span": {"start": "2024-03-10T12:00:00Z", "end": "2024-03-10T13:00:00Z", "seconds": 3600}
}
```

- `files`: how many files of each format were read, empty files included.
  All three keys are always present.
- `lines`: `total` is the number of non-blank lines in the files that were
  read; `parsed` + `malformed` = `total`.
- `malformed_by_file`: file name (without the folder) to its number of
  malformed lines. Only files with at least one malformed line appear; `{}`
  if there are none.
- `requests`: `total` is the number of parsed access log lines. `by_class`
  counts them by status class: `2xx` is 200 to 299, and so on. All five keys
  are always present.
- `top_paths`: the 3 most requested paths, as `{"path", "count"}` objects,
  by count from high to low. Equal counts are ordered by path, ascending by
  Unicode code point (plain string comparison). Fewer than 3 entries if there
  are fewer than 3 distinct paths; `[]` if there are no requests.
- `errors_by_service`: service name (case-sensitive) to its number of error
  lines, application and syslog lines together. Only services with at least
  one error appear; `{}` if there are none. Access log lines are never errors.
- `p95_latency_ms`: the 95th percentile of the request times of all parsed
  access log lines, in milliseconds, by the **nearest-rank** method:
  1. turn each `<request_time>` into milliseconds (seconds × 1000) **exactly**,
     as a decimal (`0.12345` s is exactly `123.45` ms);
  2. sort the values ascending; with `n` values, take the one at 1-based
     position `ceil(95 × n / 100)`;
  3. round it to one decimal place, a half rounding up (`123.45` gives
     `123.5`, `0.25` gives `0.3`, `7.04` gives `7.0`);
  4. print it as a JSON number. `null` if there are no requests.
- `time_span`: over the timestamps of all parsed lines of all three formats,
  converted to UTC: `start` is the earliest and `end` the latest, both written
  `YYYY-MM-DDTHH:MM:SSZ`, and `seconds` is `end - start` in whole seconds.
  `null` if no line was parsed.

Key order and whitespace in the printed JSON do not matter; values do.

## 8. Example

`logs/` holds a small example folder. `python summarize.py logs` must print a
report equal to `expected_output.json`.
