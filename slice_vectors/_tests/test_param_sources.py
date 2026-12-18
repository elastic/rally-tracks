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
import pathlib

import pytest

TRACK_DIR = pathlib.Path(__file__).parents[1]

_spec = importlib.util.spec_from_file_location("slice_vectors_track", TRACK_DIR / "track.py")
track_module = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(track_module)


# Minimal stand-in for Rally's Track object: no real Rally track is loaded in unit tests,
# and both param sources only read ``track.indices[0].name`` as the default index name.
class _StubIndex:
    def __init__(self, name):
        self.name = name


class _StubTrack:
    def __init__(self, index_name="slice-vectors"):
        self.indices = [_StubIndex(index_name)]


def _base_params(overrides=None):
    params = {
        "total-docs": 1_000,
        "num-slices": 20,
        "bulk-size": 100,
        "dims": 4,
        "vocab-size": 50,
        "words-per-doc": 5,
        "seed": 42,
    }
    if overrides:
        params.update(overrides)
    return params


def _drain_bulk_partitions(source, total_partitions):
    """Collect every (action_name, action_meta, doc) across all client partitions."""
    records = []
    for partition_index in range(total_partitions):
        part = source.partition(partition_index, total_partitions)
        while True:
            try:
                batch = part.params()
            except StopIteration:
                break
            body = batch["body"]
            assert batch["action-metadata-present"] is True
            assert len(body) == 2 * batch["bulk-size"]
            for i in range(0, len(body), 2):
                action_line = body[i]
                assert len(action_line) == 1
                action_name, action_meta = next(iter(action_line.items()))
                records.append((action_name, action_meta, body[i + 1]))
    return records


class TestSliceBulkParamSource:
    def test_sequential_order_follows_layout_and_emits_every_doc_once(self):
        params = _base_params({"ingest-order": "sequential"})
        layout = track_module.SliceLayout(params)
        source = track_module.SliceBulkParamSource(_StubTrack(), params)
        assert source.infinite is False

        records = _drain_bulk_partitions(source, total_partitions=3)
        doc_ids = [int(meta["_id"]) for _, meta, _ in records]
        slices = [meta["_slice"] for _, meta, _ in records]

        assert doc_ids == list(range(params["total-docs"]))
        assert slices == sorted(slices)
        assert slices == layout.names(layout.slice_index(doc_ids))

    def test_interleaved_order_is_a_bijection_matching_layout(self):
        params = _base_params({"ingest-order": "interleaved"})
        layout = track_module.SliceLayout(params)
        source = track_module.SliceBulkParamSource(_StubTrack(), params)

        records = _drain_bulk_partitions(source, total_partitions=3)
        doc_ids = [int(meta["_id"]) for _, meta, _ in records]
        slices = [meta["_slice"] for _, meta, _ in records]

        assert len(doc_ids) == params["total-docs"]
        assert set(doc_ids) == set(range(params["total-docs"]))
        assert doc_ids != list(range(params["total-docs"]))
        assert slices != sorted(slices)
        assert slices == layout.names(layout.slice_index(doc_ids))

    @pytest.mark.parametrize("auto_ids", [True, False])
    def test_auto_ids_and_slice_metadata_on_bulk_action_lines(self, auto_ids):
        params = _base_params({"total-docs": 200, "bulk-size": 100, "auto-ids": auto_ids})
        layout = track_module.SliceLayout(params)
        valid_slices = set(layout.names(range(params["num-slices"])))
        source = track_module.SliceBulkParamSource(_StubTrack("my-vectors"), params)

        records = _drain_bulk_partitions(source, total_partitions=2)
        assert len(records) == params["total-docs"]

        for action_name, meta, _ in records:
            assert meta["_index"] == "my-vectors"
            assert meta["_slice"] in valid_slices
            if auto_ids:
                assert action_name == "create"
                assert "_id" not in meta
            else:
                assert action_name == "index"
                assert "_id" in meta

    @pytest.mark.parametrize(
        ("invalid", "match"),
        [
            ({"ingest-order": "bogus"}, "ingest-order"),
            ({"bulk-size": 0}, "bulk-size"),
        ],
    )
    def test_invalid_params_raise_value_error(self, invalid, match):
        with pytest.raises(ValueError, match=match):
            track_module.SliceBulkParamSource(_StubTrack(), _base_params(invalid))


