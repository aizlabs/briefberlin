# Collect public editorial inputs

Use the installed `briefberlin-editorial` command or `python -m scripts.editorial` from the checkout. All commands below use the host state selected by `BRIEFBERLIN_EDITORIAL_DB`. The optional global `--db PATH` overrides it. The fallback is `$XDG_STATE_HOME/briefberlin/editorial.sqlite3` or `~/.local/state/briefberlin/editorial.sqlite3`.

```sh
briefberlin-editorial init
briefberlin-editorial registry-sync
briefberlin-editorial coverage
briefberlin-editorial collect --limit 20 --children 4
briefberlin-editorial feed-check --limit 5
briefberlin-editorial feed-check --summary
briefberlin-editorial collection-pause
briefberlin-editorial collection-resume
```

Sync the registry after editing its source entries. A collection tick fetches due endpoints and emits JSON with source IDs, adapter, new revisions, sightings, pending children, conditional-response status and error categories. A successful JSON result can contain individual source failures. `coverage` includes the current collection pause state, last poll outcomes and adapter gaps. A pause invalidates outstanding poll snapshots.

The first successful poll establishes a baseline. For a new endpoint, an explicit `collect --lookback-hours 12` admits dated evidence from the preceding 12 hours (maximum 48). Undated discoveries remain historical. A substantive change observed on a previously baselined fixed notice can qualify. Inspect `editorial_inputs` for revision-level facts and `source_sightings` for all issuer associations, including publishers that share an endpoint. A sighting can repeat without creating a revision.

Listing adapters follow same-host, dated publication links. Set a registry `selector` and an optional `link_pattern` to narrow ambiguous index pages. A document index follows PDF links and extracts text from the first five pages with the bundled `pypdf` extractor, which runs as its own time-limited process. A fixed notice uses its configured content selector. Inaccessible pages, unsupported markup, missing extractors and exhausted request budgets appear in the JSON. Evidence is limited to 12,000 characters per revision. Source dates retain their original text alongside a UTC epoch when parseable. Date-only and timezone-free values use Europe/Berlin.

Each tick is sequential, counts redirects, and caps each decoded response at 4 MiB. A leaky bucket per host (`requests-ratelimiter`) allows one request every five seconds and twenty in ten minutes. The buckets live in `host-rates.sqlite3` beside the database, so separate runs share them. A read waits up to 20 seconds for its host's turn. The collector accepts at most three redirects within the source host (including its www alias). Each request has a four-second connect timeout, six-second read timeout and a 25-second deadline checked between chunks. The collector retains undelivered children after an index rotates, and retries them on later due polls. A 304 on an index still allows its children to be checked. More than 250 matching links in one index produces a coverage gap for the operator to narrow.

The collector dates HTML articles from publication metadata or an explicit publication label. A dated link, event time or deadline can identify a listing entry to fetch. These dates do not establish when an article appeared. A feed entry's own published date can date its linked article. Indexed PDFs currently have no publication date unless a future adapter can establish one. Feed titles can vary across issuers while sharing one evidence revision. A fixed notice includes its headline and inline dates and times in the evidence comparison. A moved feed GUID retains its report history and exposes the latest observed canonical address through `editorial_inputs.url`.

Mixed feeds report the position and reason for unreadable entries and retain the usable entries. Undelivered child URLs remain eligible for retry through a failed or empty index response. The endpoint records the index failure even if a child succeeds. The collector persists a server's Retry-After deadline by host as soon as it receives it. Overlapping ticks recheck this deadline before starting each request or redirect. A 429 or 503 without Retry-After pauses its host for ten minutes. A poll that meets a host pause, or a full bucket, is deferred: its due time moves just past the pause, its failure count and recorded gaps stay as they were, and its JSON row says `"deferred": true`. Only an endpoint's own errors count as failures and back off.

## Read feeds without missing items

Prefer a feed to a scraped page. Where an issuer's feed was found after the audit, add it as `poll_url` and set the adapter to `feed`. The audited `monitor_url` and `rss_url` stay unchanged.

Every feed and listing poll must overlap the previous one. The endpoint remembers the last 400 item identities. When the newest page shows none of them, items may have scrolled past unseen. For a feed with `"paginate": "<query parameter>"` the collector then reads older pages, up to ten, until it reaches a known item or the end of the feed. If an older page cannot be read, the memory is kept and the next poll repeats the walk. If no known item can be reached, the endpoint reports `continuity lost` for a day. Shorten that source's interval when this appears.

One feed can serve several issuers. Give every member the same `poll_url` and poll settings, and a `"tag"` equal to the feed category that names it. An item is credited to the members whose tag it carries. Items with no matching tag go to the members without a tag, so keep one such member to collect issuers that have no entry of their own. `berlin-de-pressemitteilungen` reads all Berlin press-portal issuers this way.

`interval_minutes` is the fastest pace. A response's `Cache-Control: max-age` postpones the next poll when it is longer. After a week of history a feed, listing or document index is polled about once per item it published that week, at most four times slower than configured. Fixed notices always keep their configured pace.

`feed-check` proves that a `poll_url` misses nothing. It reads each such source's audited address, the issuer's own feed if there is one and its monitored page otherwise, least recently checked first. The first read is a baseline. Any address that appears there later must also be collected. One still absent after three hours is listed under `missing` until it is collected, then counted as `late`. `feed-check --summary` shows all stored findings without reading the network. Run it on a slow timer, and treat a nonempty `missing` as a reason to keep or restore the old address.

The local public-source smoke command is `python -B -m scripts.editorial.smoke`. It loads the registry, samples all four adapter families, closes and reopens its temporary SQLite database, polls again, and reports disposal. A passing repeat must add a sighting to an existing report ID, revision ID and content hash. The summary counts newly discovered reports and new revisions of existing reports separately. Sample source failures appear individually. This check exercises collection and persistence only. The host can run the offline cases with `uv run pytest tests/test_editorial_collection.py tests/test_editorial_registry.py`.
