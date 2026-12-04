## generic_dense_vector track

This track benchmarks dense vector indexing, kNN search and recall for any dataset of embeddings. You choose the vector
index type, the search parameters and how much of the corpus to ingest.

The default dataset is `arxiv_for_fanns`: over 2.7M ArXiv paper embeddings of 4096 dimensions, with data fields to
filter on. For more information on it see [the associated ArXiv paper][dataset_paper]. Its `queries_emis` file holds
10 000 queries for the exact match in set filter, alongside the precomputed expected results.

### Dataset formats

**Corpus** documents are NDJSON (zstd compressed). They need a `docid` field (keyword) and an `emb` field (the vector).
Any other fields you want to filter on must be declared with `mapping_properties`, because the mapping is not dynamic.

```json
{"docid": 500000, "emb": [ 4096 floats ], "main_categories": ["math"], "update_date": 16842}
```

**Queries** are NDJSON (zstd compressed), one query per line. Only `emb` is required. They are optional, see
[Queries](#queries).

```json
{"emb": [ 4096 floats ], "filter": {"term": {"main_categories": "gr-qc"}}, "ids": [ 100 docids ]}
```

- `filter` (optional): a query clause applied to kNN search and to exact ground truth.
- `ids` (optional): precomputed ground truth, nearest first. Used by the recall operations when the whole corpus is
  ingested and a queries file was provided.

### Queries

The default dataset ships with a queries file. For any other dataset you can set `queries_file`, and the file is
downloaded from `base_url` at prepare time unless it already exists in the track directory.

If no queries file is provided, the track samples `query_count` (default 1000) documents from the index after ingest
and uses their vectors as unfiltered queries. This happens in a `sample-queries` step before the first search, and it
writes `generated_queries_<dataset_name>.json.zst` to the track directory on the machine running the load driver. The
sampled vectors are indexed documents, so each query finds itself, and the sample is seeded so it repeats for the same
index. The maximum is the index's `max_result_window` (10000 by default).

### Recall ground truth

The recall operations use the `ids` of each query when the whole corpus is ingested (`ingest_percentage` is 100).
They compute ground truth with an exact search over the indexed documents instead when:

- `ingest_percentage` is below 100, or
- no queries file was provided, so the queries were sampled from the index and have no `ids`.

The exact search scores documents with the similarity set by `vector_similarity` (`cosine`, `dot_product`, `l2_norm` or
`max_inner_product`). Results are cached per query for the whole race, so it runs once per query and not once per recall
operation.

### Using another dataset

Set `dataset_name` and supply what the dataset needs. This example uses a params file:

```json
{
  "dataset_name": "my_dataset",
  "vector_dims": 768,
  "corpus_files": [
    {"source-file": "my_dataset_001.zst", "document-count": 1000000, "compressed-bytes": 1, "uncompressed-bytes": 1}
  ],
  "queries_file": "my_queries.json.zst",
  "mapping_properties": {"category": {"type": "keyword"}}
}
```

```bash
esrally race --track-path=generic_dense_vector --track-params=params.json ...
```

`corpus_files` and `vector_dims` are required for any dataset other than the default. `queries_file` is optional, see
[Queries](#queries). Corpus files and the queries file
are downloaded from `base_url` (default `https://rally-tracks.elastic.co/<dataset_name>`). Test mode needs a `-1k`
variant of every corpus file (for example `my_dataset_001-1k.zst`) at the same URL.

### Index types

`vector_index_type` selects the dense vector index type (default `bbq_disk`), for example `hnsw`, `int8_hnsw`,
`int4_hnsw`, `bbq_hnsw`, `flat`, `int8_flat`, `int4_flat`, `bbq_flat` or `bbq_disk`. Elasticsearch validates which
options each type accepts. Use `hnsw_m`, `hnsw_ef_construction`, `bits` and `vector_index_on_disk_rescore` for the common
options, or `vector_index_options` for anything else. It is merged into `index_options`:

```json
{"vector_index_type": "bbq_disk", "vector_index_options": {"cluster_size": 512}}
```

### Search parameters

`search_ops` is a list of search configurations. Each one becomes a named search operation and a named recall operation.
A configuration has `k`, optionally `num_candidates` and `oversample` (overrides the global `oversample`), and any other
key is added as-is to the kNN clause, for example `visit_percentage`.

```json
{"search_ops": [{"k": 100, "num_candidates": 256}, {"k": 10, "num_candidates": 64, "oversample": 3.0}]}
```

To use different configurations per index type, give a mapping keyed by index type. The `default` key applies to index
types without an entry. Types missing from the mapping, with no `default`, use the built-in configurations.

```json
{
  "vector_index_type": "bbq_disk",
  "search_ops": {
    "bbq_disk": [{"k": 10, "num_candidates": 100, "visit_percentage": 1.5}],
    "default": [{"k": 10, "num_candidates": 100}]
  }
}
```

Built-in configurations, used when `search_ops` is not set:

- Types ending in `flat` (and `flat`): `k` of 100 and 10, with no `num_candidates`, as flat indices score every vector.
- All other types: `k`/`num_candidates` pairs of 100/128, 100/256, 100/512, 10/64, 10/128, 10/256 and 10/512.

Operations are named `knn-search-<k>[-<num_candidates>]` and `knn-recall-<k>[-<num_candidates>]`. Configurations with
`oversample` or extra keys add them to the name, for example `knn-search-10-50-visit_percentage-1.5`.

### Challenge structure

The `index-and-search` challenge (default) includes these phases:

- **`setup`** - recreate the index and wait for green health
- **`index`** - bulk ingest, refresh, and wait for merges
- **`search`** - kNN search (1-client and multi-client) and recall before force-merge
- **`force-merge`** - force-merge, refresh, wait for merges; skipped with `include_force_merge=false`
- **`search-after-force-merge`** - same search operations repeated after force-merge

Example: re-run searches only against an existing index:
```bash
esrally race --track-path=. --include-filter-tags=search-after-force-merge ...
```

### Parameters

This track accepts the following parameters with `--track-params`:

**Dataset**
- `dataset_name` (default: `arxiv_for_fanns`): Dataset name. Sets the defaults below.
- `corpus_files` (default: the built-in dataset's files; required otherwise): Corpus document definitions (`source-file`, `document-count`, `compressed-bytes`, `uncompressed-bytes`).
- `corpora` (default: `arxiv-for-fanns-large` for the built-in dataset, else `dataset_name` with `-`): Corpus name.
- `vector_dims` (default: 4096 for the built-in dataset; required otherwise): Vector dimensions.
- `mapping_properties` (default: the built-in dataset's fields, else `{}`): Extra mapping properties, for filter fields.
- `index_name` (default: `dataset_name` with `-`): Index name.
- `base_url` (default: `https://rally-tracks.elastic.co/<dataset_name>`): Base URL for corpus and queries files.
- `queries_file` (default: `queries_emis.json.zst` for the built-in dataset, else not set): Queries file to download and use. When not set, queries are sampled from the index.
- `query_count` (default: 1000): Number of queries to sample when no queries file is provided.

**Indexing**
- `bulk_size` (default: 500): Documents per bulk request.
- `bulk_indexing_clients` (default: 1): Number of bulk indexing clients.
- `bulk_warmup` (default: 40): Warmup time in seconds for the initial bulk phase.
- `index_settings` (default: `{}`): Extra index settings.
- `index_mode`: If set, passed as `index.mode`.
- `ingest_percentage` (default: 100): Percentage of the corpus to ingest. See [Recall ground truth](#recall-ground-truth).
- `number_of_replicas` (default: 0)
- `number_of_shards` (default: 1)
- `post_ingest_sleep` (default: false): Whether to pause after each ingest phase.
- `post_ingest_sleep_duration` (default: 30): Sleep duration in seconds.

**Index mapping**
- `vector_index_type` (default: `bbq_disk`): Index type for the dense vector field.
- `vector_index_options` (default: `{}`): Extra `index_options` for the chosen type.
- `vector_index_element_type` (default: not set): Element type for the dense vector field.
- `vector_index_on_disk_rescore` (default: not set): Whether to rescore on disk.
- `vector_similarity` (default: `cosine`): Similarity metric. Also used for exact ground truth.
- `enable_experimental_features` (default: true): Enables `index.dense_vector.experimental_features`.
- `hnsw_m` (default: not set): HNSW `m` parameter.
- `hnsw_ef_construction` (default: not set): HNSW `ef_construction` parameter.
- `bits` (default: not set): Quantization bits.

**Force-merge**
- `include_force_merge` (default: true, false on serverless): Whether to run the force-merge phase.
- `force_merge_timeout` (default: 7200): Maximum seconds for force-merge.
- `max_num_segments` (default: 1): Target segment count for force-merge.

**Search**
- `search_ops` (default: built-in per index type): Search configurations. See [Search parameters](#search-parameters).
- `oversample` (default: not set): Oversampling factor for `rescore_vector`, for configurations that do not set their own.
- `search_request_timeout` (default: 600): Request timeout in seconds for kNN search.
- `recall_request_timeout` (default: 600): Request timeout in seconds for the recall operation.
- `warmup_iterations` (default: 1000): Warmup iterations per search client.
- `iterations` (default: 10000): Measurement iterations per search client.
- `search_clients` (default: 8): Number of clients for the multi-client search steps.

[dataset_paper]: https://arxiv.org/html/2507.21989v1
