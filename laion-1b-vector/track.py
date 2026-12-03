import bz2
import json
import logging
import os
import random
from typing import Optional

logger = logging.getLogger(__name__)

QUERIES_FILENAME: str = "queries.json.bz2"
QUERIES_RECALL_FILENAME: str = "queries-recall.json.bz2"
# Exact top-100 ground truth of the same queries for each dataset that has one. The neighbors of a subset are
# not a prefix of the 1B neighbors, so every dataset needs its own file.
GROUND_TRUTH_FILES = {
    "1b": QUERIES_RECALL_FILENAME,
    "100m": "queries-recall-100m.json.bz2",
    "10m": "queries-recall-10m.json.bz2",
    "1m": "queries-recall-1m.json.bz2",
}

# Number of neighbors listed per query in the ground truth files; recall can only be measured up to this k.
MAX_RECALL_K = 100

VECTOR_FIELD = "emb"
ID_FIELD = "vid"

# Ground-truth distances are 1 - dot_product, written with float32 precision. Two neighbors whose
# distances differ by at most this much are treated as tied.
DEFAULT_TIE_EPSILON = 1e-6

# Vector index types that do not quantize; their scores are always computed from the stored vectors.
UNQUANTIZED_INDEX_TYPES = {"hnsw", "flat"}


def build_knn_query(query_vector, k: int, num_candidates: int, oversample_rescore: Optional[float] = None):
    knn_query = {"field": VECTOR_FIELD, "query_vector": query_vector, "k": k, "num_candidates": num_candidates}
    if oversample_rescore is not None and oversample_rescore >= 0:
        knn_query["rescore_vector"] = {"oversample": oversample_rescore}
    return knn_query


def tie_aware_ground_truth(ground_truth, k: int, epsilon: float = DEFAULT_TIE_EPSILON):
    """
    Computes the set of ids that count as correct answers for a top-k query.

    :param ground_truth: list of [vid, distance] pairs sorted by ascending distance.
    :param k: number of requested neighbors.
    :param epsilon: distances within epsilon of the k-th distance are considered ties.
    :return: tuple (correct_ids, effective_k, truncated) where
        * correct_ids are the ids of the first k ground-truth neighbors plus every further ground-truth
          neighbor tied with the k-th one,
        * effective_k is min(k, len(ground_truth)),
        * truncated is True if there is a tie at rank k that reaches the last ground-truth entry, so it may
          continue past the end of the list; the recall of such a query is only a lower bound.
    """
    effective_k = min(k, len(ground_truth))
    if effective_k == 0:
        return set(), 0, False
    kth_distance = ground_truth[effective_k - 1][1]
    threshold = kth_distance + epsilon
    correct_ids = {vid for vid, _ in ground_truth[:effective_k]}
    for vid, distance in ground_truth[effective_k:]:
        if distance > threshold:
            break
        correct_ids.add(vid)
    # number of ground-truth entries tied with the k-th one (including itself)
    tied = sum(1 for _, distance in ground_truth if abs(distance - kth_distance) <= epsilon)
    truncated = tied > 1 and ground_truth[-1][1] <= threshold
    return correct_ids, effective_k, truncated


