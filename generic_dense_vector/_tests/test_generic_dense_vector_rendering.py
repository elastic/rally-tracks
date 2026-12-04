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

import json
import pathlib

import jinja2
import pytest
from esrally.track import loader

TRACK_DIR = pathlib.Path(__file__).parents[1]

DEFAULT_SEARCH_OPS = [(100, 128), (100, 256), (100, 512), (10, 64), (10, 128), (10, 256), (10, 512)]

CUSTOM_DATASET = {
    "dataset_name": "my_dataset",
    "vector_dims": 128,
    "corpus_files": [{"source-file": "my_dataset_001.zst", "document-count": 10, "uncompressed-bytes": 100}],
}


def render_track(build_flavor=None, **params):
    rendered = loader.render_template_from_file(str(TRACK_DIR / "track.json"), params, build_flavor=build_flavor)
    return json.loads(rendered)


def render_operations(**params):
    return render_track(**params)["operations"]


def render_challenge(build_flavor=None, **params):
    return render_track(build_flavor=build_flavor, **params)["challenges"][0]


def render_mapping(build_flavor=None, **params):
    rendered = loader.render_template_from_file(str(TRACK_DIR / "index.json"), params, build_flavor=build_flavor)
    return json.loads(rendered)


class TestRenderedDataset:
    def test_default_dataset(self):
        track = render_track()
        corpus = track["corpora"][0]
        assert corpus["name"] == "arxiv-for-fanns-large"
        assert corpus["base-url"] == "https://rally-tracks.elastic.co/arxiv_for_fanns"
        assert len(corpus["documents"]) == 6
        assert corpus["documents"][0]["source-file"] == "arxiv_for_fanns_large_001.zst"
        assert track["indices"][0]["name"] == "arxiv-for-fanns"

    def test_default_dataset_dims_and_mapping(self):
        properties = render_mapping()["mappings"]["properties"]
        assert properties["emb"]["dims"] == 4096
        assert properties["docid"] == {"type": "keyword"}
        assert properties["main_categories"] == {"type": "keyword"}
        assert properties["update_date"] == {"type": "integer"}

    def test_default_queries_file(self):
        for op in render_operations():
            assert op["queries-file"] == "queries_emis.json.zst"
        parameters = render_challenge()["parameters"]
        assert parameters["queries_file"] == "queries_emis.json.zst"
        assert parameters["download_queries"] is True
        assert parameters["base_url"] == "https://rally-tracks.elastic.co/arxiv_for_fanns"

    def test_custom_dataset_has_no_arxiv_references(self):
        track = render_track(**CUSTOM_DATASET)
        assert "arxiv" not in json.dumps(track).lower()
        assert "arxiv" not in json.dumps(render_mapping(**CUSTOM_DATASET)).lower()

    def test_custom_dataset_corpus_and_urls(self):
        track = render_track(**CUSTOM_DATASET)
        corpus = track["corpora"][0]
        assert corpus["name"] == "my-dataset"
        assert corpus["base-url"] == "https://rally-tracks.elastic.co/my_dataset"
        assert corpus["documents"] == CUSTOM_DATASET["corpus_files"]
        assert track["indices"][0]["name"] == "my-dataset"
        parameters = track["challenges"][0]["parameters"]
        assert parameters["queries_file"] == "generated_queries_my_dataset.json.zst"
        assert parameters["download_queries"] is False
        assert parameters["base_url"] == "https://rally-tracks.elastic.co/my_dataset"

    def test_custom_dataset_mapping_has_only_vector_and_docid(self):
        mapping = render_mapping(**CUSTOM_DATASET)
        assert mapping["mappings"]["properties"]["emb"]["dims"] == 128
        assert set(mapping["mappings"]["properties"]) == {"emb", "docid"}

    def test_custom_dataset_requires_corpus_files_and_dims(self):
        with pytest.raises(jinja2.exceptions.UndefinedError, match="corpus_files and vector_dims are required"):
            render_track(dataset_name="my_dataset")

    def test_explicit_overrides_apply_to_default_dataset(self):
        track = render_track(queries_file="other.json.zst", base_url="https://example.test/data", corpora="my-corpus", index_name="my-index")
        assert track["corpora"][0]["name"] == "my-corpus"
        assert track["corpora"][0]["base-url"] == "https://example.test/data"
        assert track["indices"][0]["name"] == "my-index"
        assert track["challenges"][0]["parameters"]["queries_file"] == "other.json.zst"

    def test_custom_mapping_properties(self):
        mapping = render_mapping(**CUSTOM_DATASET, mapping_properties={"category": {"type": "keyword"}})
        assert mapping["mappings"]["properties"]["category"] == {"type": "keyword"}


