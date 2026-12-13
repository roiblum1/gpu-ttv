# ADR-0014: A daily manager report by mail

- **Status:** accepted 2026-12-07 by the user.
- **Context:** the user built a prototype in the air-gapped network (a script and a CronJob, `ttv-daily-report`) and asked for it in the project, from a written spec; the prototype's code could not be brought out, so this is built from the spec alone and its numbers follow the spec's SQL. While reviewing a preview the user asked for three changes, recorded below.
- **Code:** `src/ttv/report/` (`config.py`, `collect.py`, `brief.py` (the brief), `text.py` (words, numbers, the text copy), `mail.py`, `cli.py`; the `ttv-report` command), `deploy/helm/gpu-ttv/templates/report.yaml`, `deploy/helm/gpu-ttv/templates/_helpers.tpl` (`gpu-ttv.reportFile`, checks), `values.yaml` (`report`). Tests: `tests/test_report_brief.py`, `tests/test_report_mail.py`, `tests/test_report_pg.py`, `tests/test_helm_charts.py`.

## Decision

- **What runs.** `ttv-report`, in the gpu-ttv image, from a CronJob at 20:00 Asia/Jerusalem (`report.schedule`, `report.timeZone`): one run is one mail, `concurrencyPolicy: Forbid`, `backoffLimit: 0`, 600 s at most. It is a separate pod, so it cannot slow or stop the engine's scans. `--dry-run` prints the HTML (or `--format text`) and sends nothing.
- **What it reads.** The ledger, in one read-only transaction, over the 24 hours before the run, limited to clusters matching `scope.cluster_pattern` (Postgres `~*`). The numbers are the spec's queries: the fleet now (the denominator of every share), unused empty servers, test clusters, models for test, under-used models, waiting servers, power at the latest reading, the last engine scan and every still-idle empty server by cost (the wall shows the top five). It writes nothing, not even a `scan_runs` row.
- **Unused GPUs per server.** An idle stretch is split whenever its GPU count changes, so summing a server's intervals can invent GPUs (4 + 8 on an 8-GPU server). Each server counts its open interval's GPUs now, and its GPU-hours are integrated over the window. "Unused today" equals the open empty intervals (`sum(gpus) … ended_at IS NULL AND category = 'IDLE' AND stage = 'EMPTY'`).
- **Unused in two groups** (the user, on the preview): "server without anything are clearly the biggest problem, the model not served well is questionable". Servers with nothing running are tagged "clearly unused"; models on GPUs that are not served enough (`underutilized_reasons`, `LOW_USE` and `NO_REAL_DEMAND` by default) "to check". The spec's separate under-used block became the second group.
- **GPU types** (the user): test clusters and models for test show their GPUs by count and type, e.g. "16× H100 80GB, 4× L40S". A model's types come from its `workloads_now.gpu_models`, named as on the Apply page.
- **Network names** come from `grafana.networks`, first blue and second orange, as on the power page; none is written in the code (the user: "forget the network names").
- **Money** is the selected AWS snapshot's price, labelled as a comparison, not our bill. An unpriced model leaves a sum a lower bound (`≥ $X`) or "no AWS price", never $0; the spec's query counted it as $0.
- **Honesty.** No finished scan, or one over an hour old, puts a red line at the top. A network's power older than 30 minutes reads "power last read …". No servers in scope reads "No data", not 0.
- **The mail.** One POST of JSON (`from`, `to` comma-separated, `subject`, `html`, `text`) with an `apikey` header to `mail.url`, https only, TLS checked against the internal CA chain from a ConfigMap; verification is never turned off. Both bodies are always sent (without `html` the API writes "undefined"); `text` is the HTML with its tags stripped. 2xx with no rejected recipient is success; anything else fails the Job. The only retry is for a request that never connected, so a run never sends two mails.
- **Layout** (the user, on the previews: "make the mail in dark mode", "something that the managers will say wow"). A hero header with the GPUs that have nothing running in large type and their daily cost; "Where the GPUs are now", one stacked bar of what the fleet's GPUs do (in use, for test, nothing running, not served enough, other idle, in repair, no data: a server's open buckets sum to its GPUs, so the parts sum to the fleet; for test is any GPU on a test cluster or held by a test-named workload, added at the user's request; since 0.9.1 test comes first, whatever the GPU does, and the unused queries leave test out, so "nothing running" still equals "Unused today": see the 0.9.1 amendment), repeated small in each network's section; then the spec's KPI cards, summary, network sections and leaderboard. Each network's detail is a **server wall**, chosen by the user from three previews (cards, a ledger table, a server wall): every server with nothing running is a red tile showing its GPUs and type, servers idle part of the day and back in use a dashed one, models not served enough outlined amber, test servers and models for test cyan (a test model on a test cluster is counted once in the group's total); a big colored number and pill open each group, and a legend under each wall gives GPU-hours and cost (the walls are decorative, so the text copy carries the legends). At most 39 server tiles and 12 model tiles, then "+ N more". `report.theme` is `dark` (the default) or `light`; the spec's palette became the light theme. Outlook-safe: inline styles, nested tables for layout and bars, no flex, grid, images or web fonts; 780 px, Segoe UI. Every background is set on its table or cell, `bgcolor` too, and every text has its color, so the dark theme stays dark in every client; Outlook desktop shows the header's gradient, rounded corners and shadows as solid, square and flat. `prefers-color-scheme` is not used: Outlook desktop ignores style blocks, and the spec rules them out.
- **Secrets.** The API key is a mounted Secret file and the CA chain a ConfigMap, both named in values; neither is in values, the repo, the logs or the mail. Logs give the number of recipients accepted, never addresses.

## Alternatives

- **An in-process scheduler in the engine.** Rejected: the report would share the scan loop's failure domain.
- **Commit the CA chain to the repo.** Rejected: the repo is on GitHub and the chain names internal systems; it is mounted from a ConfigMap instead.
- **Retry a failed send.** Rejected beyond the no-connection case: the API may have sent the mail before failing.

## Consequences

- Network1, where the ledger holds both networks, runs the report; network2 leaves it off.
- The CronJob's pod needs egress to Postgres and the mail API when `networkPolicy.enabled` restricts it (`report.egress`).
- The prototype CronJob must be deleted at cutover, or managers get two mails.
- **Evidence.** `fixture-tested`: the numbers on a synthetic ledger in Postgres, the HTML and text, the mail request against a fake API, the chart. Not yet seen: a real send through the mail API and the mail in Outlook (the spec's acceptance criteria 2 and 3).

## Amendment 2026-12-08: the one-page brief

- **Status:** accepted 2026-12-08 by the user, after three pictures of a proposal and a light and dark preview ("Okay like it", then "yes lets implement").
- **Why** (the user): "a one shot slide that will be presented to the CEO", "short and precise", "purely professional", with the same information as the wall in a less packed frame.
- **Setting.** `layout` (`report.layout`): `brief`, the default, or `wall`, the layout above, which keeps `theme`.
- **The brief**, 680 px, top to bottom:
  - A headline sentence: the share of GPUs idle with nothing running, and the idle time's cost in the last 24 hours.
  - Four numbers: GPUs in scope; idle now, with the change from 24 hours earlier; idle cost in the last 24 hours; models to review.
  - The fleet bar in five parts: in use, non-production (`test`), idle (`empty`), too little traffic (`not_served`), not ready yet (other idle, repair, no data). Eight parts since 0.9.1.
  - By GPU type: in fleet, idle now, too little traffic, non-production, idle cost.
  - By network, in the configured order, only with two networks or more.
  - Where to act: the two costliest empty servers and the models to review, or three servers when no model is to review. Every idle server since 0.9.1.
  - Where the money comes from, the last scan, and the dashboards link.
- **GPU types sort by money lost** (the user: "the more come first"). A type with idle time but no AWS price comes after every priced type, ordered by idle GPU-hours: its money is unknown, not zero. Types with no idle time come last. The cost column is the last column (the user: "the least interesting").
- **The 24-hour cost counts servers back in use now.** The user asked about a B300 idle for 8 hours that gets a model before the mail is sent. Its 64 GPU-hours count in the day's cost but not in "idle now", so the headline and the cost KPI say "incl. N servers back in use now".
- **"vs yesterday"** compares with the empty idle GPUs 24 hours earlier: the intervals open at that moment. It reads "no comparison yet" until an engine scan had finished by then, since an empty ledger would read as zero.
- **Composition by GPU model.** The fleet's parts now carry the model (`Part.model`) for "By GPU type".
- **Dark mode: one light design that each client repaints.** A mail can carry its own dark colors only through a `prefers-color-scheme` rule in a style block. The spec rules style blocks out, and Outlook on Windows does not apply that rule anyway. Outlook on Windows repaints every color in dark mode, dark ones too, so the wall's dark theme can come out light or mixed. The brief's colors are picked to survive the repaint:
  - mid-tone blue, red and amber;
  - a darker gray for "not ready yet";
  - no near-white text;
  - no text on a colored fill.
- **Evidence.** `fixture-tested`: the numbers on the synthetic ledger and the HTML and text. The dark-mode look was checked only in a simulated repaint; the mail has not yet been seen in Outlook with dark mode on and off.

## Amendment 2026-12-08 (0.9.1): test first, eight parts, every idle server

- **Status:** accepted 2026-12-08 by the user, on a picture of the brief: "All of the servers that are idle ordered by price"; "Not Ready yet ... its not very clear" (the user chose to split it); "move the test to the first ... I dont care about the traffic because they are test".
- **Test first, in both layouts.** A GPU on a test cluster (`scope.test_cluster_pattern`) or held by a workload whose namespace or name matches `scope.test_workload_pattern` (since 0.10.0 `scope.test_workload_names`) is test, whatever its category, stage or reason: an empty server on a prep cluster or a lab model without traffic is non-production, never idle or to review. The unused, idle-a-day-ago, under-used and idle-server queries leave test out, so the bar's idle part still equals "idle now", and the idle cost, "Where to act" and "Models to review" count no test GPU.
- **The fleet bar in eight parts.** "Not ready yet" held three different things and, wrongly, ML jobs that barely use their GPUs. Now:
  - in use; non-production (`test`); idle (`empty`); too little traffic (`not_served`);
  - other workloads (`low_use`: `LOW_GPU_UTILIZATION`, ML jobs, notebooks and other pods that are not served models);
  - being set up (`setup`: every other idle reason, such as not in a cluster yet, waiting in the cluster inventory, node or GPU drivers not ready, a model or job not ready, broken hardware nobody put in maintenance);
  - in repair (`repair`: `NOT_CHARGED`, maintenance or excluded from the count);
  - no data (`UNKNOWN`); a part the brief does not know counts here.
  The wall keeps its seven parts: being set up and other workloads both show as "Other idle".
- **One meaning per line** under the bar, in plain words. The user: other workloads "we cant tell right now if they are saturate or not ... just mention they running workload that is not vLLM", so the brief says only that, though the part still holds only `LOW_GPU_UTILIZATION` (a busy non-vLLM workload is in use). No data says "no verdict yet": a served model without 24 hours of traffic readings (`TRAFFIC_UNOBSERVED`), a stale or unreachable source, or any other `UNKNOWN`.
- **Where to act lists every idle server** in a table (server, GPU type, network, GPUs, empty for, idle cost so far), most money lost first by the rule of "By GPU type", then the models to review. The cost counts from when the server became empty; "≥" marks a server already empty when first seen, whose time and cost are lower bounds. The query has no limit any more; the wall still shows its top five.
- **Colors** for the new parts, mid-tones that survive a dark-mode repaint: yellow for other workloads, violet for being set up, slate for in repair, the light gray for no data.
- **Evidence.** `fixture-tested`: the synthetic ledger in Postgres, the HTML and the text.

## Amendment 2026-12-13 (0.10.0): unused, test and barely used GPUs by type

- **Status:** accepted 2026-12-13 by the user, over five pictures of the brief.
- **Why** (the user): the 0.9.x brief was "still too much data for the managers". The reader sits several levels above the team leader and "don't care about which server is unused he care that there is a server unused". The GPU type does matter: "If he seeing B300 unused he would throw his head into a wall"; an unused H100 is bad, but less so.
- **The brief**, 680 px, top to bottom:
  - Three numbers, in this order: unused (`empty`), with the change from 24 hours earlier; test (`test`); total waste (unused, test and barely used), with the 24-hour cost of all three at AWS prices. Each shows its share of the fleet. Barely used (`not_served`) is only in the table (the user: "Remove the barley used from the top").
  - One table, by GPU type, biggest GPU first: unused, test, barely used, and total waste with its share of that type's GPUs. A Total line gives the fleet's share. Only types with something to show are listed.
  - One line per word under the table.
  - The footer: where the money comes from, how many GPUs have no data and are not counted, the last scan, and the dashboards link.
- **Removed from the brief:** the headline sentence, the fleet bar and its explanations, "By network", "Where to act" with its server table, and "Models to review". No server or model is named; the dashboards have them. The wall layout is unchanged.
- **Total waste includes test.** The user listed test GPUs, with unused GPUs, as what managers need to see, and asked for a total column that sums each row. The cost counts the same three parts (`WASTE` in `collect.py`), with the same test-first rule as the composition. Test is never counted as unused or barely used, so nothing is counted twice.
- **Biggest GPU first** means by the memory in the type's name (`B300 288GB`, then `B200 180GB`, `H200 141GB`, `H100 80GB`). Types whose name has no size come next, then unknown models. Sorting by AWS price would have put the B300, which has no AWS price, last.
- **Barely used is the dashboards' rule.** It covers the reasons in `scope.underutilized_reasons`, by default `NO_REAL_DEMAND` and `LOW_USE`. That means no requests in 24 hours, fewer than 1 request per GPU per hour, or under 25% of rated power (ADR-0009). A model with no requests counts as barely used, not unused: unused means nothing is running. The mail says it in plain words: "a model is loaded and holds the GPUs, but hardly anyone uses it". The rule is a floor on serving waste: it misses models that get some traffic but far less than their GPUs can serve ([evidence review](../research/barely-used-rule/README.md)).
- **Test names are a list of plain words.** `scope.test_workload_names` (`report.scope.testWorkloadNames`) replaces `scope.test_workload_pattern`. A namespace or model name that contains one of the words, in any case, is test. Each word holds only letters, digits, `.`, `_` and `-`, and matches as written, never as a pattern. The chart's default is `[lab, test, lipper]`. The mail no longer prints the words; it says "a model that is marked as test". An old `testWorkloadPattern` value is refused by the chart's schema.
- **Evidence.** `fixture-tested`: the synthetic ledger in Postgres (the waste hours, the test words), the HTML and the text.

## Amendment 2026-12-13 (0.11.0): the wall layout is removed

- **Status:** accepted 2026-12-13 by the user: "Remove the wall please".
- **Why:** nobody received it; the default has been the brief since 0.9.0. It was a second place where the words for the same GPUs could drift apart, and about 1,400 lines of code.
- **What went:** `render.py` and its tests; the queries and data only the wall read (unused server groups, test clusters and models, under-used workloads, waiting servers, power, the idle-server leaderboard). The helpers the brief keeps are in `text.py`.
- **Settings:** `layout` accepts only `brief`; `report.layout: wall` is refused by the chart's schema. `report.theme` is accepted and ignored, so an older values file still installs.
- The Decision section above and the 0.9.1 amendment describe the wall as it was; they are history.

## Amendment 2026-12-13 (0.13.0): the change since yesterday per GPU type, and the cost on its own

- **Status:** accepted 2026-12-13 by the user, over four pictures ("I want to see how much was yesterday in the Unused and Test of each B200"; "a little bit smaller … I want the Manager to not being confused"; "if its the same we could write small in gray 'same'"; "add on the top another column of AWS cost but just not inside the table by GPU type").
- **Yesterday, per GPU type.** `COMPOSITION_DAY_AGO` is the composition 24 hours earlier, from the intervals open then, with the same test-first rule; it replaces `IDLE_DAY_AGO`. It is unknown (no comparison, no marks) unless an engine scan had finished by then, since an empty ledger would read as 0.
- **The marks.** Next to each GPU type's Unused and Test, and on the Total line: a small grey mark, a red ▲ with the rise or a green ▼ with the fall, or "same". Nothing beside a dash (none either day). A type whose unused or test GPUs all went since yesterday keeps its line with a grey 0, so a drop is never hidden. A legend line under the table explains them, only when there is a comparison. Barely used has no mark. Since 0.13.1 each number and its mark sit in two parts, the mark in its own 36 px slot (empty when there is no comparison), so today's numbers line up down the column whatever the mark (the user: "the number from today report will be at the same place for all of the line").
- **Four numbers at the top:** Unused and Test, each with its change since yesterday; Total waste; and the AWS cost of the total waste over 24 hours, on its own, with "AWS prices, not our bill". Nothing priced reads "Not priced" with the GPU-hours, never $0. The table has no money column.
- **Evidence.** `fixture-tested`: the synthetic ledger in Postgres, the HTML and the text.

