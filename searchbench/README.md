## SearchBench ES|QL track

Rally port of the ES|QL workload of [serenedb/searchbench](https://github.com/serenedb/searchbench) (`elastic-columnar` adapter, Apache-2.0), which derives from [TextBench](https://github.com/ClickHouse/TextBench). It runs 92 queries (Q01–Q92) on an OpenTelemetry logs corpus, by default with the index in `logsdb_columnar` mode (Elasticsearch 9.5+). Only the ES|QL queries are included, no query DSL.

The documents are the same as in the `textbench` track of `rally-internal-tracks` (1B documents, `https://rally-tracks.elastic.co/textbench/otel-logs.json.zst`). That corpus uses `@timestamp` where searchbench uses `Timestamp`, so the queries here use `@timestamp`.

### Differences from the original searchbench

The query text is the same, except for `Timestamp` becoming `@timestamp`. The setup differs in these ways:

* Rally bulk-indexes the `textbench` ndjson corpus. Searchbench loads parquet files with its own `ingest.py`.
* `otel_logs` is a data stream, created from an index template (`index_template.json`). Searchbench creates a plain index from a mapping file.
* The default index mode is `logsdb_columnar`. Searchbench uses `columnar`, because its corpus has no `@timestamp` field, which `logsdb_columnar` requires. This track maps `@timestamp`. Use `--track-params="index_mode:columnar"` for the same mode as searchbench.
* The `otel_logs` mapping relies on the defaults of the index mode. It has no `index: false` or `norms` settings, and no `codec`, `refresh_interval` or cache overrides. The index sort is `ServiceName` asc, `@timestamp` desc, where searchbench sorts `Timestamp` asc. The mapping is also `dynamic: strict`.
* The `trace_lookup` index is built from the Rally corpus, not from parquet, and its documents have no custom `_id`. It is a regular index in `lookup` mode, created from its own index template. It is force-merged to one segment before the queries run.
* Each query runs `warmup_iterations` warmup and `iterations` measured iterations. Searchbench runs three tries per query (one cold, two hot) and restarts the engine and drops the OS page cache between queries. This track does not.
* The track runs against any cluster you give Rally. Searchbench starts its own Docker container with a fixed image and a 30 GB heap.

#### Searchbench's body field's text analyzer

The searchbench track uses a custom analyzer for the body field that is different from the default in Elasticsearch.
Both analyzers lowercase tokens. The difference is in how the tokenizer finds token boundaries.  

| | `body_analyzer` | `standard` |                                                                                                                                                                                               
  |---|---|---|                                                                                                                                                                                                                    
  | Tokenizer | `char_group` | `standard` (Unicode UAX#29 word-break rules) |                                                                                                                                                      
  | Boundary rule | Context-free: a character in the delimiter set always ends a token | Context-sensitive: the neighbors of a character decide if it ends a token |                                                               
  | Delimiters | Whitespace, punctuation, and symbol characters, in any position | Whitespace and most punctuation, except the cases below |                                                                                       
  | Filters | `lowercase` | `lowercase`, plus a stop filter set to `_none_` (no stop words) |                                                                                                                                      
  | Max token length | 255 | 255 |   


What the `standard` rules keep inside one token:
- `_` between letters or digits: `foo_bar`
- `.`, `'`, or `:` between two letters: `example.com`, `don't`
- `.` or `,` between two digits: `3.14`, `1,000`
- `char_group` splits at all of these. `standard` still splits at `-`, `/`, `=`, and `@`, as `char_group` does.    

Non-Latin text and emoji:
- **CJK:** `char_group` keeps a run of ideographs as one token. `standard` emits one token per ideograph.
- **Emoji:** `char_group` treats emoji as symbols and drops them. `standard` keeps them as tokens.

What this means in practice:
- `char_group` gives more and shorter tokens for code, paths, URLs, and identifiers. It is better when you must search inside identifiers.
- `standard` gives fewer and longer tokens for those strings. It is better for natural-language prose, where it does not split `don't` into `don` and `t`.
- For plain words, both analyzers give the same tokens.  

Can standard analyzer be used? Yes, for this workload, with small changes in results. `char_group` splits on every whitespace, 
punctuation, and symbol character. `standard` follows Unicode UAX#29 and keeps `_`, and `.` between letters inside one token     
(`send_email`, `resource.service.name`). Both lowercase.  

The impact is small:
- All query strings in `queries/queries.esql` are plain lowercase words or digits, so query analysis is the same under both analyzers.
- Most `Body` values are plain prose (`Failed to place order`, `Visa cache full`). Both analyzers give the same tokens for it.
- `standard` only merges tokens. A term that stands alone is still found, so no query dropped to zero matches.  

### Parameters

This track allows to overwrite the following parameters using `--track-params`:

* `index_mode` (default: `logsdb_columnar`): Value of `index.mode` of `otel_logs` data stream. Use `standard` to run the same workload against the stock index mode. Or `columnar` which is used in the original searchbench benchmark.
* `body_index_options` (default: `positions`): Value of `index_options` of the `Body` field, one of `docs`, `freqs`, `positions` or `offsets`. The default is `positions` because the columnar index modes otherwise default text fields to `docs`, and phrase queries then have to re-analyze the field values for every candidate document (`ReanalyzingTextQuery`), which dominates the CPU profile of the ES|QL queries.
* `number_of_shards` (default: 1): Shards of `otel_logs`.
* `number_of_replicas` (default: 0): Replicas of `otel_logs`.
* `bulk_size` (default: 10000)
* `bulk_indexing_clients` (default: 8)
* `ingest_percentage` (default: 100): How much of the `otel_logs` corpus to ingest. The `trace_lookup` index is always built from the full corpus, so join results differ when this is below 100.
* `search_clients` (default: 1)
* `warmup_iterations` (default: 2): Warmup iterations per query.
* `iterations` (default: 10): Measured iterations per query.
* `base_url` (default: `https://rally-tracks.elastic.co/textbench`): Location of the `otel_logs` corpus.
* `lookup_base_url` (default: `https://rally-tracks.elastic.co/searchbench`): Location of the `trace_lookup` corpus.

### Queries

Tasks are named `qNN_<task>_<filter>` after the searchbench tags, and tagged with their task type, for example `include.tasks: ["tag:setup", "tag:join"]`.

The queries are defined in `operations/default.json` and also kept side-by-side in `queries/queries.esql`, one per line. Line N is query QN. The track does not read that file.

| Task type | Queries | Description |
|---|---|---|
| `count` | Q01–Q32 | `STATS count()` over `MATCH`, `MATCH_PHRASE` and `QSTR` (regexp, prefix, fuzzy, wildcard) predicates, optionally with negation and a 6h window |
| `top_k` | Q33–Q53 | BM25 top 100 (`SORT _score DESC`) |
| `group_by` | Q54–Q67 | `STATS ... BY` on `SeverityText`, `ScopeName` and a one minute `BUCKET` |
| `recent` | Q68–Q83 | Newest 100 matches in a 30 minute or 6h window, with and without `SORT @timestamp DESC` |
| `join` | Q84–Q92 | `LOOKUP JOIN` against `trace_lookup`, counting distinct traces that also involve another service |

### Indices

* `otel_logs`: A data stream, created from the index template in `index_template.json`. Sorted on `ServiceName` (asc) and `@timestamp` (desc). `Body` is a `text` field with a custom analyzer, all other fields rely on the defaults of the index mode.
* `trace_lookup`: A `lookup` mode index, created from the index template in `trace_lookup_template.json` on the first bulk request, with one document per `TraceId` that contains the service `payment`, `frontend` or `cart`, and boolean flags `has_<service>`. It is force-merged to one segment before the queries run. Rally accepts either indices or data streams in a track, so `track.json` lists `trace_lookup` under `data-streams` only to give its corpus a bulk target. In Elasticsearch it is a regular index.

### Generating the `trace_lookup` corpus

`trace_lookup.json.bz2` is derived from the `otel_logs` corpus. Generate it, then upload it to `lookup_base_url` and update the counts in `track.json`:

```
python3 _tools/generate_trace_lookup.py --output-dir <dir>
```

By default the script streams the published `textbench` corpus over HTTP, so it does not download the file to disk. It needs `curl` and `zstd`. To read a local file or another URL, pass it as the first argument. `pip install orjson` makes the parsing faster.

The script also writes `trace_lookup-1k.json.bz2`, the corpus for Rally's test mode (the first 1000 documents of the full one), and prints the `document-count`, `compressed-bytes` and `uncompressed-bytes` values for both files. Building the full lookup needs tens of GB of memory.

### Offset files

Each bulk indexing client starts at its own line of the corpus. Rally finds that position with an offset file, which maps every 50,000th line to a byte offset. If `<corpus file>.offset` exists next to the published corpus, for example `https://rally-tracks.elastic.co/textbench/otel-logs.json.offset`, Rally downloads it. If not, it scans the whole decompressed corpus on every run, which takes about 18 minutes for `otel-logs`.

`_tools/build_offset_file.py` builds the offset file by streaming the corpus, so the decompressed file is not written to disk:

```
python3 _tools/build_offset_file.py https://rally-tracks.elastic.co/textbench/otel-logs.json.zst --expect-lines 1000000000 --expect-bytes 1191982068741
python3 _tools/build_offset_file.py https://rally-tracks.elastic.co/searchbench/trace_lookup.json.bz2 --expect-lines 91800359 --expect-bytes 9522275454
```

The `--expect-*` values are the `document-count` and `uncompressed-bytes` in `track.json`. The script fails if the corpus read does not match them. Upload each offset file next to its corpus. An offset file is only valid for the exact corpus it was built from, so build it again and upload it whenever a corpus is replaced.
