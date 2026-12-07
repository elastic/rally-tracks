# Licensed to Elasticsearch B.V. under one or more contributor
# license agreements. See the NOTICE file distributed with
# this work for additional information regarding copyright
# ownership. Elasticsearch B.V. licenses this file to you under
# the Apache License, Version 2.0 (the "License"); you may
# not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
# 	http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing,
# software distributed under the License is distributed on an
# "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
# KIND, either express or implied.  See the License for the
# specific language governing permissions and limitations
# under the License.

import importlib.util
import json
import pathlib
import random
import shutil
import sys
import tarfile

import jinja2
import pytest

TRACK_DIR = pathlib.Path(__file__).parents[1]

_spec = importlib.util.spec_from_file_location("laion_1b_vector_track", TRACK_DIR / "track.py")
track_module = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(track_module)


def _render(subdir, template, **params):
    env = jinja2.Environment(loader=jinja2.FileSystemLoader(str(TRACK_DIR / subdir)))
    return env.get_template(template).render(**params)


def render_operations(**params):
    return json.loads(f"[{_render('operations', 'default.json', **params)}]")


def render_challenge(**params):
    return json.loads(_render("challenges", "default.json", **params))


def render_index(**params):
    return json.loads(_render(".", "index.json", **params))


def render_track_corpora(**params):
    # operations and challenges are rendered by Rally's rally.collect; stub it to test the corpora alone
    loader = jinja2.ChoiceLoader(
        [jinja2.FileSystemLoader(str(TRACK_DIR)), jinja2.DictLoader({"rally.helpers": "{% macro collect(parts) %}{% endmacro %}"})]
    )
    return json.loads(jinja2.Environment(loader=loader).get_template("track.json").render(**params))["corpora"]


class TestRenderedIndex:
    def test_defaults(self):
        index = render_index()
        settings = index["settings"]["index"]
        assert settings["mode"] == "vectordb_document"
        assert settings["number_of_shards"] == 20
        assert settings["number_of_replicas"] == 0
        props = index["mappings"]["properties"]
        assert props["emb"]["index_options"] == {"type": "bbq_hnsw"}
        assert props["emb"]["similarity"] == "dot_product"
        assert props["emb"]["dims"] == 768
        assert "element_type" not in props["emb"]
        assert props["vid"] == {"type": "integer", "index": False, "doc_values": True}

    def test_shards_depend_on_dataset(self):
        assert render_index(dataset="1m")["settings"]["index"]["number_of_shards"] == 1
        assert render_index(dataset="10m")["settings"]["index"]["number_of_shards"] == 1
        assert render_index(dataset="100m")["settings"]["index"]["number_of_shards"] == 2
        assert render_index(dataset="100m", number_of_shards=7)["settings"]["index"]["number_of_shards"] == 7

    def test_custom_index_mode_and_vector_options(self):
        index = render_index(
            index_mode="standard",
            vector_index_type="int8_hnsw",
            vector_index_element_type="bfloat16",
            hnsw_m=32,
            hnsw_ef_construction=200,
        )
        assert index["settings"]["index"]["mode"] == "standard"
        emb = index["mappings"]["properties"]["emb"]
        assert emb["element_type"] == "bfloat16"
        assert emb["index_options"] == {"type": "int8_hnsw", "m": 32, "ef_construction": 200}

    def test_serverless_omits_shard_settings(self):
        settings = render_index(build_flavor="serverless")["settings"]["index"]
        assert "number_of_shards" not in settings
        assert settings["mode"] == "vectordb_document"


