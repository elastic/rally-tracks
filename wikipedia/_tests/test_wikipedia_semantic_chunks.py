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

import asyncio
import importlib.util
import json
import pathlib
import re
import types

import jinja2
import pytest
from esrally import exceptions

WIKIPEDIA_DIR = pathlib.Path(__file__).parents[1]

# Unique module name: other tracks' track.py modules are collected in the same run.
_spec = importlib.util.spec_from_file_location("wikipedia_semantic_track", WIKIPEDIA_DIR / "track.py")
track_module = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(track_module)

SIZES = {"sparse": [10, 100], "dense": [10]}
CHUNKS = [1, 5]
# ES|QL MATCH on a dense semantic_text field has no option for k, so each shard returns the default of 10 ANN hits.
ESQL_DENSE_HITS_PER_SHARD = 10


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
        r' \| EVAL chunks = TOP_SNIPPETS\(content, "\1", \{"type": "semantic", "num_snippets": 5, "order": "score"\}\) \| KEEP _id, chunks',
        p["query"],
    ), p["query"]
    assert "body" not in p


def test_esql_lexical_baseline_query_shape():
    query = esql_queries(**{"num-chunks": 5, "snippets-type": "lexical"})["query"]
    assert '{"type": "lexical", "num_snippets": 5, "order": "score"}' in query
    assert '"type": "semantic"' not in query


def test_unknown_snippets_type_is_rejected():
    with pytest.raises(ValueError, match="snippets-type"):
        esql_queries(**{"num-chunks": 5, "snippets-type": "auto"})


def test_esql_without_chunks_has_no_eval():
    query = esql_queries()["query"]
    assert query.endswith("| SORT _score DESC | LIMIT 10 | KEEP _id")
    assert "TOP_SNIPPETS" not in query


def test_esql_implicit_limit_has_no_limit():
    query = esql_queries(**{"num-chunks": 1, "implicit-limit": True})["query"]
    assert "LIMIT" not in query
    assert "| SORT _score DESC | EVAL chunks = TOP_SNIPPETS(" in query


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
        for n in SIZES[kind]:
            assert ops[f"semantic-dsl-plain-{kind}-n{n}"]["num-chunks"] == 0
            assert ops[f"semantic-esql-plain-{kind}-n{n}"]["size"] == n
            for k in CHUNKS:
                assert ops[f"semantic-dsl-highlight-{kind}-n{n}-k{k}"]["num-chunks"] == k
                assert ops[f"semantic-esql-chunks-{kind}-n{n}-k{k}"]["size"] == n
                assert ops[f"semantic-esql-chunks-{kind}-n{n}-k{k}"]["snippets-type"] == "semantic"
                lexical = ops[f"semantic-esql-lexical-{kind}-n{n}-k{k}"]
                assert (lexical["size"], lexical["num-chunks"], lexical["snippets-type"]) == (n, k, "lexical")
                assert ops[f"semantic-esql-fetch-chunks-{kind}-n{n}-k{k}"]["fetch-phase"] is True
        assert ops[f"semantic-esql-implicit-chunks-{kind}-k5"]["implicit-limit"] is True
        assert ops[f"semantic-esql-profile-chunks-{kind}"]["operation-type"] == "esql-profile"


def test_lexical_baseline_is_scheduled_like_the_chunk_operation():
    challenge = {c["name"]: c for c in render("challenges/esql-semantic-chunks.json", build_flavor="default")}["esql-semantic-chunks"]
    tasks = {t["name"]: t for t in challenge["schedule"]}
    for clients in (1, 8):
        chunks, lexical = (tasks[f"semantic-esql-{op}-sparse-n100-k5-c{clients}"] for op in ("chunks", "lexical"))
        for key in ("clients", "warmup-iterations", "iterations", "tags"):
            assert chunks[key] == lexical[key]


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


def rendered_ops(**params):
    return {o["name"]: o for o in render("operations/semantic-chunks.json", build_flavor="default", **params)}


def param_source_for(op):
    source_class = {"esql-search": track_module.EsqlSearchParamSource, "query-search": track_module.QueryParamSource}[op["param-source"]]
    return source_class(fake_track(), op).partition(0, 1)


def requested_hits(op):
    """The number of hits the request asks for, read from the request the param source builds."""
    params = param_source_for(op).params()
    if "body" in params and "size" in params["body"]:
        return params["body"]["size"]
    return int(re.search(r"\| LIMIT (\d+)", params["query"]).group(1))