class TestQueriesNotProvided:
    def _step(self, challenge, name):
        return next((s for s in challenge["schedule"] if s.get("name") == name), None)

    def test_default_dataset_has_queries_and_no_sampling(self):
        challenge = render_challenge()
        assert self._step(challenge, "sample-queries") is None
        recall = next(o for o in render_operations() if o["operation-type"] == "knn-recall")
        assert recall["compute-ground-truth"] is False

    def test_custom_dataset_samples_queries_after_ingest_and_before_search(self):
        challenge = render_challenge(**CUSTOM_DATASET)
        names = [s.get("name") for s in challenge["schedule"]]
        assert names.index("sample-queries") > names.index("wait-until-merges-finish-after-index")
        assert names.index("sample-queries") < names.index("knn-search-100-128")
        operation = self._step(challenge, "sample-queries")["operation"]
        assert operation["operation-type"] == "sample-queries"
        assert operation["index"] == "my-dataset"
        assert operation["queries-file"] == "generated_queries_my_dataset.json.zst"
        assert operation["count"] == 1000

    def test_sample_step_is_in_both_search_tag_groups(self):
        tags = self._step(render_challenge(**CUSTOM_DATASET), "sample-queries")["tags"]
        assert "search" in tags
        assert "search-after-force-merge" in tags

    def test_custom_query_count(self):
        step = self._step(render_challenge(**CUSTOM_DATASET, query_count=250), "sample-queries")
        assert step["operation"]["count"] == 250

    def test_all_operations_use_generated_queries_file_and_compute_ground_truth(self):
        for op in render_operations(**CUSTOM_DATASET):
            assert op["queries-file"] == "generated_queries_my_dataset.json.zst"
            if op["operation-type"] == "knn-recall":
                assert op["compute-ground-truth"] is True

    def test_provided_queries_file_disables_sampling_and_enables_download(self):
        params = {**CUSTOM_DATASET, "queries_file": "my_queries.json.zst"}
        challenge = render_challenge(**params)
        assert self._step(challenge, "sample-queries") is None
        assert challenge["parameters"]["queries_file"] == "my_queries.json.zst"
        assert challenge["parameters"]["download_queries"] is True
        recall = next(o for o in render_operations(**params) if o["operation-type"] == "knn-recall")
        assert recall["compute-ground-truth"] is False


class TestRenderedOperations:
    def _op(self, ops, name):
        return next(o for o in ops if o["name"] == name)

    def test_generates_one_search_and_one_recall_per_config(self):
        assert len(render_operations()) == len(DEFAULT_SEARCH_OPS) * 2

    def test_default_operation_names(self):
        names = {o["name"] for o in render_operations()}
        for k, nc in DEFAULT_SEARCH_OPS:
            assert f"knn-search-{k}-{nc}" in names
            assert f"knn-recall-{k}-{nc}" in names

    def test_search_operation_fields(self):
        op = self._op(render_operations(), "knn-search-100-256")
        assert op["operation-type"] == "search"
        assert op["k"] == 100
        assert op["num-candidates"] == 256
        assert op["oversample"] is None
        assert op["knn-options"] == {}
        assert op["request-timeout"] == 600

    def test_recall_operation_fields(self):
        op = self._op(render_operations(), "knn-recall-10-64")
        assert op["operation-type"] == "knn-recall"
        assert op["k"] == 10
        assert op["num-candidates"] == 64
        assert op["oversample"] is None
        assert op["similarity"] == "cosine"
        assert op["request-timeout"] == 600
        assert op["include-in-reporting"] is False

    def test_ground_truth_k_is_max_k_for_all_recall_ops(self):
        for op in render_operations():
            if op["operation-type"] == "knn-recall":
                assert op["ground-truth-k"] == 100

    def test_queries_file_custom_propagates_to_all_ops(self):
        for op in render_operations(queries_file="custom.json.zst"):
            assert op["queries-file"] == "custom.json.zst"

    def test_queries_file_matches_challenge_parameters(self):
        track = render_track(queries_file="custom.json.zst")
        for op in track["operations"]:
            assert op["queries-file"] == track["challenges"][0]["parameters"]["queries_file"]

    def test_oversample_propagates_to_both_types(self):
        ops = render_operations(oversample=1.5)
        assert self._op(ops, "knn-search-100-256")["oversample"] == 1.5
        assert self._op(ops, "knn-recall-100-256")["oversample"] == 1.5

    def test_custom_request_timeouts(self):
        ops = render_operations(search_request_timeout=300, recall_request_timeout=120)
        assert self._op(ops, "knn-search-100-256")["request-timeout"] == 300
        assert self._op(ops, "knn-recall-100-256")["request-timeout"] == 120

    def test_ingest_percentage_in_recall(self):
        assert self._op(render_operations(ingest_percentage=50), "knn-recall-100-256")["ingest-percentage"] == 50

    def test_similarity_in_recall_follows_mapping_similarity(self):
        assert self._op(render_operations(vector_similarity="dot_product"), "knn-recall-100-256")["similarity"] == "dot_product"