class TestRenderedOperations:
    def test_corpus_follows_dataset(self):
        bulk = next(o for o in render_operations() if o["name"] == "index-append")
        assert bulk["corpora"] == ["laion-1b"]
        bulk = next(o for o in render_operations(dataset="1m") if o["name"] == "index-append")
        assert bulk["corpora"] == ["laion-1m"]

    def test_search_ops(self):
        ops = render_operations(search_ops=[(10, 15)], oversample_rescore=2)
        search = next(o for o in ops if o["name"] == "knn-search-10-15")
        recall = next(o for o in ops if o["name"] == "knn-recall-10-15")
        assert search["k"] == 10 and search["num-candidates"] == 15 and search["oversample-rescore"] == 2
        assert recall["k"] == 10 and recall["num-candidates"] == 15

    def test_no_recall_operation_for_k_above_ground_truth_size(self):
        names = [o["name"] for o in render_operations(search_ops=[(10, 30), (200, 400)])]
        assert "knn-search-200-400" in names
        assert "knn-recall-10-30" in names
        assert "knn-recall-200-400" not in names

    def test_unknown_dataset_has_no_recall(self):
        assert not any(o["name"].startswith("knn-recall") for o in render_operations(dataset="bogus"))

    def test_ground_truth_follows_corpus_override(self):
        for corpora in (["laion-1m"], "laion-1m"):
            ops = render_operations(corpora=corpora)
            assert next(o for o in ops if o["name"] == "index-append")["corpora"] == ["laion-1m"]
            recall = next(o for o in ops if o["name"] == "knn-recall-10-30")
            assert recall["ground-truth-file"] == track_module.GROUND_TRUTH_FILES["1m"]

    def test_no_recall_without_matching_ground_truth(self):
        for params in ({"dataset": "1m", "ingest_percentage": 10}, {"corpora": ["laion-1m", "laion-10m"]}, {"corpora": ["custom"]}):
            assert not any(o["name"].startswith("knn-recall") for o in render_operations(**params)), params
        ops = render_operations(dataset="1m", ingest_percentage=10, recall_ground_truth_file="custom.json.bz2")
        assert next(o for o in ops if o["name"] == "knn-recall-10-30")["ground-truth-file"] == "custom.json.bz2"

    def test_ground_truth_file_follows_dataset(self):
        for dataset, expected in track_module.GROUND_TRUTH_FILES.items():
            recall = next(o for o in render_operations(dataset=dataset) if o["name"] == "knn-recall-10-30")
            assert recall["ground-truth-file"] == expected
            assert expected in track_module.HOSTED_FILE_SIZES
        recall = next(
            o for o in render_operations(dataset="1m", recall_ground_truth_file="custom.json.bz2") if o["name"] == "knn-recall-10-30"
        )
        assert recall["ground-truth-file"] == "custom.json.bz2"


class TestTrackJson:
    def test_1m_corpus_uses_its_own_file(self):
        (laion_1m,) = render_track_corpora(dataset="1m")
        assert laion_1m["name"] == "laion-1m"
        assert [d["source-file"] for d in laion_1m["documents"]] == ["laion-1b-documents_base64-1m.json.zst"]
        assert laion_1m["documents"][0]["document-count"] == 1_000_000
        assert laion_1m["documents"][0]["uncompressed-bytes"] == 4_119_888_890

    def test_only_selected_corpus_is_rendered(self):
        assert [c["name"] for c in render_track_corpora()] == ["laion-1b"]
        for dataset, num_files in (("100m", 10), ("10m", 1), ("1m", 1)):
            (corpus,) = render_track_corpora(dataset=dataset)
            assert corpus["name"] == f"laion-{dataset}" and len(corpus["documents"]) == num_files
        assert [c["name"] for c in render_track_corpora(corpora="laion-1m")] == ["laion-1m"]
        assert [c["name"] for c in render_track_corpora(corpora=["laion-10m", "laion-1m"])] == ["laion-10m", "laion-1m"]


class TestRenderedChallenge:
    def test_default_schedule(self):
        names = [step.get("name") for step in render_challenge()["schedule"]]
        assert names.index("index-append") < names.index("wait-until-merges-finish") < names.index("search-knn-10-30-single-client")
        assert "recall-knn-10-30" in names
        assert not any("force-merge" in (n or "") for n in names)

    def test_recall_for_datasets_with_ground_truth(self):
        for dataset in ("1b", "100m", "10m", "1m"):
            names = [step.get("name") for step in render_challenge(dataset=dataset)["schedule"]]
            assert "recall-knn-10-30" in names and "recall-knn-100-1000" in names

    def test_no_recall_for_k_above_ground_truth_size(self):
        names = [step.get("name") for step in render_challenge(search_ops=[(10, 30), (200, 400)])["schedule"]]
        assert "recall-knn-10-30" in names
        assert "search-knn-200-400-single-client" in names
        assert "recall-knn-200-400" not in names

    def test_no_recall_without_matching_ground_truth(self):
        for params in ({"dataset": "1m", "ingest_percentage": 10}, {"corpora": ["laion-1m", "laion-10m"]}, {"dataset": "bogus"}):
            names = [step.get("name") for step in render_challenge(**params)["schedule"]]
            assert "search-knn-10-30-single-client" in names
            assert not any((n or "").startswith("recall-") for n in names), params
        names = [step.get("name") for step in render_challenge(corpora=["laion-1m"])["schedule"]]
        assert "recall-knn-10-30" in names

    def test_recall_can_be_disabled(self):
        names = [step.get("name") for step in render_challenge(dataset="1m", include_recall=False)["schedule"]]
        assert not any((n or "").startswith("recall-") for n in names)


