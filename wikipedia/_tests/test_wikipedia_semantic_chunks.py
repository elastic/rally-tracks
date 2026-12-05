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
import json
import pathlib
import re
import types

import jinja2
import pytest

WIKIPEDIA_DIR = pathlib.Path(__file__).parents[1]

# Unique module name: other tracks' track.py modules are collected in the same run.
_spec = importlib.util.spec_from_file_location("wikipedia_semantic_track", WIKIPEDIA_DIR / "track.py")
track_module = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(track_module)

SIZES = [10, 100]
CHUNKS = [1, 5]


def fake_track():
    return types.SimpleNamespace(indices=[types.SimpleNamespace(name="wikipedia")])


def next_params(source_class, **params):
    source = source_class(fake_track(), {"index": "wiki-semantic-dense", "search-fields": "content", "query-type": "semantic", **params})
    return source.partition(0, 1).params()


def render(template_name, **params):
    env = jinja2.Environment(loader=jinja2.FileSystemLoader(str(WIKIPEDIA_DIR)))
    return json.loads(f"[{env.get_template(template_name).render(**params)}]")


def esql_queries(**params):
    return next_params(track_module.EsqlSearchParamSource, size=10, **params)


def test_esql_chunks_query_shape():
    p = esql_queries(**{"num-chunks": 5})
    assert re.fullmatch(
        r'FROM wiki-semantic-dense METADATA _id, _score \| WHERE MATCH\(content, "([0-9a-z ]+)"\) \| SORT _score DESC \| LIMIT 10'
        r' \| EVAL chunks = TOP_SEMANTIC_CHUNKS\(content, "\1", \{"num_chunks": 5, "order": "score"\}\) \| KEEP _id, chunks',
        p["query"],
    ), p["query"]
    assert "body" not in p


def test_esql_without_chunks_has_no_eval():
    query = esql_queries()["query"]
    assert query.endswith("| SORT _score DESC | LIMIT 10 | KEEP _id")
    assert "TOP_SEMANTIC_CHUNKS" not in query


def test_esql_implicit_limit_has_no_limit():
    query = esql_queries(**{"num-chunks": 1, "implicit-limit": True})["query"]
    assert "LIMIT" not in query
    assert "| SORT _score DESC | EVAL chunks = TOP_SEMANTIC_CHUNKS(" in query


def test_esql_fetch_phase_pragma_is_a_fresh_body_every_time():
    source = track_module.EsqlSearchParamSource(
        fake_track(),
        {"index": "i", "search-fields": "content", "query-type": "semantic", "size": 10, "num-chunks": 1, "fetch-phase": True},
    ).partition(0, 1)
    first, second = source.params(), source.params()
    assert first["body"] == {"accept_pragma_risks": True, "pragma": {"fetch_phase": True}}
    # the esql runner writes the query into this dict
    assert first["body"] is not second["body"]


def test_negative_num_chunks_is_rejected():
    with pytest.raises(ValueError, match="num-chunks"):
        esql_queries(**{"num-chunks": -1})


def test_dsl_highlight_body():
    p = next_params(track_module.QueryParamSource, size=100, **{"num-chunks": 5})
    query = p["body"]["query"]["semantic"]["query"]
    assert p["body"] == {
        "query": {"semantic": {"field": "content", "query": query}},
        "size": 100,
        "_source": False,
        "track_total_hits": False,
        "highlight": {"fields": {"content": {"type": "semantic", "number_of_fragments": 5, "order": "score"}}},
    }
    assert p["index"] == "wiki-semantic-dense"


def test_dsl_without_chunks_has_no_highlight():
    body = next_params(track_module.QueryParamSource, size=10)["body"]
    assert "highlight" not in body
    assert body["_source"] is False and body["track_total_hits"] is False


