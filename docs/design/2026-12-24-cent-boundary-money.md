# Amounts just under a cent show as a cent

## Problem

Both dollar formatters picked their precision from the raw amount, then rounded. An amount just under
a cent (from $0.00995 up to, but not including, $0.01) took the sub-cent branch and rounded up to four
places, so `costs.money(0.00999)` and `caps.usd(0.00999)` both gave `$0.0100`. That reads as a
different, oddly precise number from the `$0.01` the same formatters print for a cent, and it shows up
in task cost labels, the cost summary headline and cost-cap refusal messages.

## Change

Each formatter now chooses its branch from the amount rounded to four places, the precision of its
sub-cent branch:

- `costs.money`: if the four-place amount is at least $0.01 it uses the cent branch (`$0.01`).
- `caps.usd`: same test, giving `$0.01`.

No other amount changes: a sweep of every millionth of a dollar from -$2 to $2, plus 200,000 random
amounts up to $10,000, differs from the old output only where the old output ended in `0.0100`.

The $1 boundary in `money` was already consistent: the three-place branch turns $0.9999 into `$1.00`,
the same text the whole-dollar branch prints.

## Trade-offs

- Two small edits rather than one shared helper: the two formatters print different precisions on
  purpose (`$0.024` for task costs, `$0.02` for caps), and a shared helper would touch more lines that
  open PRs also edit.
- Positive amounts under $0.00005 still print as `$0.0000`; changing that (for example to `<$0.0001`)
  would change other outputs and is left as a follow-up.