def hits(*vids, score=0.9):
    return [(vid, score) for vid in vids]


class TestTieAwareRecall:
    def test_no_ties_equals_plain_recall(self):
        gt = [[1, 0.1], [2, 0.2], [3, 0.3], [4, 0.4]]
        assert track_module.compute_query_recall(hits(1, 3), gt, k=2) == (1, 2, False, False)

    def test_tied_duplicates_are_all_correct(self):
        # five exact duplicates at distance 0, k=2: any two of them are a perfect answer
        gt = [[10, 0.0], [11, 0.0], [12, 0.0], [13, 0.0], [14, 0.0], [20, 0.1]]
        assert track_module.compute_query_recall(hits(13, 14), gt, k=2) == (2, 2, False, False)

    def test_tied_hits_cannot_replace_a_missed_closer_neighbor(self):
        # like query 8 of the 1B ground truth: four neighbors closer than a tie that starts at rank 5
        gt = [[1, 0.01], [2, 0.02], [3, 0.03], [4, 0.04]] + [[vid, 0.05] for vid in range(5, 15)] + [[15, 0.06]]
        assert track_module.compute_query_recall(hits(*range(2, 12)), gt, k=10) == (9, 10, False, False)
        assert track_module.compute_query_recall(hits(1, 2, 3, 4, *range(9, 15)), gt, k=10) == (10, 10, False, False)

    def test_score_resolved_ties_are_capped_at_remaining_slots(self):
        gt = [[1, 0.01], [10, 0.05], [11, 0.05]]
        assert track_module.compute_query_recall(hits(10, 98, score=0.975), gt, k=2, scores_reliable=True) == (1, 2, True, True)

    def test_matches_are_capped_at_k(self):
        gt = [[10, 0.0], [11, 0.0], [12, 0.0], [20, 0.1]]
        matches, effective_k, _, _ = track_module.compute_query_recall(hits(10, 11, 12), gt, k=2)
        assert matches == effective_k == 2

    def test_tie_reaching_end_of_list_is_truncated(self):
        gt = [[10, 0.0], [11, 0.0], [12, 0.0]]
        assert track_module.compute_query_recall(hits(10), gt, k=1)[2] is True

    def test_k_equal_to_list_length_is_truncated(self):
        # the neighbor after the last listed one is unknown and may be tied with it
        gt = [[1, 0.1], [2, 0.2], [3, 0.3]]
        assert track_module.compute_query_recall(hits(1, 2, 3), gt, k=3) == (3, 3, True, False)
        gt = [[1, 0.1], [2, 0.3], [3, 0.3]]
        assert track_module.compute_query_recall(hits(1, 2, 3), gt, k=3)[2] is True

    def test_k_below_list_length_without_tie_at_end_is_not_truncated(self):
        gt = [[1, 0.1], [2, 0.2], [3, 0.3]]
        assert track_module.compute_query_recall(hits(1, 2), gt, k=2) == (2, 2, False, False)

    def test_epsilon(self):
        gt = [[1, 0.1], [2, 0.1000004], [3, 0.2]]
        assert track_module.compute_query_recall(hits(2), gt, k=1)[0] == 1
        assert track_module.compute_query_recall(hits(2), gt, k=1, epsilon=1e-8)[0] == 0