def compute_query_recall(hits, ground_truth, k: int, epsilon: float = DEFAULT_TIE_EPSILON, scores_reliable: bool = False):
    """
    Computes the tie-aware recall of a single query.

    A hit is correct if it is one of the first k ground-truth neighbors, or if it is tied with the k-th
    ground-truth neighbor (e.g. one of several exact duplicates). Matches are capped at k so that a query can
    never score above 1.0. Without ties this equals plain recall.

    If the tie at rank k is truncated (it reaches the end of the ground-truth list), some tied vectors are not
    listed. If ``scores_reliable`` is True, i.e. Elasticsearch computed the final scores from the stored vectors,
    such a query is resolved with anchors: listed hits tied with the k-th neighbor. An unlisted hit whose score
    equals an anchor's score is counted as tied. This is safe because every vector closer than the k-th
    neighbor is listed, so an unlisted hit is either tied or worse.

    :param hits: list of (vid, score) pairs returned by Elasticsearch.
    :param ground_truth: list of [vid, distance] pairs sorted by ascending distance, where distance = 1 - dot.
    :return: tuple (matches, effective_k, truncated, resolved) where resolved is True if a truncated query
        could be resolved with anchors. The recall of a truncated query that is not resolved is a lower bound.
    """
    correct_ids, effective_k, truncated = tie_aware_ground_truth(ground_truth, k, epsilon)
    hits = hits[:k]
    matches = sum(1 for vid, _ in hits if vid in correct_ids)
    resolved = False
    if truncated and scores_reliable:
        kth_distance = ground_truth[effective_k - 1][1]
        tied_ids = {vid for vid, distance in ground_truth if abs(distance - kth_distance) <= epsilon}
        listed_ids = {vid for vid, _ in ground_truth}
        anchor_scores = [score for vid, score in hits if vid in tied_ids]
        if anchor_scores:
            resolved = True
            # dot_product score = (1 + dot) / 2, so a distance difference of epsilon is a score difference of epsilon / 2
            score_tolerance = epsilon / 2
            for vid, score in hits:
                if vid not in listed_ids and any(abs(score - anchor) <= score_tolerance for anchor in anchor_scores):
                    matches += 1
    return min(matches, effective_k), effective_k, truncated, resolved


def scores_from_stored_vectors(index_options: dict, query_oversample: Optional[float]) -> bool:
    """
    Returns True if the final kNN scores are computed from the stored vectors (not from quantized ones), so
    that identical vectors get identical scores regardless of the segment they are in.

    :param index_options: the ``index_options`` of the vector field mapping.
    :param query_oversample: the query-time ``rescore_vector.oversample`` or None if not sent.
    """
    if index_options.get("type") in UNQUANTIZED_INDEX_TYPES:
        return True
    if query_oversample is not None:
        return query_oversample > 0
    mapping_oversample = (index_options.get("rescore_vector") or {}).get("oversample", 0)
    return mapping_oversample > 0


class KnnParamSource:
    def __init__(self, track, params, **kwargs):
        if len(track.indices) == 1:
            default_index = track.indices[0].name
        else:
            default_index = "_all"

        self._index_name = params.get("index", default_index)
        self._params = params
        self._queries = []
        self._seed = params.get("seed")

        cwd = os.path.dirname(__file__)
        with bz2.open(os.path.join(cwd, QUERIES_FILENAME), "r") as queries_file:
            for vector_query in queries_file:
                self._queries.append(json.loads(vector_query))
        random.Random(self._seed).shuffle(self._queries)

        self._iters = 0
        self._max_iters = len(self._queries)
        self.infinite = True

    def partition(self, partition_index, total_partitions):
        return self

    def params(self):
        k = self._params.get("k", 10)
        num_candidates = self._params.get("num-candidates", max(k, 10) * 2)
        oversample_rescore = self._params.get("oversample-rescore")

        query_vec = self._queries[self._iters]
        result = {
            "index": self._index_name,
            "cache": self._params.get("cache", False),
            "size": k,
            "body": {
                "knn": build_knn_query(query_vec, k, num_candidates, oversample_rescore),
                "_source": False,
            },
        }

        self._iters += 1
        if self._iters >= self._max_iters:
            self._iters = 0
        return result


class KnnRecallParamSource:
    def __init__(self, track, params, **kwargs):
        if len(track.indices) == 1:
            default_index = track.indices[0].name
        else:
            default_index = "_all"

        self._index_name = params.get("index", default_index)
        self._params = params
        self.infinite = True

        k = params.get("k", 10)
        if k > MAX_RECALL_K:
            raise ValueError(f"Recall needs k <= {MAX_RECALL_K} (the ground truth lists {MAX_RECALL_K} neighbors per query), got k={k}")
        ground_truth_file = params.get("ground-truth-file", QUERIES_RECALL_FILENAME)
        if not os.path.isfile(os.path.join(os.path.dirname(__file__), ground_truth_file)):
            raise ValueError(f"Ground truth file [{ground_truth_file}] not found in the track directory")

    def partition(self, partition_index, total_partitions):
        return self

    def params(self):
        k = self._params.get("k", 10)
        return {
            "index": self._index_name,
            "cache": self._params.get("cache", False),
            "k": k,
            "num_candidates": self._params.get("num-candidates", max(k, 10) * 2),
            "oversample_rescore": self._params.get("oversample-rescore"),
            "num_queries": self._params.get("num-queries"),
            "tie_epsilon": self._params.get("tie-epsilon", DEFAULT_TIE_EPSILON),
            "scores_reliable": self._params.get("scores-reliable"),
            "ground_truth_file": self._params.get("ground-truth-file", QUERIES_RECALL_FILENAME),
        }


