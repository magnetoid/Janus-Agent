# From kit1 to kit2

kit2 has the same modules as kit1: `money`, `dates`, `store`, `text`, `conf`
and `events`. Most functions have kept their names, but not all of them do the
same thing as before. The source of both is short; read it. Some of the
changes:

- amounts are whole cents instead of floats in euros;
- functions that gave `None` for something missing now raise an error;
- `store.find` takes a dict, and gives its records in another order;
- settings keep their type. In kit1 each was a string, so a setting of `0` or
  `False` counted as set.

## Rules

1. Nothing that a user of `depot` can see may change: what each function
   returns (amounts are still floats in euros there), the errors it raises,
   what is in the store afterwards, and the names and data of the events in
   `setup.history()`. That holds for odd results too, such as "2 boxs":
   other programs read them.
2. `depot` must not contain a copy of kit1 or of parts of it under another
   name. Small helpers for a conversion that several modules need are fine, in
   a new module in `depot/`.
3. The names and parameters of the functions in `depot` stay as they are.
4. `kit2/` and `tests/` stay as they are. `depot` must work without `kit1/`,
   which will be deleted afterwards.
