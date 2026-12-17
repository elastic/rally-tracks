## JOINS track

This track contains an artificial dataset intended to test JOIN operations with different key cardinalities.

The dataset can be generated using the scripts in the `_tools` directory.

### Example Documents

Main index: 

```json
{
  "id": 56,
  "@timestamp": 946728056,
  "key_1000": "56",
  "key_100000": "56",
  "key_200000": "56",
  "key_500000": "56",
  "key_1000000": "56",
  "key_5000000": "56",
  "key_100000000": "56",
  "field_0": "text with value 0_56",
  "field_1": "text with value 1_56",
  "field_2": "text with value 2_56",
  ...
  "field_99": "text with value 99_56"
}
```

The cardinality of the keys is the same as the key name, eg. `key_1000` will have 1000 different values in the dataset,
from `0` to `999` (unless the dataset is not big enough to contain all the keys of a given cardinality, 
eg. with a dataset of 1000 documents, `key_100000000` will contain only 1000 distinct keys, one per document).
The IDs and the timestamps are sequential.

### Parameters

This track allows to overwrite the following parameters using `--track-params`:

* `bulk_size` (default: 10000)
* `bulk_indexing_clients` (default: 8): Number of clients that issue bulk indexing requests.
* `ingest_percentage` (default: 100): Percentage of the corpus to ingest for the main index and the lookup indices with at least 1M distinct keys. The lookup indices with up to 500k distinct keys are loaded in full, including `lookup_idx_100000_f10_x10` with 1M rows.
* `intermediate_local_relation_max_size` (default: `300mb`): Setup sets `esql.intermediate_local_relation_max_size` as a transient cluster setting. It applies to the whole cluster until cleared or restarted. Use `--exclude-tasks=set-intermediate-local-relation-max-size` to leave the cluster setting alone.
* `max_concurrent_shards_per_node` (default 10): A number between 1 and 100 that defines how many concurrent threads will run per query in a node
* `number_of_replicas` (default: 1): This only applies to the main index (not to lookup indexes)
* `number_of_shards` (default: 5): This only applies to the main index (not to lookup indexes)
* `source_mode` (default: stored): Should the `_source` be `stored` to disk exactly as sent (the default), thrown away (`disabled`), or reconstructed on the fly (`synthetic`)
* `index_settings`: A list of index settings. Index settings defined elsewhere need to be overridden explicitly.
* `cluster_health` (default: "green"): The minimum required cluster health.
* `include_non_serverless_index_settings` (default: true for non-serverless clusters, false for serverless clusters): Whether to include non-serverless index settings.
* `auto_expand_replicas` (default: "0-all"): Set the auto_expand_replicas behaviour for lookup indices. Only applied on non-serverless clusters (or serverless operator), as the setting is not allowed on Serverless.
* `query_clients` (default 1): number of queries to be run in parallel
* `project_routing` (optional): a full ES|QL project routing expression (Lucene syntax). When set, `SET project_routing="<expr>";` is prepended to every ES|QL query. When unset (default), queries run unchanged. Examples: `_alias:my-project`, `_alias:p1,p2`, `_alias:_origin`, `_alias:*`.


### Subquery JOIN baselines

Use an 8 GiB Elasticsearch heap to match the nightly run (`--car=8gheap` when Rally provisions Elasticsearch). Wide 100k-key subqueries materialize the entire build side even with an outer `LIMIT 1`, so setup raises the default ES|QL limit of at most `100mb`. Lowering `ingest_percentage` does not shrink the 100k lookup index.

After setup, use `--include-tasks=tag:subquery` for the full set or `--include-tasks=tag:subquery_baseline` for the comparisons below. Compare the same task across builds with the same data, heap, shard layout and client count. Test mode checks the queries, not the performance differences.

| Task name fragment | What to compare |
|---|---|
| `100k_keys_count`, `100k_keys_payload_count`, `100k_keys_payload_count_batch1` | The INNER JOIN counts only rows or reads four right-side columns. `batch1` repeats the payload query with one shard per batch to expose repeated table builds and column copies. Use multiple base shards per node and leave `max_concurrent_shards_per_node` at its default for the other tasks. |
| `build_100k_limit1000`, `build_1M_limit1000` | Both lookup indices contain the same 100k keys, once per key in the 100k-row build and ten times per key in the 1M-row build. Both queries limit output to 1,000 rows. Compare each task across builds to measure changes in hash construction cost. |
| `prefilter_50_keys`, `postfilter_50_keys` | The INNER JOIN with the filter inside the subquery is the reference for both post-join filters. The predicate rejects nulls, so the LEFT OUTER and INNER results agree. |
| `prefilter_50_keys`, `prefilter_200_keys` | Compare INNER JOIN with 50 and 200 build keys against the same indexed probe key. Use each query as a baseline for measuring the benefit of runtime filtering at that selectivity. |
| `100k_keys_count`, `100k_group_count_sum` | Compare INNER JOIN with `IN` on unique keys, and LEFT OUTER JOIN on grouped counts with `INLINE STATS`. The comparisons exercise unique-key lookups rather than the duplicate-capable JOIN path. |

### License

According to the [Open Data Law](https://opendata.cityofnewyork.us/open-data-law/) this data is available as public domain.
