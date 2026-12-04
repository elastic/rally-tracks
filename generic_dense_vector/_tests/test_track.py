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

import importlib
import json
import pathlib
import sys
import types

import pytest
import zstandard

TRACK_DIR = pathlib.Path(__file__).parents[1]

# track.py uses relative imports, so load it as part of a uniquely named package to avoid
# clashing with other tracks' track.py modules when the whole repo's tests are collected together.
_PACKAGE_NAME = "generic_dense_vector_under_test"
_package = types.ModuleType(_PACKAGE_NAME)
_package.__path__ = [str(TRACK_DIR)]
sys.modules[_PACKAGE_NAME] = _package
track_module = importlib.import_module(f"{_PACKAGE_NAME}.track")


def write_queries(path, queries):
    with zstandard.open(path, "wt") as f:
        for query in queries:
            f.write(json.dumps(query) + "\n")
    return str(path)


def fake_track(index_name="test-index"):
    return types.SimpleNamespace(indices=[types.SimpleNamespace(name=index_name)])


class FakeClient:
    """Answers kNN searches with `knn_ids` and exact (script_score) searches with `exact_ids`."""

    def __init__(self, knn_ids, exact_ids=None):
        self.knn_ids = knn_ids
        self.exact_ids = exact_ids or []
        self.knn_bodies = []
        self.exact_bodies = []

    def options(self, **kwargs):
        return self

    async def search(self, body, index, request_cache=None, size=None):
        if "knn" in body:
            self.knn_bodies.append(body)
            ids = self.knn_ids
        else:
            self.exact_bodies.append(body)
            ids = self.exact_ids[: body["size"]]
        return {"hits": {"hits": [{"fields": {"docid": [doc_id]}} for doc_id in ids]}}


def recall_params(queries_path, **overrides):
    params = {
        "index": "test-index",
        "cache": False,
        "k": 2,
        "num_candidates": 10,
        "oversample": None,
        "knn_options": None,
        "similarity": "cosine",
        "request-timeout": 600,
        "queries_path": queries_path,
        "ingest_percentage": 100,
        "ground_truth_k": 2,
    }
    params.update(overrides)
    return params


class TestKnnSearchParamSource:
    def _source(self, tmp_path, queries, **op_params):
        queries_path = write_queries(tmp_path / "queries.json.zst", queries)
        params = {"queries-file": queries_path, "k": 5, "num-candidates": 20}
        params.update(op_params)
        return track_module.KnnSearchParamSource(fake_track(), params)

    def test_builds_knn_clause(self, tmp_path):
        source = self._source(tmp_path, [{"emb": [1.0, 2.0], "filter": {"term": {"a": "b"}}}])
        body = source.params()["body"]
        assert body["knn"] == {
            "field": "emb",
            "query_vector": [1.0, 2.0],
            "k": 5,
            "num_candidates": 20,
            "filter": {"term": {"a": "b"}},
        }

    def test_filter_is_optional(self, tmp_path):
        source = self._source(tmp_path, [{"emb": [1.0]}])
        assert "filter" not in source.params()["body"]["knn"]

    def test_num_candidates_is_optional(self, tmp_path):
        source = self._source(tmp_path, [{"emb": [1.0]}], **{"num-candidates": None})
        assert "num_candidates" not in source.params()["body"]["knn"]

    def test_oversample_and_extra_options(self, tmp_path):
        source = self._source(tmp_path, [{"emb": [1.0]}], oversample=2.0, **{"knn-options": {"visit_percentage": 1.5}})
        knn = source.params()["body"]["knn"]
        assert knn["rescore_vector"] == {"oversample": 2.0}
        assert knn["visit_percentage"] == 1.5

    def test_cycles_through_queries(self, tmp_path):
        source = self._source(tmp_path, [{"emb": [1.0]}, {"emb": [2.0]}])
        vectors = [source.params()["body"]["knn"]["query_vector"] for _ in range(3)]
        assert vectors == [[1.0], [2.0], [1.0]]

    def test_empty_queries_file_raises_when_first_used(self, tmp_path):
        source = self._source(tmp_path, [])
        with pytest.raises(ValueError, match="No queries loaded"):
            source.params()

    def test_queries_are_loaded_lazily(self, tmp_path):
        queries_path = tmp_path / "later.json.zst"
        source = track_module.KnnSearchParamSource(fake_track(), {"queries-file": str(queries_path), "k": 5})
        write_queries(queries_path, [{"emb": [3.0]}])
        assert source.params()["body"]["knn"]["query_vector"] == [3.0]


