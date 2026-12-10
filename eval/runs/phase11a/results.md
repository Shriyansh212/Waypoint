### Errors per plan, by rule (30 requests)

| Method | CLOSED | TRANSFER | DAY_TOO_LONG | BUDGET | MUST_DO_MISSING | UNKNOWN_PLACE | all errors |
|---|---:|---:|---:|---:|---:|---:|---:|
| plain | 0.10 | 0.50 | 0.20 | 0.00 | 0.00 | 11.93 | 12.73 |
| grounded | 0.10 | 2.33 | 0.00 | 0.00 | 0.00 | 2.20 | 4.63 |
| pipeline | 0.00 | 0.00 | 0.00 | 0.00 | 0.00 | 0.00 | 0.00 |

### Summary

| Method | plans produced | zero-error plans | % zero-error (of all requests) | unverified-hours warnings per plan | avg time per trip (s) | avg LLM cost per trip (USD) | avg LLM calls |
|---|---:|---:|---:|---:|---:|---:|---:|
| plain | 30/30 | 0 | 0% | 1.3 | 23 | 0.092 | 1.0 |
| grounded | 30/30 | 0 | 0% | 8.2 | 17 | 0.087 | 1.0 |
| pipeline | 30/30 | 30 | 100% | 8.5 | 57 | 0.175 | 3.0 |

Zero-error % is over every request: a run that produced no plan counts as not clean.
Rates in the first table are per plan produced. Cost is as reported by the LLM client (the CLI adds its own prompt tokens per call, so it overstates cost, most for the multi-call pipeline). Baseline time and cost cover generation only, not the mapper.