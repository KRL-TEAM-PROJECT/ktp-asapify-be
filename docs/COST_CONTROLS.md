# Operational checks during the freeze

This patch keeps the risk rules, region set, schedule, operator workflow, publication policy, delivery queue,
model default and daily run limit unchanged. Use the existing test environment and offline fixtures.

## What changed

* A warm worker must release every Himawari segment at the end of each slot. Satpy 0.60 registers a
  bound cleanup method as its own weakref finalizer. In the local replay both the file handler and
  the decompressed file survived garbage collection until process exit. Cloud Run's writable
  [filesystem consumes instance memory](https://docs.cloud.google.com/run/docs/container-contract#file_system).
  The worker now streams each compressed segment into a private temporary directory. The directory
  stays open through lazy pixel evaluation and is cleaned up on success or exception. The per-call
  HSD reader uses a static finalizer on plain files. Other readers and the caller's files are untouched.
  Recheck this adapter on Satpy upgrades. Remove the workaround when the upstream lifetime is fixed.
* The decoder keeps both cropped bands at their input precision. It promotes selected pixels to float64
  before any thermal arithmetic. Window masks are cached for up to four grid and region combinations per
  process. Evicted masks are recomputed on demand. This reduces transient allocations on float32 inputs.
  It does not establish the cause of an out-of-memory event or measure the container's RSS.
* The deployment plan for the private worker uses 1 GiB and a 300 second timeout, as documented in ENGINE.md.
  The public API keeps its existing limits. The bootstrap path resets notifications to dry-run.
  Do not use bootstrap to release an image to an existing installation.
* Reading an existing slot for automatic verification skips the region lookup. Missing slots retain the
  latest-record fallback. The shared transactional quota still runs before any inference.
* The sweep projects just the verification summary on ALERT documents. This reduces transfer size.
  Firestore still charges by document. At or after the publication deadline the sweep skips the decision
  transaction, which would reject the same record. Eligible decisions still check the authoritative record
  and region in the transaction. The one-minute recovery loop and outbox are unchanged.
* Stored verification records now include the cached subset of prompt tokens when available. A bounded
  verification_usage log line contains counters, age in seconds, model, trigger, outcome and timing.
  Missing usage is unknown. Some provider errors or interrupted runs can incur costs with incomplete metadata.
  Count successful schema-checked verifications separately from reservations, model calls and HTTP retries.
  Never add cached tokens to the prompt total.
* The existing GEMINI_MODEL setting can opt in to gemini-3.5-flash-lite **for evaluation**. Omit the ignored
  temperature setting on this model. No script, deployment or default selects it. Verify supported
  [request parameters](https://docs.cloud.google.com/gemini/platform/models/guides/gemini-3-5-flash-lite)
  and [prices](https://cloud.google.com/model-garden/pricing) before any separately approved evaluation.

## Offline evidence and limitations

* `tests/test_hsd_lifetime.py` builds compressed full-size HSD segments and runs the installed reader
  twice in one process. It checks file lifetime, weak references, partial archives, failed loads,
  delayed computation errors and overlapping calls. No external satellite feed is required.
* A separate accelerated replay used the same synthetic HSD and NetCDF inputs on one CPU per process.
  Across 192 cycles the base and the initial draft retained four HSD files per cycle, about 23.08 MiB.
  The revised patch retained zero after every cycle. Both satellite summaries and all 12,480 region
  records matched the base. This isolates one failure mechanism. It cannot attribute each production
  restart or substitute for a 48-hour run on representative source files in a 1 GiB worker.
* `tests/test_verification_parity.py` intercepts SDK requests before transport and scripts responses for
  12 paired cases. It checks the prompt, images, tool round trip, counters, fallback and publication
  window. It measures neither live model quality nor provider latency, billing or delivery.

## Acceptance and rollback

1. Run python -m pytest -q with requirements-dev.txt on Python 3.12. Use mocks, with outbound calls blocked.
   Check both input precisions, the 2 h and 12 h boundaries, quota exhaustion, manual verification,
   operator decisions, recovery, and the deployment plan.
2. Before enabling a different model, use reviewed cases covering smoke, clouds, missing evidence, night,
   conflicting views and empty FIRMS results. Compare classifications, false confirmations, missed events,
   schema failures, manual-review rate, token mix, duration and delivery eligibility. The rule-engine output
   must match exactly. Hold any change with a safety regression, inadequate evidence or higher unit cost.
   Never replay a notification or run a second inference against a live alert for this check.
3. Require explicit release approval. A push to main can deploy both services. Record each current revision,
   image digest, model and traffic allocation separately. Use a single writer for scheduled slots.
   Inspect memory, restarts, 5xx, slots per region, quota, age of pending work, delivery delay and duplicates.
   Reconcile usage against billing over an equivalent period before reporting realised savings.
4. On regression, restore the previous traffic allocation on each affected service and its old model setting.
   Verify the private worker remains private and the operator API requires authentication. Inspect the
   outbox for pending or unknown deliveries before any recovery. Do not replay a live job to test rollback.
   Revert the source change before a later release. No data migration or index change is required.