class TestSearchOpsByIndexType:
    def _names(self, **params):
        return [o["name"] for o in render_operations(**params) if o["operation-type"] == "search"]

    def test_hnsw_and_quantized_types_use_default_pairs(self):
        expected = [f"knn-search-{k}-{nc}" for k, nc in DEFAULT_SEARCH_OPS]
        for index_type in ["bbq_disk", "hnsw", "int8_hnsw", "int4_hnsw", "bbq_hnsw"]:
            assert self._names(vector_index_type=index_type) == expected

    def test_flat_types_default_to_k_only(self):
        for index_type in ["flat", "int8_flat", "int4_flat", "bbq_flat"]:
            ops = [o for o in render_operations(vector_index_type=index_type) if o["operation-type"] == "search"]
            assert [o["name"] for o in ops] == ["knn-search-100", "knn-search-10"]
            assert all(o["num-candidates"] is None for o in ops)

    def test_search_ops_list_applies_to_any_index_type(self):
        search_ops = [{"k": 5, "num_candidates": 20}]
        for index_type in ["bbq_disk", "flat"]:
            assert self._names(vector_index_type=index_type, search_ops=search_ops) == ["knn-search-5-20"]

    def test_search_ops_mapping_selects_by_index_type(self):
        search_ops = {
            "bbq_disk": [{"k": 10, "num_candidates": 50}],
            "int8_hnsw": [{"k": 10, "num_candidates": 100}],
            "default": [{"k": 10, "num_candidates": 200}],
        }
        assert self._names(vector_index_type="bbq_disk", search_ops=search_ops) == ["knn-search-10-50"]
        assert self._names(vector_index_type="int8_hnsw", search_ops=search_ops) == ["knn-search-10-100"]
        assert self._names(vector_index_type="hnsw", search_ops=search_ops) == ["knn-search-10-200"]

    def test_search_ops_mapping_without_match_falls_back_to_builtin(self):
        search_ops = {"bbq_disk": [{"k": 10, "num_candidates": 50}]}
        assert self._names(vector_index_type="flat", search_ops=search_ops) == ["knn-search-100", "knn-search-10"]

    def test_extra_search_options_reach_knn_options_and_names(self):
        search_ops = [{"k": 10, "num_candidates": 50, "visit_percentage": 1.5}]
        ops = render_operations(search_ops=search_ops)
        search_op = next(o for o in ops if o["operation-type"] == "search")
        recall_op = next(o for o in ops if o["operation-type"] == "knn-recall")
        assert search_op["name"] == "knn-search-10-50-visit_percentage-1.5"
        assert search_op["knn-options"] == {"visit_percentage": 1.5}
        assert recall_op["knn-options"] == {"visit_percentage": 1.5}
        assert "visit_percentage" not in search_op

    def test_per_config_oversample_overrides_global(self):
        search_ops = [{"k": 10, "num_candidates": 50, "oversample": 3.0}, {"k": 10, "num_candidates": 60}]
        ops = render_operations(search_ops=search_ops, oversample=1.5)
        by_name = {o["name"]: o for o in ops}
        assert by_name["knn-search-10-50-oversample-3.0"]["oversample"] == 3.0
        assert by_name["knn-search-10-60"]["oversample"] == 1.5

    def test_ground_truth_k_follows_configured_max_k(self):
        ops = render_operations(search_ops=[{"k": 20, "num_candidates": 40}, {"k": 5, "num_candidates": 40}])
        assert all(o["ground-truth-k"] == 20 for o in ops if o["operation-type"] == "knn-recall")

    def test_schedule_follows_configured_ops(self):
        challenge = render_challenge(search_ops=[{"k": 5, "num_candidates": 20}])
        names = [step.get("name") for step in challenge["schedule"]]
        assert "knn-search-5-20" in names
        assert "knn-recall-5-20-force-merge" in names
        assert "knn-search-100-256" not in names


