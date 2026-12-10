## Wikipedia Search track

This track benchmarks

The dataset is derived from a dump of Wikipedia available here:
https://dumps.wikimedia.org/enwiki/latest/enwiki-latest-pages-articles-multistream.xml.bz2.

Each page is formatted into a JSON document with the following fields:

title: Page title
namespace: Optional namespace for the page. [Namespaces](https://en.wikipedia.org/wiki/Wikipedia:Namespace) allow for the organization and separation of content pages from administration pages.
content: Page content.
redirect: If the page is a redirect, the target of the redirection. In this case, the content is empty.

Fields that do not have values have been left out.

### Generating the document dataset

To regenerate the dataset from scratch, first download an archive
of Wikipedia dumps from [this link](https://dumps.wikimedia.org/enwiki/latest/enwiki-latest-pages-articles-multistream.xml.bz2) (~21GB).

Then run this command:

```bash
python _tools/parse_documents.py <path_to_xml_bz2_file> | pbzip2 -9 -k -m2000 > pages.json.bz2
```

### Generating clickstream probability distribution

To generate the probability distribution of the most frequent queries in a specific month from the Wikimedia clickstream, please execute the following command

```bash
python3 _tools/parse_clicks.py --year 2023 --month 6 --lang en > queries.csv
```

### Example Document

```json
{
  "title": "Anarchism",
  "content": "{{short description|Political philosophy and movement}}\n{{other uses}}\n{{redirect2|Anarchist|Anarchists|other uses|Anarchist (disambiguation)}}\n{{distinguish|Anarchy}}\n{{good article}}\n{{pp-semi-indef}}\n{{use British English|date=August 2021}}\n{{use dmy dates|date=August 2021}}\n{{Use shortened footnotes|date=May 2023}}\n{{anarchism sidebar}}\n{{basic forms of government}}\n\n'''Anarchism''' is a [[political philosophy]] and [[Political movement|movement]] that is skeptical of all justifications for [[authority]] and seeks to abolish the [[institutions]] it claims maintain unnecessary [[coercion]] and [[Social hierarchy|hierarchy]], typically including [[government]]s,<ref name=\":0\">{{Cite book |title=The Desk Encyclopedia of World History |publisher=[[Oxford University Press]] |year=2006 |isbn=978-0-7394-7809-7 |editor-last=Wright |editor-first=Edmund |location=New York |pages=20\u201321}}</ref> [[State (polity)|nation states]],{{sfn|Suissa|2019b|ps=: \"...as many anarchists have stressed, it is not government as such that they find objectionable, but the hierarchical forms of government associated with the nation state.\"}} [[law]] and [[law enforcement]],<ref name=\":0\" /> and [[capitalism]]. Anarchism advocates for the replacement of the state with [[Stateless society|stateless societies]] or other forms of [[Free association (communism and anarchism)|free associations]]. As a historically [[left-wing]] movement, this reading of anarchism is placed on the [[Far-left politics|farthest left]] of the [[political spectrum]], usually described as the [[libertarian]] wing of the [[socialist movement]] ([ ..."
}
```

### Parameters

This track accepts the following parameters with Rally 0.8.0+ using `--track-params`:
- General settings:
  - `base_url` (default: `https://rally-tracks.elastic.co/wikipedia`): Specifies the bucket path from where to download the data set.
- Index settings:
  - `number_of_replicas` (default: `0`)
  - `number_of_shards` (default: `1`)
  - `index_mapping_type` (default: `minimal`)
- Initial indexing:
  - `initial_indexing_bulk_clients` (default: `5`)
  - `initial_indexing_bulk_size` (default: `500`)
  - `initial_indexing_ingest_percentage` (default: `100`)
  - `initial_indexing_bulk_warmup_time_period` (default: `40` )
- Standalone search:
  - `standalone_search_clients` (default: `20`)
  - `standalone_search_time_period` (default: `300`)
  - `standalone_search_warmup_time_period` (default: `10`)
- Application search:
  - `application_search_clients` (default: `20`)
  - `application_search_time_period` (default: `300`)
  - `application_search_warmup_time_period` (default: `10`)
- Concurrent search & indexing:
  - `parallel_indexing_bulk_clients` (default: `1`)
  - `parallel_indexing_bulk_size` (default: `500`)
  - `parallel_indexing_bulk_warmup_time_period` (default: `10`)
  - `parallel_indexing_bulk_target_throughput` (default: `1`)
  - `parallel_indexing_search_clients` (default: `20`)
  - `parallel_indexing_search_time_period`: (default: `300`)
  - `parallel_indexing_search_warmup_time_period` (default: `10`)
  - `parallel_indexing_target_throughput`: (default: `100`)

### Autoscale parameter conventions

The three autoscale challenges (`ingest-autoscale`, `search-autoscale`, `ingest-search-autoscale`) share these conventions:

- Phase count is driven by array length:
  - `search-autoscale` and `ingest-search-autoscale`: `len(as_warmup_time_periods)`
  - `ingest-autoscale`: `len(as_ingest_clients)`
- Non-settings `as_*` arrays (`as_warmup_time_periods`, `as_time_periods`, `as_search_clients`, `as_ingest_clients`, target throughputs, …) are indexed directly (`array[i]`). Every co-indexed array must be the same length as the phase driver; a shorter list fails track rendering with an index error.
- Target throughput arrays (`as_search_target_throughputs`, `as_ingest_target_throughputs`) use `-1` to mean unlimited throughput. Any positive value caps throughput in operations per second.
- `as_settings` (default: `[{}]`) applies Elasticsearch settings before each phase. Unlike the other arrays, `as_settings` is selected via modulo (`i % len(as_settings)`), so a 1-element array repeats for every phase and extra entries beyond the phase count are ignored. Each element is a flat object of settings under their natural Elasticsearch names; you do not specify persistent or transient. Keys starting with `index.` are applied to the index via `PUT /<index>/_settings`; all other keys are applied as cluster settings via `PUT /_cluster/settings` as persistent settings (transient is not used because it is deprecated in Elasticsearch). Index settings must keep the canonical `index.` prefix — a bare index setting name would be treated as a cluster setting and rejected by Elasticsearch. An empty object (`{}`) or `null` emits no step, so a phase can opt out. Settings are sticky in Elasticsearch — a value set in one phase persists into later phases until explicitly changed, so a phase that needs a different value must set it itself. The settings step retries transient connection/timeout failures (`as_settings_retries`, default: 3; a `400` for an invalid setting is never retried and fails immediately). Under Rally's default `--on-error=continue`, a failed settings step from an API error (such as an invalid setting value) is recorded as an error but the run proceeds with the setting unapplied (a connection error still aborts the run); pass `--on-error=abort` when settings correctness is essential to the measurement so the run halts on any settings failure. Example:

```json
{
  "as_settings": [
    { "index.number_of_replicas": 0, "index.refresh_interval": "-1" },
    { "index.number_of_replicas": 1, "index.refresh_interval": "5s", "indices.recovery.max_bytes_per_sec": "200mb" }
  ]
}
```

### Parameters for ingest-autoscale challenge

- Initial indexing:
  - `initial_ingest_clients` (default: 4)
  - `initial_ingest_bulk_size` (default: 100)
- Ingest Operations:
  - `ingest_bulk_size` (default: 100)
  - `as_warmup_time_periods` (default: [600,600,600,600,600])
  - `as_time_periods` (default: [1800,1800,1800,1800,1800])
  - `as_ingest_clients` (default: [1,2,4,8,16])
  - `as_ingest_target_throughputs` (default: [-1,-1,-1,-1,-1])
  - `as_settings` (default: [{}])
  - `as_settings_retries` (default: 3)

When `as_ingest_target_throughputs` is a positive number, the ingest throughput formula in documents per second is `ingest_bulk_size * as_ingest_target_throughputs`.

### Parameters for search-autoscale challenge

- Initial indexing:
  - `initial_ingest_clients` (default: 4)
  - `initial_ingest_bulk_size` (default: 100)
- Search Operations:
  - `search_size` (default: 10)
  - `as_warmup_time_periods` (default: [600,600,600,600,600])
  - `as_time_periods` (default: [1800,1800,1800,1800,1800])
  - `as_search_clients` (default: [1,2,4,8,16])
  - `as_search_target_throughputs` (default: [-1,-1,-1,-1,-1])
  - `as_settings` (default: [{}])
  - `as_settings_retries` (default: 3)

When `as_search_target_throughputs` is a positive number, the search throughput formula in documents per second is `search_size * as_search_target_throughputs`.

### Parameters for ingest-search-autoscale challenge

- Initial indexing:
  - `initial_ingest_clients` (default: 4)
  - `initial_ingest_bulk_size` (default: 100)
- Operations:
  - `as_warmup_time_periods` (default: [600,600,600,600,600])
  - `as_time_periods` (default: [1800,1800,1800,1800,1800])
  - `as_settings` (default: [{}])
  - `as_settings_retries` (default: 3)
- Ingest Operations:
  - `ingest_bulk_size` (default: 100)
  - `as_ingest_clients` (default: [1,2,4,8,16])
  - `as_ingest_target_throughputs` (default: [-1,-1,-1,-1,-1])
- Search Operations:
  - `search_size` (default: 10)
  - `as_search_clients` (default: [1,2,4,8,16])
  - `as_search_target_throughputs` (default: [-1,-1,-1,-1,-1])

When `as_ingest_target_throughputs` is a positive number, the ingest throughput formula in documents per second is `ingest_bulk_size * as_ingest_target_throughputs`.
When `as_search_target_throughputs` is a positive number, the search throughput formula in documents per second is `search_size * as_search_target_throughputs`.

### Parameters for parallel-update-search challenge

Initial ingest of the full corpus, wait for merges to settle, then run a single parallel phase that updates a percentage of the corpus (by re-indexing the same documents) at a target docs/s while running queries. The search task runs until the update task completes (via `completed-by`).

- Initial indexing (always ingests the full corpus):
  - `initial_ingest_clients` (default: 4)
  - `initial_ingest_bulk_size` (default: 100)
- Update operation (X% of the corpus at Y docs/s):
  - `update_percentage` (default: 10): Percentage of the corpus to update.
  - `update_clients` (default: 1)
  - `update_bulk_size` (default: 100)
  - `update_target_throughput_docs_per_sec` (default: 1000): Update throughput in documents per second. The schedule converts this to the bulks/s value Rally expects via `update_target_throughput_docs_per_sec / update_bulk_size`, so the effective docs/s rate is the value you set, spread across `update_clients`.
- Search operation:
  - `search_clients` (default: 4)
  - `search_size` (default: 10)
  - `search_target_throughput` (default: -1): Target throughput for the search task in operations per second (one operation = one query). If negative, search runs unthrottled.
  - `search_warmup_time_period` (default: 60)

### Parameters for esql-full-text-functions challenge

- Initial indexing:
  - `initial_indexing_bulk_clients` (default: `5`)
  - `initial_indexing_bulk_size` (default: `500`)
  - `initial_indexing_ingest_percentage` (default: `100`)
  - `initial_indexing_bulk_warmup_time_period` (default: `40` )

- Search Operations:
  - `standalone_search_clients` (default: `20`)
  - `warmup_iterations` (default: 100) - Number of iterations that each client should execute to warmup the benchmark candidate.
  - `iterations` (default: 100) - Number of measurement iterations that each client executes.
  - `esql_profiling_enabled` (default: true) : True to add separate profiling runs for ESQL operations.
  - `profile_iterations` (default: 100) - Number of profiling iterations that each client executes.

### Challenges esql-semantic-chunks-snapshot and esql-semantic-chunks

These challenges compare the chunk mode of the ES|QL function `TOP_SNIPPETS` (`"type": "semantic"`) and its lexical mode with the `semantic` highlighter of the Query DSL. They need:

- A snapshot build of Elasticsearch with the `TOP_SNIPPETS` chunk mode, which is snapshot-only. The `fetch_phase` pragma is also snapshot-only; set `semantic_chunks_fetch_phase: false` to leave out the fetch phase operations.
- 3 data nodes and 1 ML node, with `.elser-2-elasticsearch` and `.multilingual-e5-small-elasticsearch` allocated on the ML node.
- A snapshot repository that all data nodes can reach. The default `fs` repository needs `path.repo` to contain `wiki_semantic_snapshots`; for `gcs` or `s3` set `snapshot_repo_type` and `snapshot_repo_settings`.

Run `esql-semantic-chunks-snapshot` once per repository, then `esql-semantic-chunks`. Both run against an existing cluster:

```bash
esrally race --pipeline=benchmark-only --target-hosts=<host:port> --track-path=<path to rally-tracks>/wikipedia --challenge=esql-semantic-chunks-snapshot
esrally race --pipeline=benchmark-only --target-hosts=<host:port> --track-path=<path to rally-tracks>/wikipedia --challenge=esql-semantic-chunks
```

Add `--client-options` if the cluster needs credentials, and `--track-params` for the parameters below.

#### The indexed sample

The snapshot holds the first 100,000 documents of `pages.json.bz2`, in file order, in `wiki-semantic-sparse` (ELSER) and `wiki-semantic-dense` (E5). `content` is `semantic_text` and each index has 6 primary shards. `esql-semantic-chunks` restores the snapshot, so every run uses the same indices. The snapshot is named `wiki-semantic-first-100000`, or `wiki-semantic-first-<semantic_chunks_doc_count>` for another count.

Rally splits a corpus between the clients of a task before it applies `ingest-doc-count`. With several indexing clients, each one would read its own slice of the file and the sample would depend on the client count. The indexing tasks therefore use one client, which reads from the start of the file whatever the number of workers or load driver hosts. The `assert-document-count` task then fails the race unless both indices hold exactly `semantic_chunks_doc_count` documents, so an indexing failure can't end up in a snapshot. One client indexes more slowly than several, and it has not been timed.

#### Operations

Each query runs on both indices with k chunks in {1, 5}, with 1 and 8 clients, using the texts of `queries.csv`. N is the number of hits: {10, 100} on the sparse index and 10 on the dense index (see the next section).

| Operation | Query |
| :--- | :--- |
| `semantic-dsl-highlight-*` | `semantic` query, `size: N`, `_source: false`, `track_total_hits: false`, `semantic` highlighter with `order: score` and `number_of_fragments: k` |
| `semantic-dsl-plain-*` | the same without `highlight` |
| `semantic-esql-chunks-*` | `FROM idx METADATA _id, _score \| WHERE MATCH(content, q) \| SORT _score DESC \| LIMIT N \| EVAL chunks = TOP_SNIPPETS(content, q, {"type": "semantic", "num_snippets": k, "order": "score"}) \| KEEP _id, chunks` |
| `semantic-esql-lexical-*` | the same with `"type": "lexical"`, the baseline that users have today. Only in the grid of N and k, with no `implicit`, `fetch` or `profile` variants |
| `semantic-esql-plain-*` | the same without the `EVAL`, ending in `KEEP _id` |
| `semantic-esql-implicit-*` | the same two ES\|QL queries without `LIMIT`, so the implicit `LIMIT 1000` applies |
| `semantic-esql-fetch-*` | the two ES\|QL queries with the `fetch_phase` pragma, which plans the fetch phase for every query that can use it |
| `semantic-esql-profile-*` | one `esql-profile` operation per ES\|QL shape, with k = 5 and N = 100 on the sparse index and N = 10 on the dense index, on one client |

Neither path returns the full `_source`: the DSL queries set `_source: false` and the ES|QL queries keep `_id`. The payloads still differ. The DSL returns hits with fragments under `highlight`, and ES|QL returns a column of `_id` and a column of chunks, so don't read the two as byte-for-byte equal responses.

#### Hits per query on the dense index

The DSL `semantic` query passes the request `size` to the vector search as k, so `size: 100` makes each shard collect 100 nearest neighbors. ES|QL `MATCH` on a `semantic_text` field has no request size, so each shard keeps the default of 10 nearest neighbors, and `MATCH` has no option that raises it. `KNN` does have a `k` option, but it takes a query vector, so using it would mean embedding the query with `TEXT_EMBEDDING` and benchmarking a different retrieval path. With 6 shards, an ES|QL dense query returns at most 60 rows whatever its `LIMIT`, while the DSL can return 100.

The dense index therefore runs N = 10 only, where both sides ask each shard for 10 hits. The sparse index has no such limit and runs N = 10 and 100. The dense `implicit` operations are ES|QL only and also keep at most 10 hits per shard, so compare them only with the matching `plain` operation.

The unit tests check that every DSL operation and its ES|QL twin request the same number of hits, and that no dense operation asks for more than 10. Rally reports don't include row counts, so confirm the counts once on the restored indices before a race. Both of these should return 10 hits, and the same pair on `wiki-semantic-sparse` with `100` in place of `10` should return 100:

```
GET wiki-semantic-dense/_search?filter_path=hits.hits._id
{ "size": 10, "_source": false, "track_total_hits": false, "query": { "semantic": { "field": "content", "query": "anarchism" } } }

POST _query
{ "query": "FROM wiki-semantic-dense METADATA _id, _score | WHERE MATCH(content, \"anarchism\") | SORT _score DESC | LIMIT 10 | KEEP _id" }
```

Count the entries of `hits.hits` and of `values`.

#### Reading the results

Report the p50 and p99 service time of every operation. The **added cost** of each side is its latency with highlighting or the function minus its latency without, for the same index, N, k and client count, at both percentiles:

- DSL: `semantic-dsl-highlight-*` minus `semantic-dsl-plain-*`.
- ES|QL: `semantic-esql-chunks-*` and `semantic-esql-lexical-*` minus `semantic-esql-plain-*`. The same holds for the `implicit` and `fetch` variants.

Compare the added costs, not the absolute latencies: ES|QL can be slower than the DSL without this function. Every operation includes the inference call for the query text.

The lexical operations leave `num_words` unset, so they use the default snippet size of 300 words, while the semantic mode returns whole chunks. The lexical added cost is what users pay today, and the semantic added cost is what the new mode costs. They don't return the same amount of text.

`esql-profile` reports totals per operator. It can't separate scoring the chunks from loading the text, so the later decision on reusing the scorer needs a separate CPU profile of a data node while the `semantic-esql-chunks-*` operations run.

Chunks per document are not an operation. Measure them once with this query (100 is the maximum of `num_snippets`):

```esql
FROM wiki-semantic-dense
| LIMIT 1000
| EVAL chunks = TOP_SNIPPETS(content, "a", {"type": "semantic", "num_snippets": 100, "order": "none"})
| STATS avg_chunks = AVG(MV_COUNT(chunks)), max_chunks = MAX(MV_COUNT(chunks))
```

For circuit breaker trips, compare `tripped` in `GET _nodes/stats/breaker` before and after the run.

#### Parameters

- `semantic_chunks_doc_count` (default: `100000`): documents to index, taken from the start of the corpus. Must be a multiple of `semantic_chunks_bulk_size`.
- `semantic_chunks_bulk_size` (default: `100`) and `semantic_chunks_bulk_request_timeout` (default: `600` seconds): indexing, which is limited by the ML node. Indexing always uses one client.
- `semantic_chunks_number_of_shards` (default: `6`) and `number_of_replicas` (default: `0`).
- `semantic_chunks_query_seed` (default: `0`): seed for sampling queries, shared by every operation so paired operations run the same query sequence.
- `semantic_chunks_clients` (default: `[1, 8]`) and `semantic_chunks_fetch_phase` (default: true unless serverless).
- `snapshot_repo_name` (default: `wiki-semantic`), `snapshot_repo_type` (default: `fs`), `snapshot_repo_settings` (default: `{"location": "wiki_semantic_snapshots"}`) and `snapshot_name` (default: `wiki-semantic-first-<semantic_chunks_doc_count>`).
- `warmup_iterations` (default: `100`), `iterations` (default: `500`) and `profile_iterations` (default: `100`): per client and operation, as in `esql-full-text-functions`.

### License

We use the same license for the data as the original data: [CC-SA-3.0](http://creativecommons.org/licenses/by-sa/3.0/).
More details can be found on [this page](https://en.wikipedia.org/wiki/Wikipedia:Copyrights).