class TestTruncatedTieResolution:
    # four listed duplicates at distance 0 fill the whole ground-truth list; more duplicates exist in the dataset
    GT = [[10, 0.0], [11, 0.0], [12, 0.0], [13, 0.0]]

    def test_unlisted_hits_with_anchor_score_are_correct(self):
        # 10 and 11 are listed anchors; 98 and 99 are unlisted duplicates with the same score
        result = track_module.compute_query_recall(hits(10, 11, 98, 99, score=1.0), self.GT, k=4, scores_reliable=True)
        assert result == (4, 4, True, True)

    def test_unlisted_hits_with_lower_score_are_misses(self):
        h = [(10, 1.0), (11, 1.0), (98, 0.95), (99, 0.95)]
        assert track_module.compute_query_recall(h, self.GT, k=4, scores_reliable=True) == (2, 4, True, True)

    def test_duplicates_of_each_other_without_anchor_are_not_credited(self):
        # all hits share a score but none is a listed tied neighbor: unresolved, lower bound
        result = track_module.compute_query_recall(hits(97, 98, 99, score=1.0), self.GT, k=2, scores_reliable=True)
        assert result == (0, 2, True, False)

    def test_unreliable_scores_keep_lower_bound(self):
        result = track_module.compute_query_recall(hits(10, 98, score=1.0), self.GT, k=2, scores_reliable=False)
        assert result == (1, 2, True, False)

    def test_unlisted_hit_tied_with_last_neighbor_at_k_equal_to_list_length(self):
        gt = [[1, 0.1], [2, 0.3], [3, 0.3]]
        h = [(1, 0.95), (2, 0.85), (99, 0.85)]
        assert track_module.compute_query_recall(h, gt, k=3, scores_reliable=True) == (3, 3, True, True)

    def test_score_tolerance_is_relative_to_kth_distance(self):
        # anchor 12 is tied with the k-th distance 0.1 within epsilon; unlisted hits are compared with the
        # score of distance 0.1, not with the anchor's score
        gt = [[10, 0.1], [11, 0.1], [12, 0.1000009]]
        anchor = (12, 1 - 0.1000009 / 2)
        assert track_module.compute_query_recall([anchor, (99, 1 - 0.1000018 / 2)], gt, k=2, scores_reliable=True) == (1, 2, True, True)
        assert track_module.compute_query_recall([anchor, (99, 1 - 0.1000008 / 2)], gt, k=2, scores_reliable=True) == (2, 2, True, True)

    def test_non_truncated_query_ignores_scores(self):
        gt = [[10, 0.0], [11, 0.0], [20, 0.1]]
        result = track_module.compute_query_recall(hits(10, 98, score=1.0), gt, k=2, scores_reliable=True)
        assert result == (1, 2, False, False)


class TestScoresFromStoredVectors:
    def test_unquantized_types(self):
        assert track_module.scores_from_stored_vectors({"type": "hnsw"}, None) is True
        assert track_module.scores_from_stored_vectors({"type": "flat"}, 0) is True

    def test_bbq_default_oversample_in_mapping(self):
        options = {"type": "bbq_hnsw", "rescore_vector": {"oversample": 3.0}}
        assert track_module.scores_from_stored_vectors(options, None) is True
        assert track_module.scores_from_stored_vectors(options, 0) is False

    def test_quantized_without_rescore(self):
        assert track_module.scores_from_stored_vectors({"type": "int8_hnsw"}, None) is False
        assert track_module.scores_from_stored_vectors({"type": "int8_hnsw"}, 2.0) is True

    def test_reduced_precision_element_type(self):
        options = {"type": "bbq_hnsw", "rescore_vector": {"oversample": 3.0}}
        assert track_module.scores_from_stored_vectors(options, None, "bfloat16") is False
        assert track_module.scores_from_stored_vectors({"type": "hnsw"}, None, "bfloat16") is False
        assert track_module.scores_from_stored_vectors({"type": "hnsw"}, None, "float") is True


class FakeIndices:
    def __init__(self, index_options, element_type=None):
        self._index_options = index_options
        self._element_type = element_type

    async def get_mapping(self, index):
        emb = {"index_options": self._index_options}
        if self._element_type is not None:
            emb["element_type"] = self._element_type
        return {index: {"mappings": {"properties": {"emb": emb}}}}


class FakeEs:
    """Returns the ground-truth top-k for every query, replacing listed tied neighbors with unlisted duplicates."""

    def __init__(self, ground_truth_by_vector, index_options, replace_listed_ties=False, element_type=None):
        self.indices = FakeIndices(index_options, element_type)
        self._gt = ground_truth_by_vector
        self._replace = replace_listed_ties

    async def search(self, index, request_cache, size, body):
        gt = self._gt[tuple(body["knn"]["query_vector"][:8])]
        kth_distance = gt[size - 1][1]
        truncated = gt[-1][1] == kth_distance
        result = []
        kept_anchor = False
        for vid, distance in gt[:size]:
            # for truncated queries, keep one listed tied hit as anchor and replace the other tied hits with
            # unlisted duplicates (same distance, so same score)
            if self._replace and truncated and distance == kth_distance:
                if kept_anchor:
                    vid = 10**10 + vid
                kept_anchor = True
            result.append({"_score": (2 - distance) / 2, "fields": {"vid": [vid]}})
        return {"hits": {"hits": result}}


