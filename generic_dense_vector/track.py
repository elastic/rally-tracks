import functools
import json
import logging
import os
from collections import defaultdict

import zstandard
from esrally.track import loader

from .track_processor import QueriesDownloader

logger = logging.getLogger(__name__)

VECTOR_FIELD = "emb"

SIMILARITY_SCRIPTS = {
    "cosine": "cosineSimilarity(params.query, 'emb') + 1.0",
    "dot_product": "(1.0 + dotProduct(params.query, 'emb')) / 2.0",
    "l2_norm": "1.0 / (1.0 + l2norm(params.query, 'emb'))",
    "max_inner_product": "double d = dotProduct(params.query, 'emb'); return d < 0 ? 1.0 / (1.0 - d) : d + 1.0;",
}


def _load_queries(queries_path):
    """Read all records from a zstd-compressed NDJSON file."""
    queries = []
    with zstandard.open(queries_path, "rt") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            queries.append(json.loads(line))
    return queries


def _build_knn_clause(query, k, num_candidates, oversample, knn_options):
    knn_clause = {"field": VECTOR_FIELD, "query_vector": query["emb"], "k": k}
    if num_candidates is not None:
        knn_clause["num_candidates"] = num_candidates
    if query.get("filter"):
        knn_clause["filter"] = query["filter"]
    if oversample is not None:
        knn_clause["rescore_vector"] = {"oversample": oversample}
    knn_clause.update(knn_options or {})
    return knn_clause


def _docids(result):
    ids = []
    for hit in result["hits"]["hits"]:
        docid_values = hit.get("fields", {}).get("docid")
        if docid_values is not None:
            ids.append(str(docid_values[0]))
    return ids


class GroundTruthStore:
    """Cache for brute-force exact ground truth.

    Uses an lru_cache singleton so the cache survives across sequential task steps in the same
    worker process. Do not cache anything loop-bound (async clients, locks) - only plain data.
    """

    def __init__(self):
        # (index, ingest_percentage, queries_path, similarity) -> {query_number: [ordered docid strings]}
        self._store = defaultdict(dict)

    async def get(self, client, key, query_number, query, size, request_cache):
        index, _, _, similarity = key
        cached = self._store[key].get(query_number)
        if cached is None or len(cached) < size:
            cached = await _exact_ground_truth(client, index, query, size, request_cache, similarity)
            self._store[key][query_number] = cached
        return cached[:size]

    @classmethod
    @functools.lru_cache(maxsize=1)
    def get_instance(cls):
        return cls()


async def _exact_ground_truth(client, index, query, k, request_cache, similarity):
    """Compute exact top-k ground truth by scoring every document matching the filter.

    Returns an ordered list of docid strings (highest similarity first).
    """
    if similarity not in SIMILARITY_SCRIPTS:
        raise ValueError(f"Unsupported similarity '{similarity}'. Supported: {sorted(SIMILARITY_SCRIPTS)}")
    result = await client.search(
        index=index,
        body={
            "query": {
                "script_score": {
                    "query": query.get("filter") or {"match_all": {}},
                    "script": {
                        "source": SIMILARITY_SCRIPTS[similarity],
                        "params": {"query": query["emb"]},
                    },
                }
            },
            "size": k,
            "fields": ["docid"],
            "_source": False,
        },
        request_cache=request_cache,
    )
    return _docids(result)


class KnnSearchParamSource:
    """Param source for the per-query standalone kNN search op.

    Cycles through a query list one entry per params() call so Rally measures
    one search per iteration and records real per-query service_time.
    """

    def __init__(self, track, params, **kwargs):
        if len(track.indices) == 1:
            default_index = track.indices[0].name
        else:
            default_index = "_all"

        self._index_name = params.get("index", default_index)
        self._params = params

        self._queries_path = os.path.join(os.path.dirname(__file__), params["queries-file"])
        self._queries = None
        self._iters = 0
        self.infinite = True

    def partition(self, partition_index, total_partitions):
        return self

    def _ensure_queries_loaded(self):
        if self._queries is None:
            queries = _load_queries(self._queries_path)
            if not queries:
                raise ValueError(f"No queries loaded from '{self._queries_path}'.")
            self._queries = queries

    def params(self):
        self._ensure_queries_loaded()
        query = self._queries[self._iters]
        self._iters = (self._iters + 1) % len(self._queries)

        knn = _build_knn_clause(
            query,
            self._params["k"],
            self._params.get("num-candidates"),
            self._params.get("oversample"),
            self._params.get("knn-options"),
        )
        return {
            "index": self._index_name,
            "cache": self._params.get("cache", False),
            "body": {"knn": knn, "_source": False},
        }


class KnnRecallParamSource:
    def __init__(self, track, params, **kwargs):
        if len(track.indices) == 1:
            default_index = track.indices[0].name
        else:
            default_index = "_all"

        self._index_name = params.get("index", default_index)
        self._params = params
        self._queries_path = os.path.join(os.path.dirname(__file__), params["queries-file"])
        self.infinite = True

    def partition(self, partition_index, total_partitions):
        return self

    def params(self):
        k = self._params["k"]
        return {
            "index": self._index_name,
            "cache": self._params.get("cache", False),
            "k": k,
            "num_candidates": self._params.get("num-candidates"),
            "oversample": self._params.get("oversample"),
            "knn_options": self._params.get("knn-options"),
            "similarity": self._params.get("similarity", "cosine"),
            "request-timeout": self._params.get("request-timeout", 600),
            "queries_path": self._queries_path,
            "ingest_percentage": self._params.get("ingest-percentage", 100),
            "ground_truth_k": self._params.get("ground-truth-k", k),
            "compute_ground_truth": self._params.get("compute-ground-truth", False),
        }


