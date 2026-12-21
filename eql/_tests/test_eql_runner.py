# Licensed to Elasticsearch B.V. under one or more contributor
# license agreements. See the NOTICE file distributed with
# this work for additional information regarding copyright
# ownership. Elasticsearch B.V. licenses this file to you under
# the Apache License, Version 2.0 (the "License"); you may
# not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
# http://www.apache.org/licenses/LICENSE-2.0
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

_TRACK_PY = pathlib.Path(__file__).parents[1] / "track.py"
_spec = importlib.util.spec_from_file_location("eql_track", _TRACK_PY)
track_module = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(track_module)


class FakeEql:
    def __init__(self, calls):
        self._calls = calls

    async def search(self, **kwargs):
        self._calls.append(("search", kwargs))


class FakeEs:
    def __init__(self):
        self.calls = []
        self.eql = FakeEql(self.calls)

    def return_raw_response(self):
        self.calls.append(("raw-response", None))


class TestEqlRunner:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("extra_params", [{}, {"raw-response": False}, {"cluster": ""}])
    async def test_parses_the_response_by_default(self, extra_params):
        es = FakeEs()
        await track_module.eql(es, {"index": "endgame-4.28*", "body": {"query": "any where true"}, "request-timeout": 3600} | extra_params)
        assert es.calls == [("search", {"index": "endgame-4.28*", "body": {"query": "any where true"}, "request_timeout": 3600})]

    @pytest.mark.asyncio
    async def test_raw_response_before_the_search(self):
        es = FakeEs()
        await track_module.eql(es, {"index": "endgame-4.28*", "body": {"query": "any where true"}, "raw-response": True})
        assert es.calls == [
            ("raw-response", None),
            ("search", {"index": "endgame-4.28*", "body": {"query": "any where true"}, "request_timeout": None}),
        ]

    @pytest.mark.asyncio
    async def test_cluster_prefixes_the_index(self):
        es = FakeEs()
        await track_module.eql(es, {"cluster": "remote", "index": "endgame-4.28*", "body": {"query": "any where true"}})
        assert es.calls == [("search", {"index": "remote:endgame-4.28*", "body": {"query": "any where true"}, "request_timeout": None})]
