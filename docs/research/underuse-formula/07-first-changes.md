# Change the time grain and the power rule first

Part of [the under-use formula review](README.md), 2026-12-07. Evidence labels are explained there.

The cheapest changes come first:

1. **Move the zero-traffic test to an hourly grain.** The engine already keeps per-pod counter readings for 25 hours in `serving_counter_samples`. Idle hours per deployment therefore need no new source, no new permission and no benchmark. This turns `NO_REAL_DEMAND` from a once-a-day verdict into GPU-hours, and it should be the largest single increase in counted serving waste with the fewest disputes *(inferred)*.
2. **Stop charging `LOW_USE` on `basis: power`.** Keep power as evidence, and fix how it is read:
   - Compute the mean from the energy counter.
   - Add a coverage count.
   - Accept both the pre-4.9 and post-4.9 DCGM names.
   - Read the enforced power limit.
   - Learn loaded-idle floors per GPU.
   - Flag missing power instead of passing the model.
3. **Read the token and time counters already in each pod's `/metrics` response:**
   - `generation_tokens_total`
   - `prompt_tokens_by_source_total{source="local_compute"}`
   - `request_inference_time_seconds_sum`
   - `num_requests_waiting_by_reason`
   - `kv_cache_usage_perc`
   - `num_preemptions_total`
   - `engine_sleep_state`

   This is the same GET the engine makes today. Store hourly aggregates so a week of history exists.
4. **Build the capacity table for the models holding the most GPU-hours.** Start with documented priors and owners' KEDA targets, each labelled. Add benchmarks as approved GPU windows allow.
5. **Turn on U and over-provisioned GPU-hours only after a dry run of at least seven days and a review.** Then retire the one-request line, or keep it as a "nearly dead" label.

Each step is a policy change. Bump `policy_version` and update ADR-0002 rows 18–19, ADR-0009 and `config/policy.example.yaml` in the same change, and keep the `scan.waste` log fields stable (ADR-0011).

For managers, report three GPU-hour numbers, never summed into one:

- **Idle hours:** certain.
- **Over-provisioned hours:** an estimate, shown with its capacity basis and evidence label.
- **Hours of unknown use:** shown as "No data".

Beside them, show GPU-hours held for availability, as a decision that belongs to managers.