class KnnRecallRunner:
    """Run a kNN query for each entry in the queries file and compute recall.

    Ground truth comes from the `ids` of each query. It is computed with an exact search instead when only part
    of the corpus was ingested (ingest_percentage < 100) or when `compute_ground_truth` is set, which is the case
    when no queries file was provided.
    """

    async def __call__(self, es, params):
        k = params["k"]
        ground_truth_k = max(params.get("ground_truth_k", k), k)
        num_candidates = params.get("num_candidates")
        index = params["index"]
        request_cache = params["cache"]
        request_timeout = params.get("request-timeout")
        queries_path = params["queries_path"]
        ingest_percentage = params.get("ingest_percentage", 100)
        similarity = params.get("similarity", "cosine")
        compute_ground_truth = ingest_percentage < 100 or params.get("compute_ground_truth", False)

        if not os.path.isfile(queries_path):
            raise FileNotFoundError(
                f"Queries file not found at '{queries_path}'. The track processor should have downloaded it during track preparation."
            )

        client = es.options(request_timeout=request_timeout) if request_timeout else es
        oversample = params.get("oversample")
        knn_options = params.get("knn_options")
        store = GroundTruthStore.get_instance()
        store_key = (index, ingest_percentage, queries_path, similarity)

        recall_total = 0
        ground_truth_total = 0
        min_recall = None
        max_recall = None
        failed_queries = 0
        query_number = 0

        with zstandard.open(queries_path, "rt") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue

                query = json.loads(line)
                knn_clause = _build_knn_clause(query, k, num_candidates, oversample, knn_options)

                try:
                    result = await client.search(
                        body={"knn": knn_clause, "fields": ["docid"], "_source": False},
                        index=index,
                        request_cache=request_cache,
                        size=k,
                    )
                except Exception:
                    logger.warning(
                        "Search failed for query with filter %s (k=%d, num_candidates=%s); skipping",
                        query.get("filter"),
                        k,
                        num_candidates,
                        exc_info=True,
                    )
                    failed_queries += 1
                    query_number += 1
                    continue

                knn_ids = set(_docids(result))

                if compute_ground_truth:
                    ordered = await store.get(client, store_key, query_number, query, ground_truth_k, request_cache)
                    ground_truth = set(ordered[:k])
                else:
                    ground_truth = {str(doc_id) for doc_id in query["ids"][:k]}

                ground_truth_count = len(ground_truth)
                matched_count = len(knn_ids & ground_truth)
                current_recall = matched_count / ground_truth_count if ground_truth_count > 0 else None

                if current_recall is not None:
                    recall_total += matched_count
                    ground_truth_total += ground_truth_count
                    min_recall = current_recall if min_recall is None else min(min_recall, current_recall)
                    max_recall = current_recall if max_recall is None else max(max_recall, current_recall)

                query_number += 1

        avg_recall = recall_total / ground_truth_total if ground_truth_total > 0 else None

        result_dict = {
            "avg_recall": avg_recall,
            "min_recall": min_recall,
            "max_recall": max_recall,
            "k": k,
            "num_candidates": num_candidates,
            "failed_queries": failed_queries,
        }
        logger.info("knn-recall results: %r", result_dict)
        return result_dict

    def __repr__(self, *args, **kwargs):
        return "knn-recall"


class SampleQueriesRunner:
    """Write query vectors sampled from the indexed documents to a queries file.

    Used when no queries file is provided. The sampled queries have no filter, and no `ids`, so recall is
    measured against exact ground truth. Each sampled vector is also an indexed document.
    """

    async def __call__(self, es, params):
        queries_path = os.path.join(os.path.dirname(__file__), params["queries-file"])
        count = params["count"]
        result = await es.search(
            index=params["index"],
            body={
                "query": {"function_score": {"query": {"match_all": {}}, "random_score": {"seed": params.get("seed", 42), "field": "_seq_no"}}},
                "size": count,
                "_source": [VECTOR_FIELD],
            },
        )
        hits = result["hits"]["hits"]
        if not hits:
            raise ValueError(f"Cannot sample queries: index '{params['index']}' has no documents.")
        with zstandard.open(queries_path, "wt") as f:
            for hit in hits:
                f.write(json.dumps({"emb": hit["_source"][VECTOR_FIELD]}) + "\n")
        logger.info("Wrote %d sampled queries to '%s'", len(hits), queries_path)
        return {"weight": len(hits), "unit": "queries"}

    def __repr__(self, *args, **kwargs):
        return "sample-queries"


def register(registry):
    registry.register_track_processor(QueriesDownloader())
    registry.register_track_processor(loader.DefaultTrackPreparator())
    registry.register_param_source("knn-search-param-source", KnnSearchParamSource)
    registry.register_param_source("knn-recall-param-source", KnnRecallParamSource)
    registry.register_runner("knn-recall", KnnRecallRunner(), async_runner=True)
    registry.register_runner("sample-queries", SampleQueriesRunner(), async_runner=True)
