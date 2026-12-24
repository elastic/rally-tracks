## Slice vectors track

This track benchmarks indexing and search on a slice index. A slice index
(`index.slice.enabled: true`) divides its documents into named slices, and every
write and search names the slice it targets. The track generates random
documents with a vector field, spreads them over many slices of different sizes,
and then measures slice-scoped kNN and lexical search. Vector quality does not
matter here, only how the cluster handles slices.

Slices are a technical preview. See the Elasticsearch documentation pages
"Slice indices" for the API and "Slice index limitations and trade-offs" for the
caveats.

### Prerequisites

* Elasticsearch 9.7 or later, or Elasticsearch Serverless. Earlier versions do
  not know the `index.slice.enabled` setting. No feature flag is needed.
* The track uses the `bbq_disk` (DiskBBQ) vector index type, which is the type
  optimized for slices. It is the default on Serverless. On a self-managed
  cluster it is not the server default, so the track sets it explicitly, and it
  needs an Enterprise or trial license. For a local test, run
  `POST _license/start_trial?acknowledge=true`. To use another type, such as
  HNSW, pass `vector_index_type`, for example `vector_index_type:int8_hnsw`.
* Python `numpy` (Rally installs it for the track).

### How slices are laid out

* Slices are named `<slice_prefix><8-digit number>`, for example
  `slice-00000042`.
* The number of documents in each slice is computed from `slice_distribution`,
  `num_slices`, `total_docs` and `seed`, so every client gets the same layout.
  * `lognormal` (default): sizes follow a log-normal distribution with shape
    `slice_sigma` (default 2.0). A larger sigma gives a heavier tail.
  * `zipf`: a power law with exponent `slice_sigma`. Slice numbers are shuffled
    so that a slice's number does not tell its size.
  * `pareto`: heavy-tailed sizes drawn from a Pareto distribution with shape
    `slice_pareto_alpha` (default 1.5). A smaller alpha gives a heavier tail.
  * `uniform`: slice sizes differ by at most one document.
* Every slice gets at least `slice_min_docs` documents, and the sizes add up
  to exactly `total_docs`. For weighted distributions, the largest slice
  absorbs the rounding remainder.
* `ingest_order:sequential` (default) writes slice by slice, with one
  contiguous range per client. `interleaved` writes in a pseudo-random order so
  that all slices grow at the same time.
* Each bulk action line carries `_slice`. The document `_id` is the global
  document number, unless `auto_ids` is true.

### Documents

| field        | type         | notes                                                        |
|--------------|--------------|--------------------------------------------------------------|
| `@timestamp` | date         | random within 2025                                           |
| `category`   | keyword      | `cat-0` to `cat-<num_categories-1>`, zipf-distributed        |
| `price`      | float        | uniform in [0, 1000)                                         |
| `rating`     | integer      | 1 to 5                                                       |
| `body`       | text         | `words_per_doc` words from a `vocab_size` zipf vocabulary    |
| `emb`        | dense_vector | `dims` random normal components, cosine, `vector_index_type` |

The default two million 1,024-dimensional float vectors contain about 8.2 GB
of raw vector values. Bulk payloads and on-disk index sizes depend on the
encoding and index type.

### Operations

Every search names one slice with the `_slice` request parameter. For the
`small`, `medium` and `large` bands, slices are ranked by size.

* `slice-indexing`: bulk indexing, followed by a refresh and (not on
  Serverless) a force merge.
* `knn-slice-small`, `knn-slice-medium`, `knn-slice-large`: kNN search in a
  slice picked uniformly from the smallest 50%, the middle 40% and the largest
  10% of slices.
* `knn-slice-numeric-filter`, `knn-slice-term-filter`, `knn-slice-text-filter`:
  filtered kNN search in a slice picked in proportion to its size.
* `lexical-slice`: `match` query on `body` in a slice picked in proportion to
  its size.

No operation searches all slices at once: a search of a slice index must name
its slices, and there is no `_all` slice.