class TestRenderedChallenge:
    def _schedule_names(self, challenge):
        return [step.get("name") for step in challenge["schedule"]]

    def test_all_search_steps_present(self):
        names = self._schedule_names(render_challenge())
        for k, nc in DEFAULT_SEARCH_OPS:
            assert f"knn-search-{k}-{nc}" in names
            assert f"knn-search-{k}-{nc}-multi-client" in names

    def test_all_pre_merge_recall_steps_present(self):
        names = self._schedule_names(render_challenge())
        for k, nc in DEFAULT_SEARCH_OPS:
            assert f"knn-recall-{k}-{nc}" in names

    def test_bulk_step_uses_corpus_and_ingest_percentage(self):
        step = next(s for s in render_challenge(ingest_percentage=25)["schedule"] if s.get("name") == "index-append")
        assert step["operation"]["corpora"] == "arxiv-for-fanns-large"
        assert step["operation"]["ingest-percentage"] == 25

    def test_bulk_step_uses_custom_dataset_corpus(self):
        step = next(s for s in render_challenge(**CUSTOM_DATASET)["schedule"] if s.get("name") == "index-append")
        assert step["operation"]["corpora"] == "my-dataset"

    def test_pre_merge_recall_tagged_search(self):
        step = next(s for s in render_challenge()["schedule"] if s.get("name") == "knn-recall-100-256")
        assert "search" in step["tags"]
        assert "search-after-force-merge" not in step["tags"]

    def test_steps_reference_named_operations(self):
        schedule = render_challenge()["schedule"]
        by_name = {s.get("name"): s for s in schedule}
        assert by_name["knn-recall-100-256"]["operation"] == "knn-recall-100-256"
        assert by_name["knn-search-100-256"]["operation"] == "knn-search-100-256"
        assert by_name["knn-search-100-256-multi-client"]["operation"] == "knn-search-100-256"
        assert by_name["knn-recall-100-256-force-merge"]["operation"] == "knn-recall-100-256"

    def test_default_includes_force_merge_and_post_merge_steps(self):
        names = self._schedule_names(render_challenge())
        for k, nc in DEFAULT_SEARCH_OPS:
            assert f"knn-search-{k}-{nc}-force-merge" in names
            assert f"knn-search-{k}-{nc}-multi-client-force-merge" in names
            assert f"knn-recall-{k}-{nc}-force-merge" in names

    def test_post_merge_recall_tagged_search_after_force_merge(self):
        step = next(s for s in render_challenge()["schedule"] if s.get("name") == "knn-recall-100-256-force-merge")
        assert "search-after-force-merge" in step["tags"]

    def test_serverless_skips_force_merge_phase(self):
        names = self._schedule_names(render_challenge(build_flavor="serverless"))
        assert "knn-search-100-256" in names
        assert "knn-recall-100-256" in names
        assert "knn-search-100-256-force-merge" not in names
        assert "knn-recall-100-256-force-merge" not in names

    def test_explicit_include_force_merge_overrides_serverless(self):
        names = self._schedule_names(render_challenge(build_flavor="serverless", include_force_merge=True))
        assert "knn-search-100-256-force-merge" in names
        assert "knn-recall-100-256-force-merge" in names

    def test_post_ingest_sleep_absent_by_default(self):
        assert "post-ingest-sleep-after-index" not in self._schedule_names(render_challenge())

    def test_post_ingest_sleep_present_when_enabled(self):
        challenge = render_challenge(post_ingest_sleep=True)
        sleep_step = next(s for s in challenge["schedule"] if s.get("name") == "post-ingest-sleep-after-index")
        assert sleep_step["operation"]["duration"] == 30
        assert "post-ingest-sleep" in self._schedule_names(challenge)

    def test_post_ingest_sleep_custom_duration(self):
        challenge = render_challenge(post_ingest_sleep=True, post_ingest_sleep_duration=60)
        sleep_step = next(s for s in challenge["schedule"] if s.get("name") == "post-ingest-sleep-after-index")
        assert sleep_step["operation"]["duration"] == 60

    def test_custom_bulk_params(self):
        challenge = render_challenge(bulk_size=200, bulk_indexing_clients=8, bulk_warmup=10)
        index_step = next(s for s in challenge["schedule"] if s.get("name") == "index-append")
        assert index_step["operation"]["bulk-size"] == 200
        assert index_step["clients"] == 8
        assert index_step["warmup-time-period"] == 10

    def test_custom_search_clients(self):
        multi_step = next(s for s in render_challenge(search_clients=4)["schedule"] if s.get("name") == "knn-search-100-256-multi-client")
        assert multi_step["clients"] == 4

    def test_wait_steps_have_retry_config(self):
        wait_step = next(s for s in render_challenge()["schedule"] if s.get("name") == "wait-until-merges-finish-after-index")
        op = wait_step["operation"]
        assert op["retries"] == 1440
        assert op["retry-on-error"] is True
        assert op["retry-wait-period"] == 30

    def test_wait_after_force_merge_in_reporting(self):
        wait_step = next(s for s in render_challenge()["schedule"] if s.get("name") == "wait-until-merges-finish")
        assert wait_step["operation"]["include-in-reporting"] is True