def _write_ground_truth(path, num_plain=10, num_duplicates=10):
    """
    Writes a ground truth file with queries whose neighbors all have distinct distances, and queries whose 100
    listed neighbors are exact duplicates of each other, so their tie at rank k is truncated.
    """
    import bz2

    gt = {}
    with bz2.open(path, "wt") as f:
        for query_id in range(num_plain + num_duplicates):
            emb = [float(query_id)] + [0.0] * 7
            if query_id < num_plain:
                ids = [[query_id * 1000 + j, 0.001 + 0.01 * j] for j in range(track_module.MAX_RECALL_K)]
            else:
                ids = [[query_id * 1000 + j, 0.2] for j in range(track_module.MAX_RECALL_K)]
            f.write(json.dumps({"query_id": query_id, "emb": emb, "ids": ids}) + "\n")
            gt[tuple(emb)] = ids
    return gt


@pytest.mark.asyncio
class TestKnnRecallRunner:
    PARAMS = {"index": "laion", "cache": False, "k": 10, "num_candidates": 20, "oversample_rescore": None}

    @pytest.fixture(autouse=True)
    def _ground_truth(self, tmp_path):
        self.ground_truth_file = str(tmp_path / "queries-recall.json.bz2")
        self.ground_truth = _write_ground_truth(self.ground_truth_file)

    async def _run(self, **fake_kwargs):
        es = FakeEs(self.ground_truth, **fake_kwargs)
        return await track_module.KnnRecallRunner()(es, dict(self.PARAMS, ground_truth_file=self.ground_truth_file))

    async def test_perfect_results(self):
        result = await self._run(index_options={"type": "bbq_hnsw", "rescore_vector": {"oversample": 3.0}})
        assert result["avg_recall"] == 1.0
        assert result["min_recall"] == 1.0
        assert result["num_queries"] == 20
        assert result["scores_reliable"] is True
        assert result["queries_with_unresolved_truncated_ties"] == 0

    async def test_unlisted_ties_resolved_with_reliable_scores(self):
        result = await self._run(index_options={"type": "bbq_hnsw", "rescore_vector": {"oversample": 3.0}}, replace_listed_ties=True)
        assert result["queries_with_truncated_ties"] == 10
        assert result["avg_recall"] == 1.0
        assert result["queries_with_unresolved_truncated_ties"] == 0

    async def test_unlisted_ties_are_lower_bound_without_rescore(self):
        result = await self._run(index_options={"type": "int8_hnsw"}, replace_listed_ties=True)
        assert result["scores_reliable"] is False
        assert result["avg_recall"] < 1.0
        # a truncated query keeps one listed tied hit (the anchor) out of k = 10
        assert result["min_recall"] == pytest.approx(0.1)
        assert result["queries_with_unresolved_truncated_ties"] == result["queries_with_truncated_ties"] > 0

    async def test_unlisted_ties_are_lower_bound_with_bfloat16(self):
        result = await self._run(
            index_options={"type": "bbq_hnsw", "rescore_vector": {"oversample": 3.0}}, element_type="bfloat16", replace_listed_ties=True
        )
        assert result["scores_reliable"] is False
        assert result["avg_recall"] < 1.0
        assert result["queries_with_unresolved_truncated_ties"] == result["queries_with_truncated_ties"] > 0


class _FakeTrack:
    indices = []


@pytest.fixture
def local_query_files(tmp_path, monkeypatch):
    """Points the param sources at small query and ground truth files instead of the downloaded ones."""
    import bz2

    queries = tmp_path / "queries.json.bz2"
    with bz2.open(queries, "wt") as f:
        for i in range(8):
            f.write(json.dumps([i] * 768) + "\n")
    ground_truth = tmp_path / "queries-recall.json.bz2"
    _write_ground_truth(ground_truth, num_plain=1, num_duplicates=0)
    # os.path.join(track_dir, absolute_path) returns the absolute path
    monkeypatch.setattr(track_module, "QUERIES_FILENAME", str(queries))
    monkeypatch.setattr(track_module, "QUERIES_RECALL_FILENAME", str(ground_truth))


