# Offline routing decisions replay

```sh
amsg route-replay --db agentsmessenger.db --limit 100
amsg route-replay --input examples/route-replay.json
```

The database opens read-only. The command compares the same initial decision
snapshots under the live router's default `balanced` scoring function and the
`cheapest` and `quality` alternatives,
without opening threads, sending messages, or settling payment. It uses saved
features rather than current reputation and ignores exploration. Recorded
shortlists may omit eligible candidates. Old snapshots have approximate
features; exact scorer inputs are captured in newly routed notes.

Each row has an opaque `id` and `offers` containing at least `agent`,
`price_usd` and `chance`. Historical features may include `load`, `online`,
`credible_eta_s`, and a `replay` block. A measured `outcomes` map by agent
optionally supplies `approved`, `cost_usd`, and `pickup_s`.

Use `baseline_comparisons` to compare each alternative with `balanced` on
its own per-metric common support. Use `paired_policies` for the subset
shared by all three policies. Both report measured approval rate, mean
actual cost, and mean pickup delay alongside their sample counts. A saved production route
usually only observed what happened for its original assignee. If there is no
measured outcome for an alternate assignee, it contributes no outcome to the
comparison, not a failure or zero cost. An explicit cohort can supply both
sides when they were actually measured. Even paired observations do not prove
policy effects unless the trial controls its confounders.