class TestSliceSearchParamSource:
    @pytest.mark.parametrize("band", ["small", "medium", "large"])
    def test_size_band_only_returns_slices_from_that_band(self, band):
        params = _base_params({"num-slices": 40, "size-band": band})
        layout = track_module.SliceLayout(params)
        expected_slices = set(layout.names(layout.band_indices(band)))
        source = track_module.SliceSearchParamSource(_StubTrack(), params)
        part = source.partition(0, 1)

        drawn = set()
        for _ in range(200):
            req = part.params()
            slice_name = req["request-params"]["_slice"]
            assert slice_name in expected_slices
            drawn.add(slice_name)

        assert len(drawn) > 1

    def test_by_size_selection_favours_large_slices(self):
        base = _base_params(
            {
                "total-docs": 10_000,
                "num-slices": 100,
                "slice-distribution": "lognormal",
                "slice-sigma": 2.0,
            }
        )
        layout = track_module.SliceLayout(base)
        large_slices = set(layout.names(layout.band_indices("large")))
        small_slices = set(layout.names(layout.band_indices("small")))

        by_size = track_module.SliceSearchParamSource(_StubTrack(), {**base, "slice-selection": "by-size"}).partition(0, 1)
        uniform = track_module.SliceSearchParamSource(_StubTrack(), {**base, "slice-selection": "uniform"}).partition(0, 1)

        draws = 1_000
        by_size_draws = [by_size.params()["request-params"]["_slice"] for _ in range(draws)]
        uniform_draws = [uniform.params()["request-params"]["_slice"] for _ in range(draws)]

        by_size_large = sum(s in large_slices for s in by_size_draws)
        by_size_small = sum(s in small_slices for s in by_size_draws)
        uniform_large = sum(s in large_slices for s in uniform_draws)

        assert by_size_large > by_size_small
        assert by_size_large > uniform_large

    def test_request_params_names_a_single_slice(self):
        params = _base_params()
        layout = track_module.SliceLayout(params)
        all_slices = set(layout.names(range(params["num-slices"])))
        source = track_module.SliceSearchParamSource(_StubTrack("my-vectors"), params)
        assert source.infinite is True

        part = source.partition(0, 2)
        for _ in range(50):
            req = part.params()
            assert req["index"] == "my-vectors"
            assert set(req["request-params"].keys()) == {"_slice"}
            slice_name = req["request-params"]["_slice"]
            assert isinstance(slice_name, str)
            assert slice_name in all_slices

    def test_rescore_oversample_appears_when_set_and_is_absent_when_disabled(self):
        with_rescore = track_module.SliceSearchParamSource(_StubTrack(), _base_params({"rescore-oversample": 1.5})).partition(0, 1)
        without_rescore = track_module.SliceSearchParamSource(_StubTrack(), _base_params({"rescore-oversample": -1})).partition(0, 1)

        assert with_rescore.params()["body"]["knn"]["rescore_vector"] == {"oversample": 1.5}
        assert "rescore_vector" not in without_rescore.params()["body"]["knn"]

    @pytest.mark.parametrize(
        ("invalid", "match"),
        [
            ({"size-band": "huge"}, "size-band"),
            ({"slice-selection": "bogus"}, "slice-selection"),
            ({"query-type": "bogus"}, "query-type"),
            ({"filter": "bogus"}, "filter"),
        ],
    )
    def test_invalid_params_raise_value_error(self, invalid, match):
        with pytest.raises(ValueError, match=match):
            track_module.SliceSearchParamSource(_StubTrack(), _base_params(invalid))
