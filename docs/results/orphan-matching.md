# Orphan-payment matching: baselines

Task: link a captured payment with no order to its order, using amount, time and
order accounting only. Answer key from fault injection; matchers never see it.

| scenario | matcher | coverage | precision | accuracy |
|---|---|---|---|---|
| single-payment orders (n=474) | exact_amount | 0.998 | 0.970 | 0.968 |
| single-payment orders (n=474) | balance | 0.998 | 1.000 | 0.998 |
| split-payment orders (n=362) | exact_amount | 0.041 | 0.000 | 0.000 |
| split-payment orders (n=362) | balance | 0.856 | 0.990 | 0.848 |

Findings
- A rule tuned on single-payment orders collapses (0%) when the distribution shifts.
- The accounting-aware rule is robust, and abstains rather than guessing.
- Limitation: order amounts are derived as the sum of payments, so the balance
  identity holds exactly. Real data is noisier; the next experiment adds noise.
- Olist amounts are Brazilian reais relabelled as INR; this is a simulation.