class KnnRecallRunner:
    @staticmethod
    async def _scores_reliable(es, index, query_oversample) -> bool:
        try:
            response = await es.indices.get_mapping(index=index)
            mappings = getattr(response, "body", response)
            # all indices share the same mapping, use the first one
            index_mapping = next(iter(mappings.values()))
            index_options = index_mapping["mappings"]["properties"][VECTOR_FIELD].get("index_options", {})
        except Exception:  # noqa: BLE001
            logger.warning("Could not read the vector mapping; truncated ties will not be resolved with scores.", exc_info=True)
            return False
        return scores_from_stored_vectors(index_options, query_oversample)

    async def __call__(self, es, params):
        k = params["k"]
        num_candidates = params["num_candidates"]
        index = params["index"]
        request_cache = params["cache"]
        num_queries = params.get("num_queries")
        epsilon = params.get("tie_epsilon", DEFAULT_TIE_EPSILON)
        scores_reliable = params.get("scores_reliable")
        if scores_reliable is None:
            scores_reliable = await self._scores_reliable(es, index, params.get("oversample_rescore"))

        recall_total = 0
        exact_total = 0
        min_recall = None
        truncated_queries = 0
        unresolved_query_ids = []
        query_count = 0

        cwd = os.path.dirname(__file__)
        ground_truth_file = params.get("ground_truth_file", QUERIES_RECALL_FILENAME)
        with bz2.open(os.path.join(cwd, ground_truth_file), "r") as queries_file:
            for line in queries_file:
                if num_queries is not None and query_count >= num_queries:
                    break
                query = json.loads(line)
                body = {
                    "knn": build_knn_query(query["emb"], k, num_candidates, params.get("oversample_rescore")),
                    "_source": False,
                    "docvalue_fields": [ID_FIELD],
                }
                knn_result = await es.search(index=index, request_cache=request_cache, size=k, body=body)
                hits = [(hit["fields"][ID_FIELD][0], hit["_score"]) for hit in knn_result["hits"]["hits"]]

                matches, effective_k, truncated, resolved = compute_query_recall(hits, query["ids"], k, epsilon, scores_reliable)
                recall_total += matches
                exact_total += effective_k
                truncated_queries += int(truncated)
                if truncated and not resolved:
                    unresolved_query_ids.append(query.get("query_id", query_count))
                min_recall = matches if min_recall is None else min(min_recall, matches)
                query_count += 1

        if exact_total <= 0:
            return None

        result = {
            # tie-aware, see compute_query_recall
            "avg_recall": recall_total / exact_total,
            "min_recall": min_recall,
            "k": k,
            "num_candidates": num_candidates,
            "num_queries": query_count,
            "ground_truth_file": ground_truth_file,
            "scores_reliable": scores_reliable,
            # queries whose tie at rank k may extend past the ground-truth list
            "queries_with_truncated_ties": truncated_queries,
            # truncated queries that could not be resolved with anchor scores; their recall is a lower bound
            "queries_with_unresolved_truncated_ties": len(unresolved_query_ids),
        }
        logger.info(f"Recall results: {result}")
        if unresolved_query_ids:
            logger.info(f"Query ids with unresolved truncated ties (k={k}): {unresolved_query_ids}")
        return result

    def __repr__(self, *args, **kwargs):
        return "knn-recall"


def register(registry):
    registry.register_param_source("knn-param-source", KnnParamSource)
    registry.register_param_source("knn-recall-param-source", KnnRecallParamSource)
    registry.register_runner("knn-recall", KnnRecallRunner(), async_runner=True)
