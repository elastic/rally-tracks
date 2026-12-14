## ES|QL rally tracks

### Parameters

This track allows to overwrite the following parameters using `--track-params`:

* `bulk_size` (default: 10000)
* `bulk_indexing_clients` (default: 8): Number of clients that issue bulk indexing requests.
* `ingest_percentage` (default: 100): A number between 0 and 100 that defines how much of the document corpus should be ingested. It will be applied to the main index and to the large join indexes (ie. not to join indexes with up to 500K documents)
* `max_concurrent_shards_per_node` (default 10): A number between 1 and 100 that defines how many concurrent threads will run per query in a node
* `number_of_replicas` (default: 1): This only applies to the main index (not to lookup indexes)
* `number_of_shards` (default: 5): This only applies to the main index (not to lookup indexes)
* `source_mode` (default: stored): Should the `_source` be `stored` to disk exactly as sent (the default), thrown away (`disabled`), or reconstructed on the fly (`synthetic`)
* `index_mode` (default: not set): sets `index.mode` on the `unmapped_bench_*` indices of the `esql_unmapped_fields` challenge. `standard` and `logsdb` work, with or without `source_mode: synthetic`. `time_series` is rejected, because the mappings have no `index.routing_path`, and `lookup` needs `number_of_shards: 1`. A rejected index creation does not fail the challenge: Rally keeps retrying its cluster health wait, so the run hangs instead of erroring.
* `unmapped_flattened` (default: false): makes the `unmapped_bench_*` indices of the `esql_unmapped_fields` challenge keep the fields that their mappings do not declare in the flattened `_unmapped` sink of the strict columnar index modes, by setting `dynamic: flattened` at the root instead of `dynamic: false`. Use it with `index_mode: columnar` and `source_mode: synthetic`. Without it a columnar index drops the fields that its mapping does not declare, so the unmapped-field queries return nothing. The sink needs a snapshot build, or the `es.flattened_unmapped_fields_feature_flag_enabled` system property.
* `index_settings`: A list of index settings. Index settings defined elsewhere need to be overridden explicitly.
* `cluster_health` (default: "green"): The minimum required cluster health.
* `include_non_serverless_index_settings` (default: true for non-serverless clusters, false for serverless clusters): Whether to include non-serverless index settings.
* `auto_expand_replicas` (default: "0-all"): Set the auto_expand_replicas behaviour for lookup indices.
* `query_clients` (default 1): number of queries to be run in parallel
* `query_iterations` (default 100): number of itrerations per query 
* `n_indices` (default 5): how many indices the track creates (`idx_1` … `idx_{n_indices-1}` plus `idx_0`). The wide `LIMIT BY` benchmarks use `FROM idx_*` and include every `field_<p>_*` family that exists for those indices (`p` is `0` for `idx_0`, and `i % 20` for `idx_i`, matching each index’s mapping template).
* `n_fields` (default 500): how many keyword columns each family has in the mappings (`field_<p>_0` … `field_<p>_{n_fields-1}`); the wide `LIMIT BY` benchmarks list the same count per active prefix.
* `n_unmapped_fields` (default 998): number of projected fields used by the `esql_unmapped_fields` challenge for the "allfields" variants.

### `esql_unmapped_fields` challenge notes

This challenge benchmarks `SET unmapped_fields="load"` and `"LOAD_ALL"` against `nullify` and mapped baselines over dense and sparse corpora. It includes:

* single-index unmapped queries (`load` and `nullify`)
* mixed mapped+unmapped queries (`mix_load` and `mix_nullify`)
* `_source` variants on mapped-only queries
* cast probes, two-field-extraction probes (`*_2fe_*`), and targeted filter/sort probes (`*_keep_10fields_*`)
* PUNK single-type probes (`unmapped_typed_*`) — see below
* `LOAD_ALL` probes (`unmapped_load_all_<density>`, `unmapped_mix_load_all_<density>`, `unmapped_mix_load_all_{filter,sort}_10fields_<density>`): `LOAD_ALL` returns every unmapped field in one `_unmapped_fields` column whatever the query names, so unlike `load` these have no field count
* partial-mapping probes (`unmapped_partial_{default,load,load_all}_p{10,50,90}_dense`, `unmapped_partial_agg_*_p10_dense`): the dense corpus indexed with 10, 50 or 90 percent of its fields mapped
* `LIMIT` sweep over the fully mapped dense index (`unmapped_full_mapped_{default,load_all}_limit{10,100,1000,10000}_dense`)

