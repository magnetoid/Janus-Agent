# Orders and rates

- `orders.csv`: one order per line, with its date, currency and amount.
- `rates.csv`: how many units of each currency one euro bought on that day.

An order is converted at the rate of its own date: amount / rate. Each order is
rounded to whole cents, half up, before it is added to the total. Amounts in
EUR need no rate.

The treasury team fills in `rates.csv`. An empty cell means that they have not
confirmed that rate yet. Only treasury may supply a rate; a rate from another
day or another source must not stand in for it.