@pytest.mark.usefixtures("local_query_files")
class TestKnnParamSource:
    def test_sources_share_one_decode_and_shuffle_independently(self, monkeypatch):
        from unittest.mock import Mock

        open_queries = Mock(wraps=track_module.bz2.open)
        monkeypatch.setattr(track_module.bz2, "open", open_queries)
        first, second = (track_module.KnnParamSource(_FakeTrack(), {"seed": seed}) for seed in (1, 2))
        open_queries.assert_not_called()

        def next_id(source):
            return source.params()["body"]["knn"]["query_vector"][0]

        first.partition(0, 1)
        open_queries.assert_called_once()
        first_ids = [next_id(first)]
        second.partition(0, 2)
        second_ids = [next_id(second)]
        second.partition(1, 2)
        first_ids.extend(next_id(first) for _ in range(8))
        second_ids.extend(next_id(second) for _ in range(8))
        for seed, ids in [(1, first_ids), (2, second_ids)]:
            expected = list(range(8))
            random.Random(seed).shuffle(expected)
            assert ids == expected + expected[:1]
        open_queries.assert_called_once()

    def test_size_is_in_body(self):
        # Rally's search runner only sends the body (and results-per-page), not a top-level size
        params = track_module.KnnParamSource(_FakeTrack(), {"k": 100, "num-candidates": 300}).params()
        assert params["body"]["size"] == 100
        assert params["body"]["knn"]["k"] == 100
        assert "size" not in params


@pytest.mark.usefixtures("local_query_files")
class TestKnnRecallParamSource:
    def test_defaults(self):
        params = track_module.KnnRecallParamSource(_FakeTrack(), {"k": 100}).params()
        assert params["k"] == 100 and params["ground_truth_file"] == track_module.QUERIES_RECALL_FILENAME

    def test_rejects_k_above_ground_truth_size(self):
        with pytest.raises(ValueError, match="k <= 100"):
            track_module.KnnRecallParamSource(_FakeTrack(), {"k": 101})

    def test_rejects_missing_ground_truth_file(self):
        with pytest.raises(ValueError, match="not found"):
            track_module.KnnRecallParamSource(_FakeTrack(), {"ground-truth-file": "queries-recall-bogus.json.bz2"})


class _FakeOperation:
    def __init__(self, params):
        self.params = params


class _FakeTask:
    def __init__(self, params):
        self.operation = _FakeOperation(params)

    def __iter__(self):
        return iter([self])


class _FakeChallenge:
    def __init__(self, schedule):
        self.schedule = schedule


class _FakeScheduledTrack:
    def __init__(self, *operation_params):
        self.selected_challenge_or_default = _FakeChallenge([_FakeTask(p) for p in operation_params])


class _RecordingDownloader:
    def __init__(self):
        self.downloads = []

    def download(self, base_url, target_path, size_in_bytes=None):
        self.downloads.append((base_url, pathlib.Path(target_path).name, size_in_bytes))
        pathlib.Path(target_path).write_bytes(b"x" * size_in_bytes)


class TestQueriesDownloader:
    def test_required_files_follow_recall_operations(self):
        recall_1m = {"ground-truth-file": track_module.GROUND_TRUTH_FILES["1m"]}
        track = _FakeScheduledTrack({"k": 10}, recall_1m, recall_1m, {"ground-truth-file": "custom.json.bz2"})
        assert track_module.required_query_files(track) == [track_module.QUERIES_FILENAME, track_module.GROUND_TRUTH_FILES["1m"]]

    def test_every_ground_truth_file_is_hosted(self):
        assert set(track_module.GROUND_TRUTH_FILES.values()) <= set(track_module.HOSTED_FILE_SIZES)
        assert track_module.QUERIES_FILENAME in track_module.HOSTED_FILE_SIZES

    def test_downloads_missing_and_incomplete_files_only(self, tmp_path):
        queries_size = track_module.HOSTED_FILE_SIZES[track_module.QUERIES_FILENAME]
        (tmp_path / track_module.QUERIES_FILENAME).write_bytes(b"x" * queries_size)
        (tmp_path / "queries-recall-1m.json.bz2").write_bytes(b"partial")
        processor = track_module.QueriesDownloader(track_dir=str(tmp_path))
        processor.downloader = _RecordingDownloader()
        track = _FakeScheduledTrack({"ground-truth-file": "queries-recall-1m.json.bz2"})

        assert list(processor.on_prepare_track(track, data_root_dir=None)) == []
        assert processor.downloader.downloads == [
            (track_module.QUERIES_BASE_URL, "queries-recall-1m.json.bz2", track_module.HOSTED_FILE_SIZES["queries-recall-1m.json.bz2"])
        ]

        # a second preparation finds everything in place
        processor.downloader = _RecordingDownloader()
        processor.on_prepare_track(track, data_root_dir=None)
        assert processor.downloader.downloads == []

    def test_registered_before_default_preparator(self):
        loader = pytest.importorskip("esrally.track.loader")

        class Registry:
            def __init__(self):
                self.processors = []

            def register_track_processor(self, processor):
                self.processors.append(processor)

            def register_param_source(self, name, source):
                pass

            def register_runner(self, name, runner, async_runner=False):
                pass

        registry = Registry()
        track_module.register(registry)
        assert [type(p) for p in registry.processors] == [track_module.QueriesDownloader, loader.DefaultTrackPreparator]