@pytest.mark.parametrize("build_flavor,fetch_phase", [("default", True), ("serverless", False)])
def test_every_scheduled_operation_exists(build_flavor, fetch_phase):
    ops = {o["name"]: o for o in render("operations/semantic-chunks.json", build_flavor=build_flavor)}
    challenges = {c["name"]: c for c in render("challenges/esql-semantic-chunks.json", build_flavor=build_flavor)}
    assert set(challenges) == {"esql-semantic-chunks-snapshot", "esql-semantic-chunks"}
    scheduled = {t["operation"] for c in challenges.values() for t in c["schedule"] if isinstance(t["operation"], str)}
    assert scheduled <= set(ops)
    assert {n for n, o in ops.items() if o["operation-type"] in ("search", "esql", "esql-profile")} <= scheduled
    assert any("-fetch-" in name for name in ops) == fetch_phase
    for challenge in challenges.values():
        names = [t["name"] for t in challenge["schedule"]]
        assert len(names) == len(set(names))


def test_grid_covers_both_indices_and_every_n_and_k():
    ops = {o["name"]: o for o in render("operations/semantic-chunks.json", build_flavor="default")}
    for kind in ["sparse", "dense"]:
        for n in SIZES:
            assert ops[f"semantic-dsl-plain-{kind}-n{n}"]["num-chunks"] == 0
            assert ops[f"semantic-esql-plain-{kind}-n{n}"]["size"] == n
            for k in CHUNKS:
                assert ops[f"semantic-dsl-highlight-{kind}-n{n}-k{k}"]["num-chunks"] == k
                assert ops[f"semantic-esql-chunks-{kind}-n{n}-k{k}"]["size"] == n
                assert ops[f"semantic-esql-fetch-chunks-{kind}-n{n}-k{k}"]["fetch-phase"] is True
        assert ops[f"semantic-esql-implicit-chunks-{kind}-k5"]["implicit-limit"] is True
        assert ops[f"semantic-esql-profile-chunks-{kind}"]["operation-type"] == "esql-profile"


def test_challenge_runs_every_task_with_one_and_eight_clients():
    challenge = {c["name"]: c for c in render("challenges/esql-semantic-chunks.json", build_flavor="default")}["esql-semantic-chunks"]
    clients = {t["name"]: t["clients"] for t in challenge["schedule"] if t["name"].startswith("semantic-dsl-highlight-sparse-n10-k1")}
    assert clients == {"semantic-dsl-highlight-sparse-n10-k1-c1": 1, "semantic-dsl-highlight-sparse-n10-k1-c8": 8}


def test_mapping_uses_the_inference_endpoint_of_each_index():
    ops = {o["name"]: o for o in render("operations/semantic-chunks.json", build_flavor="default")}
    for kind, endpoint in [("sparse", ".elser-2-elasticsearch"), ("dense", ".multilingual-e5-small-elasticsearch")]:
        body = ops[f"semantic-chunks-create-index-{kind}"]["body"]
        assert body["mappings"]["properties"]["content"] == {"type": "semantic_text", "inference_id": endpoint}
        assert body["settings"]["index"]["number_of_shards"] == 6


def test_same_seed_draws_same_query_sequence():
    def queries(**params):
        source = track_module.EsqlSearchParamSource(
            fake_track(),
            {"index": "wiki-semantic-dense", "search-fields": "content", "query-type": "semantic", "size": 10, **params},
        ).partition(0, 1)
        return [source.params()["query"] for _ in range(20)]

    dsl_like = queries(**{"seed": 0, "num-chunks": 0})
    with_chunks = queries(**{"seed": 0, "num-chunks": 5})
    assert [q.split('MATCH(content, "')[1].split('"')[0] for q in dsl_like] == [
        q.split('MATCH(content, "')[1].split('"')[0] for q in with_chunks
    ]


def test_rendered_operations_carry_the_query_seed():
    assert {op["seed"] for op in render("operations/semantic-chunks.json", build_flavor="default") if "seed" in op} == {0}
    ops = render("operations/semantic-chunks.json", build_flavor="default", semantic_chunks_query_seed=7)
    assert {op["seed"] for op in ops if "param-source" in op} == {7}