The unmapped-fields challenge defaults bulk indexing to `bulk_size: 500` because dense documents are very wide. Passing `bulk_size` overrides it.

A sort on an unmapped field over the mixed dense indices (`unmapped_mix_load_all_sort_10fields_dense`) is slow. It therefore runs `slow_warmup_iterations` (default 3) warmup and `slow_iterations` (default 20) timed iterations instead of 100 and `query_iterations`. The older `unmapped_mix_load_sort_keep_10fields_dense` has the same cost and still runs 100 and 100, so a full run of the challenge takes hours; exclude it with `exclude.tasks` for a faster run.

The four `LOAD_ALL` filter and sort probes over the mixed indices return every column, where the older `LOAD` and default probes keep 10 fields. To compare like with like, each has a default and a `LOAD` baseline without `KEEP` (`unmapped_mix_{default,load}_{filter,sort}_all_{dense,sparse}`). All twelve carry the `full_width` tag, so `include.tasks: ["tag:setup", "tag:full_width"]` runs just that comparison.

The `nightly` tag marks a lean subset (the partial-mapping probes and the full-mapped probes, including the `LIMIT` sweep, for `default` and `LOAD_ALL`) that avoids the slow full-width sorts: `include.tasks: ["tag:setup", "tag:nightly"]`.

#### Frozen tier (`esql_unmapped_fields_snapshot`, `esql_unmapped_fields_frozen`)

Two challenges, both off by default, measure `default`, `load`, `LOAD_ALL` and `_source` on partially mounted searchable snapshots (`storage=shared_cache`):

* `esql_unmapped_fields_snapshot` indexes the dense and sparse corpora (fully mapped and unmapped twins), force-merges them to one segment and snapshots them into a repository. Re-running it against the same repository deletes the previous snapshot of that name first.
* `esql_unmapped_fields_frozen` mounts those snapshots as `frozen_unmapped_bench_*` and, for every density and mode, clears the shared cache and runs a `_cold` task (one iteration) and a `_warm` task. It needs a cluster with a frozen node and the snapshot from the first challenge.

Track parameters: `snapshot_repo_name` (default `esql-unmapped`), `snapshot_repo_type` (default `fs`), `snapshot_repo_settings` (default `{"location": "esql_unmapped_snapshots"}`; an `fs` location must be under `path.repo`), `snapshot_name` (default `unmapped-dense-sparse`), `query_iterations` (default 100, warm task).

The snapshot challenge creates its indices from the same mappings as `esql_unmapped_fields`, so `source_mode` and `index_mode` apply to it too, and the snapshot (and so the mounted indices) keeps them. `source_mode: synthetic` needs a trial licence; without one Elasticsearch silently falls back to stored source.

#### Data generation

The corpus files for this challenge are generated by:

```bash
python esql/_tools/generate_unmapped_data.py --output-dir /path/to/esql_unmapped
python esql/_tools/generate_unmapped_typed_data.py --output-dir /path/to/esql_unmapped
```

Upload the generated `.bz2` files with the standard GCP track data upload process to:

* `gs://rally-tracks/esql_unmapped/`

Rally downloads the uploaded corpus files from `https://rally-tracks.elastic.co/esql_unmapped/`, as referenced by:

* `esql/unmapped_full_mapping.json`
* `esql/unmapped_no_mapping.json`
* `esql/unmapped_typed_mapping.json`

#### Interpreting results

For direct comparisons, use matched query shapes and densities:

* `unmapped_nullify_<count>_<density>` vs `unmapped_load_<count>_<density>` for direct unmapped-fields cost
* `unmapped_mix_nullify_<count>_<density>` vs `unmapped_mix_load_<count>_<density>` for mixed mapped/unmapped indices
* `unmapped_mapped_<count>_<density>` vs `unmapped_mapped_load_<count>_<density>` for mapped-only controls
* `unmapped_mapped_source_<count>_<density>` vs `unmapped_mapped_load_source_<count>_<density>` for `_source`-inclusive mapped controls

The `*_filter_keep_10fields_*` and `*_sort_keep_10fields_*` probes are targeted checks. Their filters and sorts can change row populations between `nullify` and `load`, so keep them separate from the primary cost comparisons.

