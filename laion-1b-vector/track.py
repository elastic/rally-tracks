import bz2
import json
import logging
import os
import random
from functools import lru_cache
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

# The query and ground truth files are not tracked in git: QueriesDownloader fetches the ones a challenge needs
# into the track directory at prepare time.
QUERIES_BASE_URL = "https://rally-tracks.elastic.co/laion-1b"
# Sizes of the hosted files, used to detect incomplete or outdated local copies.
HOSTED_FILE_SIZES = {
    QUERIES_FILENAME: 31542564,
    QUERIES_RECALL_FILENAME: 40871347,
    "queries-recall-100m.json.bz2": 44714616,
    "queries-recall-10m.json.bz2": 44362580,
    "queries-recall-1m.json.bz2": 43927259,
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
    Splits the ground truth of a top-k query into the neighbors that every valid top-k contains and the
    neighbors tied with the k-th one, of which a valid top-k contains any ``effective_k - len(closer_ids)``.

    :param ground_truth: list of [vid, distance] pairs sorted by ascending distance.
    :param k: number of requested neighbors.
    :param epsilon: distances within epsilon of the k-th distance are considered ties.
    :return: tuple (closer_ids, tied_distances, effective_k, truncated) where
        * closer_ids are the ids of the ground-truth neighbors closer than the k-th one by more than epsilon,
        * tied_distances maps the ids of the ground-truth neighbors tied with the k-th one to their distance,
        * effective_k is min(k, len(ground_truth)),
        * truncated is True if the neighbors tied with the k-th one reach the last ground-truth entry, so the
          tie may continue past the end of the list; the recall of such a query is only a lower bound. This is
          always the case if k is the length of the list, because the next neighbor is unknown.
    """
    effective_k = min(k, len(ground_truth))
    if effective_k == 0:
        return set(), {}, 0, False
    kth_distance = ground_truth[effective_k - 1][1]
    tied_distances = {vid: distance for vid, distance in ground_truth if abs(distance - kth_distance) <= epsilon}
    closer_ids = {vid for vid, _ in ground_truth[:effective_k] if vid not in tied_distances}
    truncated = ground_truth[-1][1] <= kth_distance + epsilon
    return closer_ids, tied_distances, effective_k, truncated


def compute_query_recall(hits, ground_truth, k: int, epsilon: float = DEFAULT_TIE_EPSILON, scores_reliable: bool = False):
    """
    Computes the tie-aware recall of a single query.

    The result is the best overlap with any valid top-k: every hit closer than the k-th ground-truth neighbor
    counts, and hits tied with the k-th neighbor (e.g. one of several exact duplicates) count up to the number of
    slots left after the closer neighbors. A result that misses a closer neighbor therefore cannot get full
    credit by returning an extra tied one. Without ties this equals plain recall.

    If the tie at rank k is truncated (it reaches the end of the ground-truth list), some tied vectors are not
    listed. If ``scores_reliable`` is True, i.e. Elasticsearch computed the final scores from the stored vectors,
    such a query is resolved with anchors: listed hits tied with the k-th neighbor. Each anchor's score is shifted
    by its ground-truth offset from the k-th distance, which gives the score of the k-th distance. An unlisted
    hit whose score matches it is counted as tied. This is safe because every vector closer than the k-th
    neighbor is listed, so an unlisted hit is either tied or worse.

    :param hits: list of (vid, score) pairs returned by Elasticsearch.
    :param ground_truth: list of [vid, distance] pairs sorted by ascending distance, where distance = 1 - dot.
    :return: tuple (matches, effective_k, truncated, resolved) where resolved is True if a truncated query
        could be resolved with anchors. The recall of a truncated query that is not resolved is a lower bound.
    """
    closer_ids, tied_distances, effective_k, truncated = tie_aware_ground_truth(ground_truth, k, epsilon)
    hits = hits[:k]
    closer_hits = sum(1 for vid, _ in hits if vid in closer_ids)
    tied_hits = sum(1 for vid, _ in hits if vid in tied_distances)
    resolved = False
    if truncated and scores_reliable:
        kth_distance = ground_truth[effective_k - 1][1]
        listed_ids = {vid for vid, _ in ground_truth}
        # dot_product score = (1 + dot) / 2 = 1 - distance / 2, so a distance difference d is a score difference d / 2
        kth_scores = [score + (tied_distances[vid] - kth_distance) / 2 for vid, score in hits if vid in tied_distances]
        if kth_scores:
            resolved = True
            score_tolerance = epsilon / 2
            tied_hits += sum(
                1
                for vid, score in hits
                if vid not in listed_ids and any(abs(score - kth_score) <= score_tolerance for kth_score in kth_scores)
            )
    matches = closer_hits + min(tied_hits, effective_k - len(closer_ids))
    return matches, effective_k, truncated, resolved


def scores_from_stored_vectors(index_options: dict, query_oversample: Optional[float], element_type: str = "float") -> bool:
    """
    Returns True if the final kNN scores are computed from float32 stored vectors (not from quantized ones), so
    that identical vectors get identical scores regardless of the segment they are in, and distinct vectors
    keep the score differences of the ground truth.

    Reduced-precision stored vectors (e.g. ``bfloat16``, the default in vectordb index modes) are not reliable:
    distinct vectors can round to the same stored vector and get equal scores.

    :param index_options: the ``index_options`` of the vector field mapping.
    :param query_oversample: the query-time ``rescore_vector.oversample`` or None if not sent.
    :param element_type: the ``element_type`` of the vector field mapping.
    """
    if element_type != "float":
        return False
    if index_options.get("type") in UNQUANTIZED_INDEX_TYPES:
        return True
    if query_oversample is not None:
        return query_oversample > 0
    mapping_oversample = (index_options.get("rescore_vector") or {}).get("oversample", 0)
    return mapping_oversample > 0


@lru_cache(maxsize=1)
def _load_query_vectors(path):
    with bz2.open(path, "r") as queries_file:
        return tuple(json.loads(line) for line in queries_file)


class KnnParamSource:
    def __init__(self, track, params, **kwargs):
        if len(track.indices) == 1:
            default_index = track.indices[0].name
        else:
            default_index = "_all"

        self._index_name = params.get("index", default_index)
        self._params = params
        self._queries = None
        self._iters = 0
        self.infinite = True

    def _get_queries(self):
        if self._queries is None:
            path = os.path.join(os.path.dirname(__file__), QUERIES_FILENAME)
            queries = list(_load_query_vectors(path))
            random.Random(self._params.get("seed")).shuffle(queries)
            self._queries = queries
        return self._queries

    def partition(self, partition_index, total_partitions):
        # Rally partitions sources on the worker before starting the timed search task.
        self._get_queries()
        return self

    def params(self):
        k = self._params.get("k", 10)
        num_candidates = self._params.get("num-candidates", max(k, 10) * 2)
        oversample_rescore = self._params.get("oversample-rescore")

        queries = self._get_queries()
        query_vec = queries[self._iters]
        result = {
            "index": self._index_name,
            "cache": self._params.get("cache", False),
            "body": {
                "knn": build_knn_query(query_vec, k, num_candidates, oversample_rescore),
                # Rally's search runner ignores a top-level size; without it Elasticsearch returns 10 hits
                "size": k,
                "_source": False,
            },
        }

        self._iters += 1
        if self._iters >= len(queries):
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
            vector_mapping = index_mapping["mappings"]["properties"][VECTOR_FIELD]
            index_options = vector_mapping.get("index_options", {})
            # only serialized when it differs from the default, which is float outside vectordb index modes
            element_type = vector_mapping.get("element_type", "float")
        except Exception:  # noqa: BLE001
            logger.warning("Could not read the vector mapping; truncated ties will not be resolved with scores.", exc_info=True)
            return False
        return scores_from_stored_vectors(index_options, query_oversample, element_type)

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
                if effective_k > 0:
                    query_recall = matches / effective_k
                    min_recall = query_recall if min_recall is None else min(min_recall, query_recall)
                query_count += 1

        if exact_total <= 0:
            return None

        result = {
            # tie-aware, see compute_query_recall
            "avg_recall": recall_total / exact_total,
            # lowest per-query recall (matches / k), on the same scale as avg_recall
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


def required_query_files(track):
    """
    Returns the hosted files that the selected challenge needs: the queries and the ground truth files that its
    recall operations read. A ground truth file that is not hosted (a custom ``recall_ground_truth_file``) must
    be put in the track directory by the user.
    """
    files = [QUERIES_FILENAME]
    for task in track.selected_challenge_or_default.schedule:
        for sub_task in task:
            ground_truth_file = sub_task.operation.params.get("ground-truth-file")
            if ground_truth_file in HOSTED_FILE_SIZES and ground_truth_file not in files:
                files.append(ground_truth_file)
    return files


class QueriesDownloader:
    """
    Downloads the query and ground truth files into the track directory at prepare time, unless they are
    already there with the expected size.

    It must run before Rally's ``DefaultTrackPreparator``, which instantiates the param sources (and these read
    the files) to find the corpora to download.
    """

    def __init__(self, track_dir=None, force_download=False):
        self.track_dir = track_dir or os.path.dirname(os.path.abspath(__file__))
        self.force_download = force_download
        # injected by Rally; it honors offline mode, checks the size and writes the file atomically
        self.downloader = None

    def on_after_load_track(self, track):
        pass

    def on_prepare_track(self, track, data_root_dir):
        for file_name in required_query_files(track):
            path = os.path.join(self.track_dir, file_name)
            expected_size = HOSTED_FILE_SIZES[file_name]
            if not self.force_download and os.path.isfile(path) and os.path.getsize(path) == expected_size:
                logger.info("Queries file [%s] is already available.", path)
                continue
            self.downloader.download(QUERIES_BASE_URL, path, expected_size)
        return []


def prepare_offline_files(track, downloader, force_download=False):
    """
    Called by download.py when it builds an offline archive: downloads the query and ground truth files that the
    selected schedule needs into the track directory, which the archive includes.
    """
    processor = QueriesDownloader(force_download=force_download)
    processor.downloader = downloader
    processor.on_prepare_track(track, data_root_dir=None)


def register(registry):
    from esrally.track import loader

    # registering a track processor replaces Rally's default one, so it is registered again, after the downloader
    registry.register_track_processor(QueriesDownloader())
    registry.register_track_processor(loader.DefaultTrackPreparator())
    registry.register_param_source("knn-param-source", KnnParamSource)
    registry.register_param_source("knn-recall-param-source", KnnRecallParamSource)
    registry.register_runner("knn-recall", KnnRecallRunner(), async_runner=True)