### Running the track

Local smoke test (about two minutes, 20,000 documents, 64 dimensions). The
`smoke_test` parameter switches the defaults to small values. Start the cluster
and a trial license first, as described above:

```
esrally race --track-path=slice_vectors --pipeline=benchmark-only \
  --target-hosts=localhost:9200 --kill-running-processes \
  --track-params="smoke_test:true,number_of_shards:2"
```

Stateful cluster. Choose the number of shards to suit your data, because one
slice always lives on one shard. Add `--client-options` if the cluster needs
credentials:

```
esrally race --track-path=slice_vectors --pipeline=benchmark-only \
  --target-hosts=<host>:9200 \
  --track-params="number_of_shards:6"
```

Serverless. Put the endpoint's credentials in your own client options file and
do not commit that file:

```
esrally race --track-path=slice_vectors --pipeline=benchmark-only \
  --target-hosts=<serverless-endpoint>:443 --client-options=/path/to/your-client-options.json \
  --track-params="post_ingest_sleep:true"
```

On Serverless, `number_of_shards` and `number_of_replicas` are ignored unless
`serverless_operator` is true, and the force merge is skipped.

For a larger scale run, pass `total_docs:45000000,num_slices:50000`.

### Parameters

 - smoke_test (default: false): use small defaults for `total_docs`,
   `num_slices`, `dims`, clients and iterations
 - dims (default: 1024; 64 with `smoke_test`)
 - total_docs (default: 2000000; 20000 with `smoke_test`)
 - num_slices (default: 1000; 200 with `smoke_test`; minimum: 3 for the search size bands)
 - slice_distribution (default: lognormal): `lognormal`, `zipf`, `pareto` or `uniform`
 - slice_sigma (default: 2.0): shape of `lognormal`, exponent of `zipf`
 - slice_pareto_alpha (default: 1.5): shape of `pareto`
 - slice_min_docs (default: 1)
 - slice_prefix (default: "slice-")
 - ingest_order (default: sequential): `sequential` or `interleaved`
 - auto_ids (default: false)
 - num_categories (default: 100), vocab_size (default: 5000), words_per_doc (default: 20)
 - seed (default: 42)
 - index_name (default: slice-vectors)
 - number_of_shards (default: 1), number_of_replicas (default: 0): ignored on
   Serverless unless `serverless_operator` is true
 - vector_index_type (default: bbq_disk)
 - index_clients (default: 8; 2 with `smoke_test`), index_bulk_size (default: 500),
   index_target_throughput (default: unlimited)
 - include_force_merge (default: true unless Serverless)
 - post_ingest_sleep (default: false), post_ingest_sleep_duration (default: 30)
 - search_clients (default: 8; 2 with `smoke_test`)
 - search_iterations (default: 2000; 100 with `smoke_test`)
 - search_warmup_iterations (default: 200; 20 with `smoke_test`)
 - k (default: 10), num_candidates (default: 100), rescore_oversample (default: -1, which keeps the index default)

### Reading the results

Rally reports throughput, latency and service time for each operation. The
error rate should be 0% for every operation.

* `slice-indexing` shows documents per second.
* Compare `knn-slice-small`, `-medium` and `-large` to see how search time
  changes with slice size. The filtered kNN operations and `lexical-slice` pick
  slices in proportion to their size, so they mostly hit large slices.
* To check the data, use `GET <index>/<slice>/_count` for one slice and
  `GET _cat/indices` for the total. A `_count` without a slice fails.

### Caveats

* A slice lives on one shard. A heavy-tailed distribution puts the largest
  slices on a few shards, so the shard count and `slice_sigma` change the
  results a lot.
* The first searches after a restart, or on a cold cache, are slower. Keep the
  warmup iterations, and on Serverless use `post_ingest_sleep` so that the
  search tier is ready before the searches start.
* Relevance scores depend on the other slices on the shard, so lexical results
  can differ between runs with different shard counts.
