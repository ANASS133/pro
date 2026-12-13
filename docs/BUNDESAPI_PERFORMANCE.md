# BundesAPI performance — 2026-12-13

## Measured result

The supplied reference was **259 vacancies in 320.5 seconds (0.808 vacancies/s)**. The optimized, authorized live runs returned 259 distinct vacancy references each, with complete details/descriptions for all 259 rows and 64 rows containing API-provided emails. The existing occupation relevance classifier classified all 259 cold-run records as exact matches. The original saved 259-row dataset and the new live dataset shared 256 references; upstream data/order can change, so these are equivalent-count live runs rather than an immutable historical API replay.

| Metric | Supplied reference | Live cold detail cache | Live warm detail cache |
|---|---:|---:|---:|
| Vacancies returned | 259 | 259 | 259 |
| Total wall time | 320.50 s | **266.50 s** | **3.76 s** |
| Listing discovery | Not recorded | 2.260 s | 3.082 s |
| Details, parsing and incremental saves | Not recorded | 264.189 s | 0.637 s |
| Website enrichment on discovery path | Not separately recorded | 0 s, deferred | 0 s, deferred |
| Vacancies/second | 0.808 | **0.972** | **68.827** |
| Peak process RAM | Not recorded | 72.4 MiB | 72.8 MiB |
| Listing HTTP requests | Not recorded | 3 | 3 |
| Detail HTTP requests | Not recorded | 260 | **0** |
| Detail cache hits | Not recorded | 0 | 259 |
| Retries | Not recorded | 0 | 0 |

Cold collection was **16.85% shorter** than the supplied elapsed baseline; warm collection was **98.83% shorter**. The first listing batch was committed and emitted after **0.717 seconds** in the cold run. The warm run includes the previous run's remaining shared request cooldown before its first listing request.

Both runs deliberately requested a 259-result cap to match the reference. Their `limited` status reports that explicit cap, not an error or a claim that every available vacancy was retrieved. The cold run needed one extra detail request to fill the cap after detail validation removed a candidate. The default uncapped mode still traverses all accessible pages within the existing configured ceilings.

RAM is RSS of the instrumented benchmark process, including Python, loaded replay data and libraries. It is not total web-server or system RAM. Historical RAM and per-stage timings were not supplied and have not been invented. Stage timings include their corresponding parsing and persistence work; startup/finalization explains the small difference between their sum and total wall time.

### Separate enrichment measurement

The explicit saved-dataset enrichment action was also measured: **0.267 s inside the enrichment stage, 0.317 s total action time**, with **zero additional BundesAPI requests** and a **52.4 MiB sampled peak RSS in its separate benchmark process**. It retained all 259 rows and all 64 API email rows.

This is an eligibility/available-contact pass, not a claim of fast network crawling: the returned API records supplied no employer website URLs. The 195 rows without API emails were explicitly marked `needs_employer_discovery`. They remain available for the existing Find Emails workflow. No email addresses were guessed, no missing contacts were marked verified, and website lookup/crawling was not silently performed inside JSON discovery.

## Actual bottlenecks

1. **The permitted request cadence dominates uncached collection.** The cold run measured **237.252 s waiting for the request budget** and **22.207 s in HTTP calls**. The existing configuration remains concurrency 1 and a minimum 1-second request-start interval. Increasing parallel requests without an authorized higher ceiling would not be a valid optimization.
2. **Listings, details and contact discovery were interleaved.** Previously, page 2 waited for every detail and optional employer lookup on page 1. The combined source also buffered its entire result set until completion, explaining a scanned counter with no available results.
3. **Checkpoint overhead was measurable.** A controlled 259-row offline replay of the archived previous implementation took **4.727 s**; its profile attributed about **3.903 s** to `_save`, with roughly **269 SQLite connections**. The optimized replay took **1.490 s**, a 3.17x improvement in that CPU/I/O workload. This replay does not simulate network throughput or replace the live results above.
4. **Empty listing descriptions were parsed as HTML.** The new normalizer parses description HTML only when present, reducing BeautifulSoup construction from twice per vacancy to the detail phase in the replay workload.
5. **Rapid cache hits could amplify downstream work.** Combined-search memory state is updated on every delta, but the large aggregate run JSON is checkpointed at most twice per second during a cache burst, with immediate cancellation/final saves. BundesAPI's own SQLite rows remain committed immediately. Live DOM previews are batched to animation frames rather than rebuilt for every cached row.

The previous HTTP client already used a Requests session; it was not opening a new HTTP session per vacancy. The new implementation makes the pool limit explicit, disables hidden adapter retries/redirects, closes resources, and shares a request budget between client instances.

## Implementation