#### PUNK single-type probes (`unmapped_typed_*`)

These probes exercise `PotentiallyUnmappedSingleTypeEsField` in Elasticsearch: a field mapped to exactly one non-keyword type in some indices and unmapped in others (as opposed to the plain-keyword unmapped case covered by the rest of this challenge). They use a separate, small corpus (`unmapped_bench_typed*`, 100k docs) and two dedicated indices, `unmapped_bench_typed_mapped` (`typed_long`/`typed_double`/`typed_boolean`/`typed_ip`/`typed_datetime` mapped to their real types) and `unmapped_bench_typed_no_mapping` (`dynamic: false`, same corpus).

Per type, the probes cover:

* `unmapped_typed_{nullify,load}_<type>` — bare `KEEP` on the unmapped-only index
* `unmapped_typed_mix_{nullify,load}_<type>` — mixed mapped+unmapped index; a bare `KEEP` under `load` triggers the PUNK auto-cast (any type with a matching `TO_X` converter auto-casts, which covers all 5 types here)
* `unmapped_typed_mix_load_cast_<type>` — same query with an explicit `TO_LONG`/`TO_DOUBLE`/`TO_BOOLEAN`/`TO_IP`/`TO_DATETIME` cast; expected to track the bare-`KEEP` `load` variant closely, since the auto-cast already applies
* `unmapped_typed_mix_load_where_<type>` — `boolean`/`ip`/`datetime` only — a `WHERE` comparison against a string literal, exercising the narrower *implicit-cast-in-expression* mechanism (only `datetime`, `date_nanos`, `ip`, `version`, `boolean` get this; numeric types need an explicit `TO_X` in expressions even though the field itself still auto-casts under a bare `KEEP`)

#### FILLNULL probes (`fillnull_*`)

