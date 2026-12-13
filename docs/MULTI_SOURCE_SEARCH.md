# Explicit multi-source search

The search interface provides eight independently selectable source cards:

- Google Maps: gosom Google Maps Scraper company discovery; employer prospects remain distinct from verified vacancies.
- LinkedIn: the dedicated LinkedIn-only JobSpy integration.
- Arbeitsagentur: BundesAPI, with its existing authorization gate and technical settings.
- Arbeitsagentur (Original Scraper): the user's existing `EnhancedJobScraper` in `scraper/enhanced_api_scraper.py`. This is an independent selection and never switches to BundesAPI. Both Arbeitsagentur implementations use the same upstream API and its authorization requirements; shared vacancy references are deduplicated while both engine attributions remain visible.
- Ausbildung.de, Azubiyo, AUBI-plus and IHK Lehrstellenbörse: existing vacancy adapters.

Presets select all sources, all vacancy portals, Maps only, LinkedIn only, or none. An empty selection never falls back to all sources. The frontend requires at least one selected source before starting. The eight-bit selection space contains 256 combinations, including empty selection; routing tests exercise all combinations in both execution modes with external fetch boundaries mocked.

`services/search_sources.py` describes capabilities and validates source settings. `services/multi_source_search.py` owns each run's selected-source snapshot, settings, cancellation events, attempts, partial results and progress. The existing single-source implementations remain responsible for discovery and enrichment. New explicit runs do not use the legacy all-source expansion path.

## Settings and availability

Each source has an optional result limit, a timeout, and supported publication/request pacing settings. Google Maps supports concurrency 1–6. Other adapters execute serially within their own source; parallel mode runs different sources together. Unsupported controls are hidden. Request-level timeouts are shown for HTTP adapters; Maps and JobSpy retain their own request implementations. Existing service ceilings, BA authorization/technical settings and Retry-After requirements remain authoritative. Publication filters use native parameters where available and the existing post-filter otherwise. Maps employer discovery has no publication date filter.

Settings and selection are stored in browser localStorage under `jobscout.sources.v2`, with existing v1 selections retained during migration. Empty selection is preserved. Changes configure the next search; the live monitor reflects the immutable selection used by its current run. Only those source cards appear in the monitor. Source attribution is retained when duplicate vacancy records merge. Employer prospects are merged separately from published vacancies, and different known start dates stay distinct.

Readiness means an executable/package/adapter is installed and required authorization is configured. It does not imply an upstream service is reachable. Source cards show the last known check/search outcome and its explanation. **Check selected engines** sends bounded HEAD probes only for the selected, locally ready engines. A successful HEAD check confirms reachability, not the correctness or permission of a full search. Actual search outcomes update availability. No authorization reference is returned.

## Execution and source controls

Parallel mode executes selected sources concurrently. Sequential mode serializes source attempts, including retries. Cancellation is cooperative: no new request should start after the cancellation event is observed, and in-flight library requests must return before the attempt is considered stopped. Retry is refused while that source is still in flight and during an explicit rate-limit cooldown. Retry never restarts an unselected source or a successful sibling. Successful sibling results and accepted partial results are retained.

Controls are backed by live server state; they remain available after the initial SSE search completes. Retry results update the same search history and download run. Source completion and retry results are written through the existing search history, using an atomic replacement to preserve the previous file if serialization fails. Runtime controls are process-local: after server restart, existing saved search history remains available, but a new run is needed for live source controls.

The SSE fallback checks an already registered run rather than silently starting its engines again. Planned/submitted Maps query telemetry continues through the Maps adapter. Selected-source statistics include state, elapsed time, accepted/rejected/duplicate counts and errors. Source states distinguish queued, running, cancelling, cancelled, blocked, failed, timed out and completed. Timeouts cannot forcibly interrupt third-party library calls; retry remains blocked until the attempt exits.

## HTTP contract

Existing `/api/search`, `/api/search/stream`, and the POST `/search` form accept:

```json
{
  "sources": ["google_maps", "linkedin", "ihk"],
  "execution_mode": "parallel",
  "source_settings": {
    "google_maps": {"limit": 40, "concurrency": 2},
    "linkedin": {"limit": 20, "publication_days": 7, "interval": 3},
    "ihk": {"limit": 30, "request_timeout": 15, "inactivity_timeout": 180}
  }
}
```

For GET/form requests, `sources` and `source_settings` are JSON-encoded parameter values. Canonical IDs are `google_maps`, `linkedin`, `arbeitsagentur` (BundesAPI), `arbeitsagentur_scraper` (original scraper), `ausbildung_de`, `azubiyo`, `aubi_plus`, `ihk`. Unknown IDs/settings and invalid execution modes fail before dispatch. Legacy `source=all`, `source=job_portals` and individual source URLs remain compatible when the explicit array is absent.

- `GET /api/search/sources`: current capabilities, defaults, readiness, last known reachability/outcome and presets.
- `POST /api/search/sources/check`: JSON `{ "sources": ["ihk"] }`; optional selected-source reachability check.
- `GET /api/search/runs/{run_id}/sources`: selected-source states and current merged results.
- `POST /api/search/runs/{run_id}/sources/{source_id}/cancel`: cancel one selected source.
- `POST /api/search/runs/{run_id}/sources/{source_id}/retry`: retry an eligible stopped source.
- Existing `/api/search/cancel/{run_id}`: cancel the entire active search.

Selection never enables a disabled engine or bypasses service authorization. There is no new company discovery provider.

## Verification

```text
.venv/Scripts/python.exe -m pytest tests/test_multi_source_search.py tests/test_multi_source_routes.py -q
node tests/source_selector.test.cjs
```

The Python suite covers all source subsets in both modes, external-fetch isolation, blocked engines, sequential versus parallel behavior, individual cancellation/retry, cooldowns, attribution, prospect/vacancy separation and persisted-history preservation. The Node tests cover all 256 selections, presets and local settings restoration. External discovery requests are mocked in these tests.