- **Discovery first:** listing pages are persisted before details are requested. Candidate queues and original pages are durable SQLite tables. Default uncapped discovery finishes pagination before fetching details. An explicit result cap may pause discovery and refill from the saved cursor if a detail is withdrawn or rejected.
- **Visible, durable partials:** known-eligible listings appear as `detail_status=pending` / `extraction_status=details_pending`. Updates replace those rows as details arrive. Withdrawn or rejected rows are removed. The combined search receives lightweight deltas, updates its exact run dataset, and streams live previews; final relevance filtering removes rejected previews. The dedicated panel shows phase progress and a live result preview. JSON result pagination now reads only the requested SQLite range.
- **Separate contact stage:** discovery defaults to `crawl_websites=false`; descriptions still yield any available API emails/phones. `POST /api/bundesapi/jobs/{id}/enrich` and **Extract employer contacts** process the existing saved dataset without repeating API searches/details. Explicit `crawl_websites=true` remains supported and runs that stage after details. Only verified employer websites are crawled through HTTP. Identical employer/site/city lookups are reused within a job; unmatched identities are not pooled together.
- **Connection pooling and bounds:** one active JSON request, an explicit blocking pool of size 1, and start-to-start spacing at least as strict as the existing configured interval. When both BundesAPI and Original Scraper are selected in a combined search, their requests to the same BA JSON upstream share this budget. No authorization or concurrency setting was increased.
- **Detail cache:** raw successful detail JSON is cached by reference in `data/bundesapi_details.sqlite3` for one hour. Withdrawn responses have a short 60-second negative cache. Listing modification timestamps invalidate stale versions when provided. Expired, damaged or mismatched entries are refetched. Cached hits still check authorization and cancellation. Unauthorized responses and invalid schemas are never stored as valid details.
- **Fewer duplicate calls:** repeated references, known-too-early starts, explicitly expired listings and foreign-only listings do not trigger unnecessary details. Resume uses saved pages/candidates instead of refetching them. A completed detail response is cached before its cursor commit, allowing a retry after an interruption to reuse it.
- **Cancellation:** request pacing/backoff is cancellable; cancellation returns immediately and already committed rows stay downloadable while an in-flight HTTP request drains within its existing timeout. The checkpoint retains its exact unfinished candidate. Transport failures do not erase previously streamed partials. The parent cancellation loop no longer repeatedly publishes in a tight loop while waiting for HTTP to finish.
- **Rate limiting:** a shared cooldown honors numeric and HTTP-date `Retry-After` values, including a final exhausted retry and success responses that ask the client to wait. Retries are bounded by the existing setting. Access denial is fail-fast. Redirects are not followed to alternate HTML/protected endpoints. JSON collection and optional HTTP enrichment do not instantiate Selenium or Chromium.
- **Preservation:** schemas are additive; old checkpoints remain resumable, including already saved rows and their pending page. Original production discovery data, existing exports and authorization settings were not used as benchmark output destinations. Full descriptions, identities, dates, locations, application fields and contact candidates remain available to the existing validation/deduplication/export pipeline.

## Evidence and reproduction

Original code/settings snapshot: `data/benchmarks/bundesapi/20261213_084319/`.

Live/replay measurements: `data/benchmarks/bundesapi/20261213_084319/measurements_20261213_085058/summary.json`, with `.prof` files, readable cumulative profiles, isolated discovery databases and a separate detail cache alongside it.

Separate enrichment measurement: `data/benchmarks/bundesapi/20261213_084319/measurements_20261213_091646/summary.json`.

The authorization/settings file SHA-256 remained `c2f42c5c0e4971ccb5f23c35e5e6ffc0c1d2a7b16f71e65d862dd819e02d07a3`. Neither confirmation nor limits were changed for the benchmark. The implementation uses the existing JSON endpoints documented by the [community protocol reference](https://github.com/bundesAPI/jobsuche-api); that reference is not treated as a grant of authorization or a published higher quota.

```powershell
# Offline replay and cProfile (uses the preserved original 259-row run):
.venv\Scripts\python tools/benchmark_bundesapi.py --baseline-dir data/benchmarks/bundesapi/20261213_084319

# Explicit authorized cold/warm live benchmark, with isolated output/cache:
.venv\Scripts\python tools/benchmark_bundesapi.py --baseline-dir data/benchmarks/bundesapi/20261213_084319 --live
```

Validation covered ordered page discovery, immediate persistence, capped-result refill, cancellation with HTTP in flight, restart/resume, cache lifetime/corruption/reference/version checks, authorization revocation, pooling/concurrency, Retry-After formats, redirected/denied responses, no browser startup, enrichment isolation and combined-search partial/final updates. The broader regression run passed **685 tests**, including all 512 combinations of eight sources; later targeted runs cover the final cache/streaming refinements.