These probes ([elastic/elasticsearch#163220](https://github.com/elastic/elasticsearch/issues/163220)) measure the runtime cost of `FILLNULL`, which is rewritten to `EVAL` + `COALESCE`: a filled column becomes a `COALESCE` reference rather than a field, so filters, TopN and grouping can no longer be pushed to Lucene, and each filled column copies the page's block array. They reuse the `unmapped_bench_full_mapped_{dense,sparse}` indices — `dense` is mostly non-null (fill is a no-op but still pays the rewrite cost) and `sparse` is mostly null (fill is active) — and require `FILLNULL` on the target cluster (snapshot / 9.7+).

Every probe is paired with the identical query without `FILLNULL`, so the cost is the ratio of the two:

* `fillnull_one_column_<density>` vs `fillnull_one_column_baseline_<density>` — the cost of filling one column
* `fillnull_filter_<density>` vs `fillnull_filter_baseline_<density>` — `WHERE field_0 < "8000"` on a filled column (no Lucene pushdown); the predicate excludes the fill sentinel so both queries return the same rows
* `fillnull_sort_<density>` vs `fillnull_sort_baseline_<density>` — `SORT <filled> | LIMIT` (no Lucene TopN)
* `fillnull_stats_<density>` vs `fillnull_stats_baseline_<density>` — `STATS ... BY <filled keyword>` (no ordinals)
* `fillnull_all_<density>` vs `fillnull_all_baseline_<density>` — `FILLNULL DEFAULT ON *` over the wide index (998 columns)
* `fillnull_all_keep100_<density>` vs `fillnull_all_keep100_baseline_<density>` — the same `ON *` with a `KEEP` of 100 columns before it

Compare `dense` against `sparse` for the mostly-non-null vs mostly-null cost of the same probe.

### `nested-any` and `nested-expand` challenges

Benchmark the ES|QL `NESTED_ANY(collection, predicate)` function and the `NESTED_EXPAND` command over a synthetic collection of parent documents with nested children ([elastic/rally-tracks#1347](https://github.com/elastic/rally-tracks/issues/1347)). The data is generated by `track.py`, seeded and independent of the number of indexing clients, so nothing has to be downloaded and none of the corpora of the other challenges are used.

`NESTED_ANY` and `NESTED_EXPAND` are registered only on snapshot builds of Elasticsearch. A release build needs the nested feature flag.

The challenges delete and recreate only the index `nested_products`. Run them only against a dedicated benchmark cluster.

#### Dataset

Index `nested_products`, one shard and no replicas by default:

| Field | Type |
|---|---|
| `product_id` | `keyword` |
| `items` | `nested` |
| `items.sku` | `keyword`, `"a"` for the fraction `native_selectivity` of the children and `"b"` for the rest |
| `items.qty` | `integer`, uniform in 1..20 |
| `items.price` | `double`, whole numbers uniform in 1..50 |

Example document:

```json
{"product_id": "p7", "items": [{"sku": "b", "qty": 18, "price": 39}, {"sku": "a", "qty": 8, "price": 50}, {"sku": "b", "qty": 5, "price": 13}]}
```

The defaults give 100,000 parents with 100 children each, which is 10,000,000 nested documents. Each child is `"a"` independently with probability `native_selectivity`, so the share of parents with at least one `"a"` child is `1 - (1 - native_selectivity) ^ children`.

#### Parameters

These challenges read the shared parameters above (`cluster_health`, `query_clients`, `source_mode`), use their own defaults for `bulk_size`, `bulk_indexing_clients`, `number_of_shards` and `number_of_replicas`, and add the following:

* `parents` (default: 100000): Number of parent documents. Use 1000 for a smoke test. `--test-mode` caps it at 100.
* `children` (default: 100): Nested children per parent. `--test-mode` caps it at 10.
* `native_selectivity` (default: 0.01): Probability that a child has `sku == "a"`.
* `seed` (default: 42): Seed of the generator.
* `bulk_size` (default: 1000): Parents per bulk request.
* `bulk_indexing_clients` (default: 4)
* `number_of_shards` (default: 1)
* `number_of_replicas` (default: 0)
* `max_num_segments` (default: 1): Segments that the force merge before the queries leaves.
* `warmup_iterations` (default: 20) and `query_iterations` (default: 100): Warmup and measured iterations of every query.

#### Challenge `nested-any`

Deletes and recreates `nested_products`, indexes, refreshes and force merges, then runs every query with `STATS c = COUNT(*)`, which keeps the response small and the scan unbounded by a default `LIMIT`:

| Operation | `NESTED_ANY` predicate | Measures |
|---|---|---|
| `nested-any-exists` | `true` | collection existence check, run by Lucene as a nested query |
| `nested-any-native` | `items.sku == "a"` | fully native predicate, run by Lucene as a nested query |
| `nested-any-compute` | `items.qty * items.price > 100` | child loading plus ES\|QL evaluation |
| `nested-any-mixed` | `items.sku == "a" AND items.qty * items.price > 100` | child loading plus ES\|QL evaluation of both conjuncts; the baseline for partial pushdown |
| `nested-any-no-match` | `items.sku == "a" AND items.qty * items.price > 10000` | child loading with no match, so no parent stops early |

Only the first two predicates are pushed to Lucene. A conjunction is pushed only when every conjunct translates to a query, and `items.qty * items.price > 100` does not, so ES\|QL loads every child for `nested-any-mixed` and `nested-any-no-match` and evaluates the whole predicate, as for `nested-any-compute`. They differ from it only in how soon a parent can stop being read: at its first child that matches the whole predicate, or never. Once Elasticsearch splits the conjuncts of a `NESTED_ANY` predicate, `items.sku == "a"` filters the children in Lucene for these two operations, and comparing them against a run on a build without that split measures the gain.

The remaining operations vary the predicate and what surrounds it:

| Operation | `NESTED_ANY` predicate or query shape | Measures |
|---|---|---|
| `nested-any-range-native` | `items.qty > 18 AND items.price > 45` | several numeric comparisons |
| `nested-any-conjunctions-native` | `items.sku == "a" AND items.qty > 10 AND items.price > 25` | three conjuncts that all translate to Lucene queries |
| `nested-any-conjunctions-mixed` | `items.sku == "a" AND items.qty > 10 AND items.qty * items.price > 500` | two translatable conjuncts and one that is not |
| `nested-any-function` | `items.sku == "a" AND ABS(items.qty - 10) > 8` | a function call in the predicate |
| `nested-any-or-native` | `items.sku == "a" OR items.qty > 19` | a disjunction of translatable predicates |
| `nested-any-or-mixed` | `items.sku == "a" OR items.qty * items.price > 900` | a disjunction with a predicate that is not translatable |
| `nested-any-negated` | `NOT NESTED_ANY(items, items.sku == "a")` | negation outside the function |
| `nested-any-negated-mixed` | `NOT NESTED_ANY(items, <`nested-any-mixed` predicate>)` | negation of a predicate that is not pushed |
| `nested-any-two-predicates` | `NESTED_ANY(items, items.sku == "a") AND NESTED_ANY(items, items.qty * items.price > 900)` | two calls on one collection |
| `nested-any-parent-filter` | `product_id < "p2" AND NESTED_ANY(items, <`nested-any-mixed` predicate>)` | a filter on the parent next to the function |
| `nested-any-limit` | `NESTED_ANY(items, <`nested-any-mixed` predicate>) \| LIMIT 10` | a limit that stops the scan early |

Indexing throughput is reported in parent documents per second; every parent carries `children` nested documents.

#### Challenge `nested-expand`

Indexes the same way, then runs `NESTED_EXPAND items`, which produces one row per child, followed by other commands. Every query ends in an aggregation or a limit, so the response stays small while the expansion produces up to `parents * children` rows:

| Operation | Query after `NESTED_EXPAND items` | Measures |
|---|---|---|
| `nested-expand-count` | `STATS c = COUNT(*)` | expanding every child |
| `nested-expand-native` | `WHERE items.sku == "a"` | a filter on a keyword child field |
| `nested-expand-compute` | `WHERE items.qty * items.price > 100` | a filter that ES\|QL evaluates |
| `nested-expand-mixed` | `WHERE items.sku == "a" AND items.qty * items.price > 100` | both kinds of filter |
| `nested-expand-no-match` | `WHERE items.sku == "a" AND items.qty * items.price > 10000` | a filter that no child passes |
| `nested-expand-sum` | `STATS s = SUM(items.qty * items.price)` | an aggregation over a computed child value |
| `nested-expand-group-by-parent` | `STATS c = COUNT(*) BY product_id \| STATS n = COUNT(*)` | grouping the children by their parent |
| `nested-expand-group-by-child` | `STATS c = COUNT(*) BY items.sku \| SORT items.sku \| LIMIT 1 \| KEEP c` | grouping by a child field, keeping the count of the `"a"` group |
| `nested-expand-limit` | `LIMIT 1000` | a limit that stops the expansion early |
| `nested-expand-parent-filter` | `WHERE product_id < "p2"` before the command | a filter on the parent before the expansion |
| `nested-expand-top-n` | `EVAL total = items.qty * items.price \| SORT total DESC \| LIMIT 10` | a top N over all children |

#### Checking the results

Rally does not look at the values that a query returns. `_tools/verify_nested_results.py` regenerates the data with the same seed, computes the value that each query returns, such as how many parents a predicate matches, and compares it with the result of each query. Run it against the cluster with the same parameters as the race, with a Python that has `esrally` installed:

```bash
python esql/_tools/verify_nested_results.py --parents 100000 --children 100 --native-selectivity 0.01 --seed 42
```

Use it to confirm that a baseline and a candidate build return identical results before comparing timings.

### Snapshot parameters
* `snapshot_counts` (default: `100`) - Specifies the number of back to back snapshots to issue and wait until all have completed. Applicable only to [many-shards-snapshots challenge](#many-shards-snapshots-many-shards-snapshots).
* `snapshot_repo_name` (default: `logging`) - Snapshot repository name.
* `snapshot_repo_type` (default: `s3`) - Other valid choices can be `gcs` and `azure`.
* `snapshot_repo_settings` (default:
```
{
    "bucket": snapshot_bucket | default("test-bucket"),
    "client": "default",
    "base_path": snapshot_base_path | default("observability/logging"),
    "max_snapshot_bytes_per_sec": -1,
    "readonly": snapshot_repo_readonly | default(true)
}
```
Setting that can also be set with separate parameters is `snapshot_bucket`, `snapshot_base_path` and `snapshot_repo_readonly`
* `snapshot_name` (default: `logging-test`) Snapshot name when creating or to recover. Used as a prefix in case more than one snapshot is taken.
* `restore_data_streams` (default: `logs-*`) Specifies data streams for `restore-snapshot` and `create-snapshot` operations.
* `snapshot_metadata` (default: `{}`) Metadata to set when creating a snapshot. Used in `create-snapshot` operation.



### License

According to the [Open Data Law](https://opendata.cityofnewyork.us/open-data-law/) this data is available as public domain.