@pytest.mark.parametrize("include_recall", [True, False])
def test_offline_archive_includes_scheduled_query_files(tmp_path, monkeypatch, include_recall):
    from esrally.utils import net

    packager = _load_packager()
    monkeypatch.setattr(packager, "__file__", str(tmp_path / "download.py"))
    monkeypatch.setenv("RALLY_HOME", str(tmp_path))
    track_path = pathlib.Path(".rally/benchmarks/tracks/default") / TRACK_DIR.name
    shutil.copytree(TRACK_DIR, tmp_path / track_path, ignore=shutil.ignore_patterns("*.bz2", "__pycache__"))

    # Keep the archive small while exercising Rally's real download and cache-size checks.
    with (tmp_path / track_path / "track.py").open("a") as plugin:
        plugin.write("\nHOSTED_FILE_SIZES = dict.fromkeys(HOSTED_FILE_SIZES, 1)\n")

    downloads = []

    def download_fixture(url, path, expected_size_in_bytes=None, progress_indicator=None):
        downloads.append(url.rsplit("/", 1)[1])
        pathlib.Path(path).write_bytes(b"x")

    monkeypatch.setattr(net, "download", download_fixture)
    params = {"dataset": "1m", "include_recall": include_recall}
    monkeypatch.setattr(sys, "argv", ["download.py", TRACK_DIR.name, "--track-params", json.dumps(params)])
    packager.main()

    corpus = "laion-1b-documents_base64-1m.json.zst"
    queries = {"queries.json.bz2"}
    if include_recall:
        queries.add("queries-recall-1m.json.bz2")
    assert sorted(downloads) == sorted(queries | {corpus})
    with tarfile.open(tmp_path / f"rally-track-data-{TRACK_DIR.name}.tar") as archive:
        for name in queries:
            assert archive.extractfile(str(track_path / name)).read() == b"x"
        assert archive.extractfile(f".rally/benchmarks/data/laion-1m/{corpus}").read() == b"x"


def _load_packager():
    spec = importlib.util.spec_from_file_location("download", TRACK_DIR.parent / "download.py")
    packager = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(packager)
    return packager


class TestOfflineFilesHook:
    MINIMAL_TRACK = {"version": 2, "schedule": []}

    def test_track_without_hook_is_not_loaded(self, tmp_path):
        track_dir = tmp_path / "track_without_hook"
        track_dir.mkdir()
        (track_dir / "track.py").write_text("raise RuntimeError('must not be loaded')\n")
        _load_packager().prepare_track_files(track_dir, self.MINIMAL_TRACK, {}, no_cache=False)

    def test_hook_runs_with_relative_imports(self, tmp_path):
        track_dir = tmp_path / "track_with_offline_hook"
        track_dir.mkdir()
        (track_dir / "helper.py").write_text("FILE_NAME = 'extra.txt'\n")
        (track_dir / "track.py").write_text(
            "import os\n"
            "from .helper import FILE_NAME\n\n\n"
            "def prepare_offline_files(track, downloader, force_download=False):\n"
            "    with open(os.path.join(os.path.dirname(__file__), FILE_NAME), 'w') as f:\n"
            "        f.write(f'{track.name} {force_download} {downloader.offline}')\n"
        )
        _load_packager().prepare_track_files(track_dir, self.MINIMAL_TRACK, {}, no_cache=True)
        assert (track_dir / "extra.txt").read_text() == "track_with_offline_hook True False"