class TestKnnRecallParamSource:
    def test_params_pass_through_operation_settings(self, tmp_path):
        source = track_module.KnnRecallParamSource(
            fake_track(),
            {
                "queries-file": str(tmp_path / "q.zst"),
                "k": 10,
                "num-candidates": None,
                "ground-truth-k": 100,
                "similarity": "dot_product",
                "knn-options": {"visit_percentage": 1.5},
                "ingest-percentage": 50,
                "compute-ground-truth": True,
            },
        )
        params = source.params()
        assert params["k"] == 10
        assert params["num_candidates"] is None
        assert params["ground_truth_k"] == 100
        assert params["similarity"] == "dot_product"
        assert params["knn_options"] == {"visit_percentage": 1.5}
        assert params["ingest_percentage"] == 50
        assert params["compute_ground_truth"] is True
        assert params["index"] == "test-index"


@pytest.mark.asyncio
class TestKnnRecallRunner:
    async def test_uses_precomputed_ids_at_full_ingest(self, tmp_path):
        path = write_queries(tmp_path / "q.zst", [{"emb": [1.0], "ids": [1, 2, 3]}])
        client = FakeClient(knn_ids=["1", "9"])
        result = await track_module.KnnRecallRunner()(client, recall_params(path))
        assert result["avg_recall"] == 0.5
        assert client.exact_bodies == []

    async def test_computes_exact_ground_truth_below_full_ingest(self, tmp_path):
        path = write_queries(tmp_path / "q.zst", [{"emb": [1.0], "ids": [1, 2]}])
        client = FakeClient(knn_ids=["7", "8"], exact_ids=["7", "9"])
        result = await track_module.KnnRecallRunner()(client, recall_params(path, ingest_percentage=50))
        assert result["avg_recall"] == 0.5
        assert len(client.exact_bodies) == 1

    async def test_computes_exact_ground_truth_when_flagged(self, tmp_path):
        path = write_queries(tmp_path / "q.zst", [{"emb": [1.0], "ids": [1, 2]}])
        client = FakeClient(knn_ids=["7", "8"], exact_ids=["7", "8"])
        result = await track_module.KnnRecallRunner()(client, recall_params(path, compute_ground_truth=True))
        assert result["avg_recall"] == 1.0
        assert len(client.exact_bodies) == 1

    async def test_exact_ground_truth_is_cached_across_runs_and_sliced_by_k(self, tmp_path):
        path = write_queries(tmp_path / "q.zst", [{"emb": [1.0]}, {"emb": [2.0]}])
        client = FakeClient(knn_ids=["a", "b", "c"], exact_ids=["a", "b", "c", "d"])
        runner = track_module.KnnRecallRunner()

        large = await runner(client, recall_params(path, k=4, ground_truth_k=4, ingest_percentage=50))
        small = await runner(client, recall_params(path, k=2, ground_truth_k=4, ingest_percentage=50))

        assert len(client.exact_bodies) == 2
        assert large["avg_recall"] == 0.75
        assert small["avg_recall"] == 1.0

    async def test_exact_ground_truth_without_filter_matches_all(self, tmp_path):
        path = write_queries(tmp_path / "q.zst", [{"emb": [1.0]}])
        client = FakeClient(knn_ids=["a"], exact_ids=["a"])
        await track_module.KnnRecallRunner()(client, recall_params(path, compute_ground_truth=True))
        assert client.exact_bodies[0]["query"]["script_score"]["query"] == {"match_all": {}}

    async def test_exact_ground_truth_uses_filter_and_similarity(self, tmp_path):
        filter_clause = {"term": {"a": "b"}}
        path = write_queries(tmp_path / "q.zst", [{"emb": [1.0], "filter": filter_clause}])
        client = FakeClient(knn_ids=["a"], exact_ids=["a"])
        await track_module.KnnRecallRunner()(client, recall_params(path, ingest_percentage=10, similarity="l2_norm"))
        script_score = client.exact_bodies[0]["query"]["script_score"]
        assert script_score["query"] == filter_clause
        assert "l2norm" in script_score["script"]["source"]

    async def test_unsupported_similarity_raises(self, tmp_path):
        path = write_queries(tmp_path / "q.zst", [{"emb": [1.0]}])
        client = FakeClient(knn_ids=["a"])
        with pytest.raises(ValueError, match="Unsupported similarity"):
            await track_module.KnnRecallRunner()(client, recall_params(path, similarity="nope"))

    async def test_knn_clause_includes_num_candidates_and_options(self, tmp_path):
        path = write_queries(tmp_path / "q.zst", [{"emb": [1.0], "ids": [1]}])
        client = FakeClient(knn_ids=["1"])
        await track_module.KnnRecallRunner()(
            client, recall_params(path, k=1, ground_truth_k=1, knn_options={"visit_percentage": 1.5}, oversample=2.0)
        )
        knn = client.knn_bodies[0]["knn"]
        assert knn["num_candidates"] == 10
        assert knn["visit_percentage"] == 1.5
        assert knn["rescore_vector"] == {"oversample": 2.0}

    async def test_missing_queries_file_raises(self, tmp_path):
        client = FakeClient(knn_ids=[])
        with pytest.raises(FileNotFoundError):
            await track_module.KnnRecallRunner()(client, recall_params(str(tmp_path / "missing.zst")))