class TestRenderedMapping:
    def _emb(self, mapping):
        return mapping["mappings"]["properties"]["emb"]

    def _index_settings(self, mapping):
        return mapping["settings"]["index"]

    def test_defaults(self):
        emb = self._emb(render_mapping())
        assert emb["index_options"] == {"type": "bbq_disk"}
        assert emb["similarity"] == "cosine"
        assert "element_type" not in emb

    @pytest.mark.parametrize("index_type", ["bbq_disk", "bbq_hnsw", "bbq_flat", "hnsw", "int8_hnsw", "int4_hnsw", "flat", "int8_flat"])
    def test_index_type(self, index_type):
        assert self._emb(render_mapping(vector_index_type=index_type))["index_options"]["type"] == index_type

    def test_custom_similarity(self):
        assert self._emb(render_mapping(vector_similarity="dot_product"))["similarity"] == "dot_product"

    def test_element_type_when_set(self):
        assert self._emb(render_mapping(vector_index_element_type="bfloat16"))["element_type"] == "bfloat16"

    def test_on_disk_rescore_absent_by_default(self):
        assert "on_disk_rescore" not in self._emb(render_mapping())["index_options"]

    def test_on_disk_rescore_when_set(self):
        assert self._emb(render_mapping(vector_index_on_disk_rescore=False))["index_options"]["on_disk_rescore"] is False

    def test_hnsw_tuning_params(self):
        options = self._emb(render_mapping(vector_index_type="hnsw", hnsw_m=16, hnsw_ef_construction=200, bits=4))["index_options"]
        assert options["m"] == 16
        assert options["ef_construction"] == 200
        assert options["bits"] == 4

    def test_vector_index_options_passthrough(self):
        options = self._emb(render_mapping(vector_index_type="bbq_disk", vector_index_options={"cluster_size": 512}))["index_options"]
        assert options == {"type": "bbq_disk", "cluster_size": 512}

    def test_experimental_features_enabled_by_default(self):
        assert self._index_settings(render_mapping()).get("dense_vector.experimental_features") is True

    def test_experimental_features_can_be_disabled(self):
        assert "dense_vector.experimental_features" not in self._index_settings(render_mapping(enable_experimental_features=False))

    def test_default_shard_settings(self):
        settings = self._index_settings(render_mapping())
        assert settings["number_of_shards"] == 1
        assert settings["number_of_replicas"] == 0

    def test_serverless_omits_shard_settings(self):
        settings = self._index_settings(render_mapping(build_flavor="serverless"))
        assert "number_of_shards" not in settings
        assert "number_of_replicas" not in settings

    def test_index_mode_absent_by_default(self):
        assert "mode" not in self._index_settings(render_mapping())

    def test_index_mode_when_set(self):
        assert self._index_settings(render_mapping(index_mode="logsdb"))["mode"] == "logsdb"
