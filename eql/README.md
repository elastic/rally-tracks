## EQL track

This track contains endgame data from SIEM demo cluster and can be downloaded from: https://rally-tracks.elastic.co/eql/endgame-4.28.2-000001-documents.json.bz2
(The 1k test file can be downloaded from https://rally-tracks.elastic.co/eql/endgame-4.28.2-000001-documents-1k.json.bz2)

### Parameters

This track allows to overwrite the following parameters using `--track-params`:

* `bulk_size` (default: 5000)
* `bulk_indexing_clients` (default: 8): Number of clients that issue bulk indexing requests.
* `ingest_percentage` (default: 100): A number between 0 and 100 that defines how much of the document corpus should be ingested.
* `number_of_replicas` (default: 0)
* `number_of_shards` (default: 5)
* `index_settings`: A list of index settings. Index settings defined elsewhere (e.g. `number_of_replicas`) need to be overridden explicitly.
* `cluster_health` (default: "green"): The minimum required cluster health.
* `error_level` (default: "non-fatal"): Available for bulk operations only to specify ignore-response-error-level.
* `cluster` (default: '') Cluster name configured on the target ES host as a remote cluster to allow execution of CCS queries.
* `post_ingest_sleep` (default: false): Whether to pause after ingest and prior to subsequent operations.
* `post_ingest_sleep_duration` (default: 30): Sleep duration in seconds.

### Query Selection

The queries have been selected using the following criterias:

* **Isolation**: A query should capture the performance impact of an individual feature or a specific invocation of a feature.
* **Focus on EQL**: The main focus is to test language features specific to EQL and not features of ES itself.
* **Runtime**: Queries should not run longer than ~3s to reach a target throughput of at least 0.3qps. Because we aim to have at least 50 iterations of each query per nightly run to get enough statistical information, longer running queries would become too expensive.

### Challenge Configuration

The newer tasks in this track aim to measure the request latency and not the maximal throughput. This assumes that the main access pattern for EQL is interactive where one or more users issue successive requests (as opposed to a batch process that maximizes query throughput). Hence, they use the `target-throughput` property to avoid congestion. The `target-throughput` should be chosen low enough such that it can be met by the benchmark (check whether it matches the Max Throughput statistic in the report).

The `warmup-iterations` property has been chosen such that the measurement phase sees stable response times. This can be verified by analyzing the reported measurements in the `rally-metrics-*` index (or by checking that the 95th percentile is close to the median).

### `esql-eql-command` challenge

The `esql-eql-command` challenge runs the same event, sequence and sample queries through `_eql/search` and through the ES|QL `EQL` source command, so the overhead of going through ES|QL is visible. It belongs to this track because each command task needs an `_eql/search` twin on the same data and cluster to be compared with, and this track holds the EQL corpus and the EQL queries. It indexes the corpus like the `default` challenge. The `EQL` command exists only in snapshot builds of Elasticsearch: the tasks that use it fail on release builds and on serverless, and the integration tests skip this challenge there.

Each `eql_search_<name>` task runs an EQL query through `_eql/search`, and `esql_eql_<name>` runs the same query with the same size through the command:

* `condition_noMatches`: `any where false` runs no search on either side. `_eql/search` resolves only the fields that the query names and the timestamp field, while the command resolves every field of the index pattern, plans with all of them and returns one column per field.
* `condition_allMatches`: 10 events of any category. The command fetches every mapped field of a type it supports through the fields API, while `_eql/search` returns `_source`.
* `condition_allMatches_size1000`: 1000 events, through two command tasks. `esql_eql_condition_allMatches_size1000_source` keeps only `METADATA _source`, which makes the work on the shards the same as for `_eql/search`, and `esql_eql_condition_allMatches_size1000` fetches every field. Both end in `LIMIT 1000`, so that the result does not depend on the default `LIMIT`.
* `sequence_2stages_baseline` and `sequence_2stages_size1000`: 10 and 1000 sequences, each one two rows in ES|QL. The size 1000 command has `LIMIT 2000`, because the default `LIMIT` of 1000 rows would cut the result.
* `sample_byHostName`: a sample query keyed by `host.name`.

Other command tasks have no `_eql/search` twin:

* `esql_eql_condition_noMatches_profile` and `esql_eql_condition_allMatches_size1000_profile` run the same queries as `esql_eql_condition_noMatches` and `esql_eql_condition_allMatches_size1000` as `esql-profile` operations, so that their results also report the time spent resolving indices (`indices_resolution.took_ms`), planning and in each operator. This splits the overhead of the command into field resolution and converting the response into pages.
* `esql_eql_condition_allMatches_size1000_stats` (`| STATS c = COUNT(*) BY host.name`), `esql_eql_condition_allMatches_size1000_where_sort` (`| WHERE event.category == "process" | SORT @timestamp DESC | LIMIT 100`) and `esql_eql_sequence_2stages_size1000_stats` (`| STATS ... BY _sequence_stage`) run the rest of an ES|QL pipeline on the coordinating node over the 1000 events or sequences of the EQL query. Compare them with `eql_search_condition_allMatches_size1000` and `eql_search_sequence_2stages_size1000`. The command fetches only the fields that the rest of the query uses.

`esql_from_where_in_eql` runs an `EQL` subquery in `WHERE ... IN` and `esql_from_where_in_literal` filters on the same values as a list. Both count the same documents: the default `LIMIT` of ES|QL does not apply inside the subquery, so its result is bounded only by the `size` of 10000. `esql_from_where_in_eql_noMatches` runs the subquery `process where false`, which runs no search, so its difference to `esql_from_where_in_literal` is mostly the cost of resolving the fields of the EQL source, while `esql_from_where_in_eql` also includes the EQL search. An EQL source makes ES|QL resolve every field of every index pattern in the query. `FROM` names `endgame-4.28.2-000001` while the subquery uses `endgame-4.28*`, so ES|QL resolves the two patterns separately, as for two different indices; with the same pattern on both sides it would resolve it once. Since `FROM` targets a single index with a single mapping, these tasks understate the field resolution cost of a query whose `FROM` pattern matches many indices with many fields, such as `FROM big-*`. All three are `esql-profile` operations. Unlike `esql`, Rally's `esql-profile` does not fail a request whose results are partial.

The `_eql/search` tasks of this challenge set the `raw-response` option of the track's `eql` runner, so that Rally does not parse their responses, like its `esql` runner. The other EQL tasks do not set it. This challenge does not use the `cluster` parameter.

The size 1000 tasks run 25 warmup and 50 measured iterations per client, like the tasks with a target throughput of 0.3, rather than the 50 and 100 of the 1 qps tasks of the `default` challenge, to keep the challenge short. The `sequence_2stages_size1000` tasks have a target throughput of 0.5 rather than 1: their requests take 1.5 to 1.8 seconds, and at 1 qps each of the two clients has only 2 seconds per request, so a small slowdown would make requests queue and inflate the latency.