class SamplingClient:
    def __init__(self, vectors):
        self.vectors = vectors
        self.bodies = []

    async def search(self, index, body):
        self.bodies.append((index, body))
        return {"hits": {"hits": [{"_source": {"emb": vector}} for vector in self.vectors[: body["size"]]]}}


@pytest.mark.asyncio
class TestSampleQueriesRunner:
    async def test_writes_sampled_vectors_as_queries(self, tmp_path):
        path = tmp_path / "generated.json.zst"
        client = SamplingClient([[1.0, 2.0], [3.0, 4.0], [5.0, 6.0]])
        result = await track_module.SampleQueriesRunner()(client, {"index": "test-index", "queries-file": str(path), "count": 2})
        assert track_module._load_queries(path) == [{"emb": [1.0, 2.0]}, {"emb": [3.0, 4.0]}]
        assert result == {"weight": 2, "unit": "queries"}
        index, body = client.bodies[0]
        assert index == "test-index"
        assert body["size"] == 2
        assert body["_source"] == ["emb"]

    async def test_sampling_is_seeded(self, tmp_path):
        client = SamplingClient([[1.0]])
        params = {"index": "test-index", "queries-file": str(tmp_path / "q.zst"), "count": 1}
        await track_module.SampleQueriesRunner()(client, params)
        await track_module.SampleQueriesRunner()(client, {**params, "seed": 7})
        seeds = [body["query"]["function_score"]["random_score"]["seed"] for _, body in client.bodies]
        assert seeds == [42, 7]

    async def test_empty_index_raises(self, tmp_path):
        client = SamplingClient([])
        with pytest.raises(ValueError, match="has no documents"):
            await track_module.SampleQueriesRunner()(client, {"index": "test-index", "queries-file": str(tmp_path / "q.zst"), "count": 5})
