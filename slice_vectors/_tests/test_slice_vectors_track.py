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

import jinja2
import pytest

TRACK_DIR = pathlib.Path(__file__).parents[1]

_spec = importlib.util.spec_from_file_location("slice_vectors_track", TRACK_DIR / "track.py")
track_module = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(track_module)

DISTRIBUTIONS = track_module.DISTRIBUTIONS


def _render(subdir, template, **params):
    env = jinja2.Environment(loader=jinja2.FileSystemLoader(str(TRACK_DIR / subdir)))
    return env.get_template(template).render(**params)


def render_operations(**params):
    return json.loads(f"[{_render('operations', 'default.json', **params)}]")


def render_challenge(**params):
    return json.loads(_render("challenges", "default.json", **params))


def render_index(**params):
    return json.loads(_render(".", "index.json", **params))


def layout(**params):
    """Build a SliceLayout from the hyphenated parameter names that Rally hands to a param source."""
    return track_module.SliceLayout({key.replace("_", "-"): value for key, value in params.items()})


@pytest.mark.parametrize("distribution", DISTRIBUTIONS)
class TestSliceLayout:
    def test_sizes_add_up_to_total_docs(self, distribution):
        slices = layout(total_docs=100_000, num_slices=300, slice_distribution=distribution)
        assert len(slices.sizes) == 300
        assert int(slices.sizes.sum()) == 100_000
        assert int(slices.ends[-1]) == 100_000

    def test_every_slice_gets_the_minimum(self, distribution):
        slices = layout(total_docs=100_000, num_slices=300, slice_distribution=distribution, slice_min_docs=5)
        assert int(slices.sizes.min()) >= 5

    def test_same_seed_gives_same_layout(self, distribution):
        params = {"total_docs": 50_000, "num_slices": 200, "slice_distribution": distribution}
        assert layout(**params).sizes.tolist() == layout(**params).sizes.tolist()

    def test_documents_map_to_contiguous_slices(self, distribution):
        slices = layout(total_docs=10_000, num_slices=50, slice_distribution=distribution)
        assert int(slices.slice_index([0])[0]) == 0
        assert int(slices.slice_index([9_999])[0]) == 49
        # the last document of a slice and the first of the next belong to neighbouring slices
        boundary = int(slices.ends[0])
        assert int(slices.slice_index([boundary - 1])[0]) == 0
        assert int(slices.slice_index([boundary])[0]) == 1


class TestSliceLayoutShapes:
    @pytest.mark.parametrize(("total_docs", "expected_sizes"), [(400, [2] * 200), (399, [1] + [2] * 199)])
    def test_uniform_slice_sizes_differ_by_at_most_one(self, total_docs, expected_sizes):
        slices = layout(total_docs=total_docs, num_slices=200, slice_distribution="uniform")
        assert sorted(slices.sizes.tolist()) == expected_sizes

    def test_smaller_pareto_alpha_gives_a_heavier_tail(self):
        params = {"total_docs": 2_000_000, "num_slices": 1_000, "slice_distribution": "pareto"}
        heavy = layout(slice_pareto_alpha=1.1, **params).sizes
        light = layout(slice_pareto_alpha=5.0, **params).sizes
        assert heavy.max() / heavy.sum() > light.max() / light.sum()

    @pytest.mark.parametrize("num_slices", [3, 7, 15, 100, 1_001])
    def test_size_bands_partition_the_slices(self, num_slices):
        slices = layout(total_docs=num_slices * 10, num_slices=num_slices)
        bands = [set(slices.band_indices(band).tolist()) for band in track_module.SIZE_BANDS]
        assert all(bands)
        assert sum(len(band) for band in bands) == num_slices, "a slice is in two bands, or in none"
        assert set().union(*bands) == set(range(num_slices))

    @pytest.mark.parametrize("num_slices", [1, 2])
    def test_too_few_slices_to_fill_all_size_bands_are_rejected(self, num_slices):
        with pytest.raises(ValueError, match="num-slices must be at least 3"):
            layout(total_docs=100, num_slices=num_slices)

    def test_slice_names_sort_in_slice_order(self):
        slices = layout(total_docs=1_000, num_slices=20, slice_prefix="tenant-")
        names = slices.names(range(20))
        assert names[0] == "tenant-00000000"
        assert names == sorted(names)

    def test_unknown_distribution_is_rejected(self):
        with pytest.raises(ValueError, match="slice-distribution must be one of"):
            layout(slice_distribution="gaussian")

    @pytest.mark.parametrize("distribution", DISTRIBUTIONS)
    def test_minimum_holds_when_the_distribution_is_skewed_and_the_total_is_tight(self, distribution):
        slices = layout(total_docs=100, num_slices=50, slice_distribution=distribution, slice_min_docs=2)
        assert int(slices.sizes.min()) >= 2
        assert int(slices.sizes.sum()) == 100

    @pytest.mark.parametrize(
        "params",
        [{"slice_min_docs": 0}, {"slice_sigma": 0}, {"slice_distribution": "pareto", "slice_pareto_alpha": 0}],
    )
    def test_non_positive_shape_parameters_are_rejected(self, params):
        with pytest.raises(ValueError):
            layout(**params)

    def test_too_few_documents_for_the_minimum_is_rejected(self):
        with pytest.raises(ValueError, match="too small"):
            layout(total_docs=100, num_slices=50, slice_min_docs=5)


@pytest.mark.parametrize("distribution", DISTRIBUTIONS)
@pytest.mark.parametrize("smoke_test", [False, True])
class TestRenderedTrack:
    def test_operations_pass_the_distribution_to_the_param_sources(self, distribution, smoke_test):
        operations = render_operations(slice_distribution=distribution, smoke_test=smoke_test)
        sliced = [op for op in operations if "slice-distribution" in op]
        assert sliced, "no operation carries the slice layout parameters"
        for op in sliced:
            assert op["slice-distribution"] == distribution
            assert "slice-pareto-alpha" in op
            assert op["total-docs"] == (20_000 if smoke_test else 2_000_000)
            assert op["num-slices"] == (200 if smoke_test else 1_000)

    def test_challenge_only_uses_operations_that_exist(self, distribution, smoke_test):
        params = {"slice_distribution": distribution, "smoke_test": smoke_test}
        names = {op["name"] for op in render_operations(**params)}
        schedule = render_challenge(**params)["schedule"]
        assert schedule
        for step in schedule:
            operation = step["operation"]
            if isinstance(operation, str):
                assert operation in names
            else:
                assert "operation-type" in operation


def test_rescore_oversample_keeps_its_fraction():
    operations = render_operations(rescore_oversample=1.5)
    assert {op["rescore-oversample"] for op in operations if "rescore-oversample" in op} == {1.5}


def test_index_body_renders_for_a_vector_index_type():
    body = render_index(vector_index_type="bbq_disk")
    assert body["settings"]["index.slice.enabled"] is True
    assert body["mappings"]["properties"]["emb"]["index_options"]["type"] == "bbq_disk"