def test_dsl_and_esql_twins_request_the_same_number_of_hits():
    ops = rendered_ops()
    pairs = 0
    for name, dsl in ops.items():
        if not name.startswith("semantic-dsl-"):
            continue
        suffix = name[len("semantic-dsl-") :].replace("highlight-", "chunks-", 1)
        for esql_name in (f"semantic-esql-{suffix}", f"semantic-esql-lexical-{suffix.removeprefix('chunks-')}"):
            if esql_name in ops:
                assert requested_hits(ops[esql_name]) == requested_hits(dsl), (name, esql_name)
                pairs += 1
    # per size: one plain pair and, for each k, a chunks pair and a lexical pair
    assert pairs == sum(len(sizes) * (1 + 2 * len(CHUNKS)) for sizes in SIZES.values())


def test_dense_operations_never_ask_for_more_hits_than_esql_ann_returns_per_shard():
    for name, op in rendered_ops().items():
        if op.get("index") == "wiki-semantic-dense" and not op.get("implicit-limit") and "param-source" in op:
            assert op["size"] <= ESQL_DENSE_HITS_PER_SHARD, name


def test_a_dense_n100_cell_is_not_scheduled():
    challenge = {c["name"]: c for c in render("challenges/esql-semantic-chunks.json", build_flavor="default")}["esql-semantic-chunks"]
    assert not [t["name"] for t in challenge["schedule"] if "-dense-n100" in t["name"]]
    assert any("-sparse-n100-" in t["name"] for t in challenge["schedule"])
    ops = rendered_ops()
    assert ops["semantic-esql-profile-chunks-dense"]["size"] == 10
    assert ops["semantic-esql-profile-chunks-sparse"]["size"] == 100


def snapshot_challenge(**params):
    return {c["name"]: c for c in render("challenges/esql-semantic-chunks.json", build_flavor="default", **params)}[
        "esql-semantic-chunks-snapshot"
    ]


def test_snapshot_sample_is_the_corpus_prefix_indexed_by_one_client():
    schedule = snapshot_challenge()["schedule"]
    indexing = [t for t in schedule if t.get("tags") == ["index"] and t["name"].startswith("initial-documents-indexing-")]
    assert [t["clients"] for t in indexing] == [1, 1]
    bulks = [rendered_ops()[t["operation"]] for t in indexing]
    assert {b["ingest-doc-count"] for b in bulks} == {100000}


def test_snapshot_checks_the_document_count_before_it_snapshots():
    schedule = snapshot_challenge()["schedule"]
    names = [t["name"] for t in schedule]
    check = schedule[names.index("assert-document-count")]["operation"]
    assert check == {
        "operation-type": "semantic-chunks-assert-doc-count",
        "indices": ["wiki-semantic-sparse", "wiki-semantic-dense"],
        "expected-count": 100000,
    }
    assert names.index("refresh-after-index") < names.index("assert-document-count") < names.index("create-snapshot")


def test_snapshot_name_and_count_follow_the_document_count():
    schedule = snapshot_challenge(semantic_chunks_doc_count=2000)["schedule"]
    by_name = {t["name"]: t["operation"] for t in schedule}
    assert by_name["create-snapshot"]["snapshot"] == "wiki-semantic-first-2000"
    assert by_name["assert-document-count"]["expected-count"] == 2000
    assert snapshot_challenge()["schedule"][-1]["operation"]["snapshot"] == "wiki-semantic-first-100000"
    restore = {c["name"]: c for c in render("challenges/esql-semantic-chunks.json", build_flavor="default")}["esql-semantic-chunks"]
    assert {t["name"]: t["operation"] for t in restore["schedule"]}["restore-snapshot"]["snapshot"] == "wiki-semantic-first-100000"


class FakeEs:
    def __init__(self, counts):
        self.counts = counts

    async def count(self, index):
        return {"count": self.counts[index]}


def run_assert_doc_count(counts, expected=100000):
    params = {"indices": list(counts), "expected-count": expected}
    return asyncio.run(track_module.AssertDocCountRunner()(FakeEs(counts), params))


def test_doc_count_check_passes_on_the_expected_count():
    assert run_assert_doc_count({"wiki-semantic-sparse": 100000, "wiki-semantic-dense": 100000})["success"] is True


@pytest.mark.parametrize("counts", [{"a": 100000, "b": 99900}, {"a": 100100, "b": 100000}, {"a": 0, "b": 0}])
def test_doc_count_check_fails_loudly_on_any_other_count(counts):
    with pytest.raises(exceptions.RallyAssertionError, match="were expected"):
        run_assert_doc_count(counts)
