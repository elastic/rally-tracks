## LAION 1B vector track

This track benchmarks approximate kNN search on up to 1 billion 768-dimensional vectors.

### Dataset

The vectors are 768-dimensional CLIP embeddings from the [LAION](https://laion.ai/) dataset. They come from the
`laion-img-emb-768d-1Billion-cosine` dataset that Redis published with
[redis/vector-db-benchmark](https://github.com/redis/vector-db-benchmark) (files in the `benchmarks.redislabs` S3
bucket under `vecsim/laion-1b/`). They were
**L2-normalized** before upload, so every vector has unit length. That is why the track can use `dot_product`
similarity, which requires unit-length vectors. Distances in the ground truth are `1 - dot_product`.

Documents are stored as NDJSON (one document per line, no bulk action lines) in 100 zstd-compressed files of
10,000,000 documents each. Each file is about 30 GB compressed and 41 GB uncompressed. File `NNN` contains vids
`[NNN * 10M, (NNN + 1) * 10M)`.

```json
{"vid":123,"emb":"<base64 of 768 big-endian float32 values>"}
```

* `vid`: the row index of the vector in the original dataset. It is mapped as `integer` (max vid 999,999,999 fits) with `index: false` and
  `doc_values: true`. It is never searched; the recall operations only read it to compare hits with the ground truth.
* `emb`: the vector, base64-encoded.

Four dataset sizes are available through the `dataset` parameter:

| `dataset` | corpus       | documents     | files downloaded                         |
|-----------|--------------|---------------|------------------------------------------|
| `1b`      | `laion-1b`   | 1,000,000,000 | `000`–`099` (~3 TB compressed)           |
| `100m`    | `laion-100m` | 100,000,000   | `000`–`009` (~300 GB compressed)         |
| `10m`     | `laion-10m`  | 10,000,000    | `000` (~30 GB compressed)                |
| `1m`      | `laion-1m`   | 1,000,000     | `1m` (~3 GB compressed)                  |

`1m` has its own file, `laion-1b-documents_base64-1m.json.zst`, with the first 1,000,000 documents (vids
0–999,999, the same lines as the start of file `000`), so quick smoke tests only download ~3 GB.

### Queries and ground truth

The queries and the `1b` ground truth come with the source dataset (file
`laion-img-emb-768d-1Billion-cosine-queries.hdf5`, see above). The queries are not part of the indexed corpus:
only 1,251 of them have an exact duplicate among the 1B documents. Like the documents, they were L2-normalized
before upload.

* `queries.json.bz2`: 10,000 query vectors, one JSON array per line. The search operations use them.
* Ground truth: the same 10,000 queries with their exact top-100 neighbors,
  `{"query_id": 0, "emb": [...], "ids": [[vid, distance], ...]}`, sorted by ascending distance. Each dataset has
  its own file, because the nearest neighbors within a subset are not the same as within the full set:

  | `dataset` | ground truth file             | computed over       |
  |-----------|-------------------------------|---------------------|
  | `1b`      | `queries-recall.json.bz2`     | all 1B vectors (from the source dataset) |
  | `100m`    | `queries-recall-100m.json.bz2` | vids 0–99,999,999   |
  | `10m`     | `queries-recall-10m.json.bz2` | vids 0–9,999,999    |
  | `1m`      | `queries-recall-1m.json.bz2`  | vids 0–999,999      |

  The `100m`, `10m` and `1m` ground truth was computed by exact brute force over the normalized vectors exactly as
  indexed (float32 candidate selection, float64 rescoring of the candidates). Ties are ordered by vid. The `1b` file
  keeps the order of the source ground truth, so its ties are not necessarily ordered by vid.

Recall tasks are included by default for every dataset (`1b`, `100m`, `10m` and `1m`). The ground truth follows
the indexed corpus, so `corpora: ["laion-1m"]` uses the `1m` file. If the indexed documents do not match a ground
truth file (several corpora, an unknown corpus, or `ingest_percentage` below 100), recall is skipped unless
`recall_ground_truth_file` is set.

#### Duplicates and tie-aware recall

LAION contains many exact and near-exact duplicate images, so many query neighbor lists contain ties:

* 1,251 of the 10,000 queries (~12.5%) have at least one neighbor at distance 0 (an exact duplicate of the query).
  101 queries have **all 100** neighbors at distance 0.
* 1,711 queries have a tie across the k=10 boundary (10th distance == 11th distance).
* 1,613 queries have a tie across the k=100 boundary (99th distance == 100th distance).

These numbers are for the 1B ground truth. The subsets have fewer duplicates:

| ground truth | queries with a neighbor at distance < 1e-6 | tie at k=10 | tie at k=100 | truncated at k=10 |
|--------------|---------------------------------------------|-------------|--------------|-------------------|
| `1b`         | 1,251                                       | 1,711       | 1,613        | 187               |
| `100m`       | 697                                         | 519         | 552          | 91                |
| `10m`        | 253                                         | 255         | 233          | 38                |
| `1m`         | 114                                         | 104         | 116          | 25                |

In the `100m`, `10m` and `1m` files the distance of an exact duplicate is ~1e-8 rather than 0, because distances were
computed from the normalized float32 vectors (whose squared norms differ from 1 by up to ~1e-7). This is well
within the default `tie-epsilon`.

When several vectors are tied at the k-th distance, any of them is an equally correct answer. Plain recall still
penalizes a search that returns a different member of the tie than the one the ground-truth tool happened to list.
That understates recall and makes it noisy from run to run.

For this reason, recall in this track is **tie-aware**:

* `avg_recall` / `min_recall`: the best overlap of the returned hits with any valid top k, as a fraction of k
  (`avg_recall` over all queries, `min_recall` for the worst query). Ground-truth
  neighbors tied with the k-th one (within `tie-epsilon`, default `1e-6`) are interchangeable, so a query scores
  the returned neighbors that are closer than the tie plus the returned tied neighbors, at most as many as the
  slots left after the closer neighbors. Returning an extra tied neighbor therefore does not make up for a missed
  closer one. For a query without ties at rank k, this is exactly plain recall. Other vector tracks in this
  repository report strict recall.
* `queries_with_truncated_ties`: queries whose tie at rank k may run past the end of the ground-truth list (see below).
* `queries_with_unresolved_truncated_ties`: truncated queries that could not be resolved with scores. Their recall
  is a lower bound. The ids of these queries are written to the Rally log.
* `scores_reliable`: whether truncated ties were resolved with scores (see below).

##### Truncated ties

The ground truth lists only the 100 nearest neighbors of each query. If the vectors tied with the k-th
neighbor run all the way to the end of that list, the tie may continue past position 100, and some correctly
tied vectors are simply not listed.

Example: a query has 250 exact duplicates in the dataset. The ground truth lists 100 of them, picked
arbitrarily. For k=10, Elasticsearch returns 10 duplicates, all perfect answers, but 4 of them are among the 150
duplicates that are not listed. Judged by the list alone, the query scores 0.6 instead of 1.0.

A query is truncated when the ground-truth entries tied with the k-th distance reach the last ground-truth entry.
In the `1b` ground truth that is 187 of 10,000 queries (1.9%) at k=10. At k=100 every query is truncated: the
100th neighbor is the last listed one, and the 101st, which may be tied with it, is unknown.

Truncated queries are resolved with Elasticsearch's scores:

1. Anchors are the returned hits that are listed in the ground truth and tied with the k-th neighbor.
2. Each anchor's score is shifted by its ground-truth offset from the k-th distance. This gives the score of
   the k-th distance (a `dot_product` score is `(1 + dot) / 2 = 1 - distance / 2`).
3. A returned hit that is not listed counts as correct if its score is within `tie-epsilon / 2` of that score.

This is safe because every vector closer than the k-th neighbor is listed, so an unlisted hit is either tied
or worse. Hits that are only duplicates of each other, without an anchor, are not credited: if none of the
returned hits is listed, the query scores 0. For a query that is not truncated that is correct, because every
vector tied with the k-th neighbor is listed, so the unlisted hits are farther away. For a truncated query the
unlisted hits may be tied, so the query is counted in `queries_with_unresolved_truncated_ties` and its 0 is a
lower bound.

It only works if the final scores are computed from float32 stored vectors rather than from quantized ones, so
that identical vectors get identical scores and distinct vectors keep the distance differences of the ground truth.
Quantization can differ per segment, and `bfloat16` (the default in `vectordb_document` mode) can round distinct
vectors to the same stored vector. The recall runner reads the index mapping once and uses scores if
`element_type` is `float` and:

* the vector index type is not quantized (`hnsw`, `flat`), or
* rescoring is on: `oversample_rescore` > 0, or `oversample_rescore` not set and the mapping has a
  `rescore_vector` (`bbq_hnsw` gets `oversample: 3.0` by default).

Otherwise truncated queries stay lower bounds; this includes the default `vectordb_document` mapping, because of
`bfloat16`. `recall_scores_reliable` overrides this decision.
A truncated query is also unresolved if Elasticsearch returned none of its listed tied neighbors.

Regenerating the ground truth with more neighbors (for example 1,000, or all neighbors tied with the 100th)
would make the score check unnecessary for most queries.

### Schedule

1. Delete and create the index.
2. Bulk-index the selected corpus.
3. Refresh, then wait until `merges.current` is 0. There is no force-merge.
4. For each `(k, num_candidates)` in `search_ops`: single-client search, multi-client search, and recall
   (for every dataset).

`bbq_hnsw` (the default) automatically gets `rescore_vector.oversample: 3.0` in the mapping. The track does not
send `rescore_vector` unless `oversample_rescore` is set. Set it to `0` to disable rescoring.

### Parameters

This track accepts the following parameters with `--track-params`:

* `dataset` (default: `1b`): one of `1b`, `100m`, `10m`, `1m`.
* `corpora` (default: `["laion-<dataset>"]`): overrides the corpus chosen by `dataset`. Only these corpora are
  declared in the rendered track, so offline download tools fetch only their files.
* `index_mode` (default: `vectordb_document`): the index mode. Use `standard` for a regular index.
* `number_of_shards` (default: 20 for `1b`, 2 for `100m`, 1 for `10m` and `1m`, roughly one shard per 50M vectors).
* `number_of_replicas` (default: 0).
* `vector_index_type` (default: `bbq_hnsw`): e.g. `hnsw`, `int8_hnsw`, `int4_hnsw`, `bbq_disk`.
* `vector_index_element_type` (default: not set, so the ES default applies, which is `bfloat16` for vectordb index modes).
* `vector_index_on_disk_rescore` (default: not set).
* `hnsw_m`, `hnsw_ef_construction` (default: not set, so the ES defaults apply).
* `enable_experimental_features` (default: false): sets `index.dense_vector.experimental_features`.
* `index_refresh_interval` (default: not set).
* `include_non_serverless_index_settings` (default: true for non-serverless clusters, false for serverless clusters):
  whether to set `number_of_shards` and `number_of_replicas`.
* `bulk_size` (default: 500), `bulk_indexing_clients` (default: 16), `bulk_warmup` (default: 40),
  `ingest_percentage` (default: 100).
* `refresh_timeout` (default: 3600): request timeout in seconds for the refresh after indexing.
* `wait_for_merges_retries` (default: 5760): number of 30s polls while waiting for merges (48h).
* `search_ops` (default: `[(10, 30), (10, 50), (10, 100), (10, 200), (10, 500), (100, 300), (100, 1000)]`): list
  of `(k, num_candidates)`. Recall tasks are only scheduled for k <= 100, because the ground truth lists 100
  neighbors per query. `num_candidates` applies per shard.
* `oversample_rescore` (default: not set): query-time `rescore_vector.oversample`.
* `warmup_iterations` (default: 100), `iterations` (default: 1000): per client, for each search task. The 10,000
  queries are shuffled, so 1,000 iterations use a random 1,000 of them.
* `search_clients` (default: 8).
* `include_recall` (default: true): adds recall tasks for every `(k, num_candidates)` with k <= 100, if a
  ground truth file matches the indexed documents (see above).
* `recall_ground_truth_file` (default: the file for the indexed corpus, see above): the ground truth file in the
  track directory that the recall operations read. Setting it also enables recall when no default file matches.
  A custom file is not downloaded: put it in the track directory.
* `recall_num_queries` (default: all 10,000): limits the number of recall queries.
* `recall_scores_reliable` (default: decided from the mapping and `oversample_rescore`): whether truncated ties
  are resolved with scores.
* `post_ingest_sleep` (default: false), `post_ingest_sleep_duration` (default: 30).

### Regenerating `track.json`

The corpora in `track.json` are generated by `_tools/generate_track_json.py`. It computes exact document counts and
uncompressed sizes from the vid layout and reads compressed sizes from the bucket with HEAD requests. Re-run it
when files are added to the bucket:

```bash
python laion-1b-vector/_tools/generate_track_json.py
```

### License

The vectors come from LAION, which is released under [CC-BY 4.0](https://creativecommons.org/licenses/by/4.0/).
