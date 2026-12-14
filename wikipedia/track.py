import csv
import math
import random
import re
from os import getcwd
from os.path import dirname
from typing import Iterator, List

from esrally import exceptions
from esrally.driver import runner
from esrally.track.params import ParamSource

QUERIES_DIRNAME: str = dirname(__file__)
QUERIES_FILENAME: str = f"{QUERIES_DIRNAME}/queries.csv"
SAMPLE_IDS_FILENAME: str = f"{QUERIES_DIRNAME}/ids.txt"

SEARCH_APPLICATION_ROOT_ENDPOINT: str = "/_application/search_application"
QUERY_RULES_ENDPOINT: str = "/_query_rules"

QUERY_CLEAN_REXEXP = regexp = re.compile("[^0-9a-zA-Z]+")


def query_samples(k: int, random_seed: int = None) -> List[str]:
    with open(QUERIES_FILENAME) as queries_file:
        csv_reader = csv.reader(queries_file)
        next(csv_reader)
        queries_with_probabilities = list(tuple(line) for line in csv_reader)

        queries = [QUERY_CLEAN_REXEXP.sub(" ", query).lower() for query, _ in queries_with_probabilities]
        probabilities = [float(probability) for _, probability in queries_with_probabilities]
        random.seed(random_seed)

        return random.choices(queries, weights=probabilities, k=k)


# ids file was created with the following command: grep _index pages-1k.json | jq .index._id | tr -d '"' | grep -v null > ids.txt
def ids_samples() -> List[str]:
    with open(SAMPLE_IDS_FILENAME, "r") as file:
        ids = {line.strip() for line in file}
    for i in range(100):
        ids.add(f"missing-id-{i}")
    return list(ids)


def num_chunks_param(params) -> int:
    num_chunks = int(params.get("num-chunks", 0))
    if num_chunks < 0:
        raise ValueError(f"'num-chunks' must not be negative, got [{num_chunks}]")
    return num_chunks


class SearchApplicationParams:
    def __init__(self, track, params):
        self.indices = params.get("indices", track.index_names())
        self.name = params.get("search-application", f"{self.indices[0]}-search-application")


class CreateSearchApplicationParamSource(ParamSource):
    def __init__(self, track, params, **kwargs):
        super().__init__(track, params, **kwargs)
        self.search_application_params = SearchApplicationParams(track, params)

    def partition(self, partition_index, total_partitions):
        return self

    def params(self):
        return {
            "method": "PUT",
            "path": f"{SEARCH_APPLICATION_ROOT_ENDPOINT}/{self.search_application_params.name}",
            "body": {"indices": self.search_application_params.indices},
        }


class QueryRulesetParams:
    def __init__(self, track, params):
        self.indices = params.get("indices", track.index_names())
        self.ruleset_id = params.get("ruleset_id")
        self.ruleset_size = params.get("ruleset_size")


class QueryIteratorParamSource(ParamSource):
    def __init__(self, track, params, **kwargs):
        super().__init__(track, params, **kwargs)
        self._batch_size = self._params.get("batch_size", 100000)
        self._random_seed = self._params.get("seed", None)
        self._sample_queries = query_samples(self._batch_size, self._random_seed)
        self._queries_iterator = None

    def size(self):
        return None

    def partition(self, partition_index, total_partitions):
        if self._queries_iterator is None:
            self._queries_iterator = iter(self._sample_queries)
        return self


class SearchApplicationSearchParamSource(QueryIteratorParamSource):
    def __init__(self, track, params, **kwargs):
        super().__init__(track, params, **kwargs)
        self.search_application_params = SearchApplicationParams(track, params)

    def params(self):
        try:
            query = next(self._queries_iterator)
            return {
                "method": "POST",
                "path": f"{SEARCH_APPLICATION_ROOT_ENDPOINT}/{self.search_application_params.name}/_search",
                "body": {
                    "params": {
                        "query_string": query,
                    },
                },
            }
        except StopIteration:
            self._queries_iterator = iter(self._sample_queries)
            return self.params()


class CreateQueryRulesetParamSource(ParamSource):
    def __init__(self, track, params, **kwargs):
        super().__init__(track, params, **kwargs)
        self.query_ruleset_params = QueryRulesetParams(track, params)

    def partition(self, partition_index, total_partitions):
        return self

    def params(self):
        ids = ids_samples()
        rules = []
        for i in range(self.query_ruleset_params.ruleset_size):
            rule = {
                "rule_id": "rule_{{i}}",
                "type": random.choice(["pinned", "exclude"]),
                "criteria": [{"type": "exact", "metadata": "rule_key", "values": [random.choice(["match", "no-match"])]}],
                "actions": {"ids": [random.choice(ids)]},
            }
            rules.append(rule)

        return {"method": "PUT", "path": f"{QUERY_RULES_ENDPOINT}/{self.query_ruleset_params.ruleset_id}", "body": {"rules": rules}}


class QueryRulesSearchParamSource(QueryIteratorParamSource):
    def __init__(self, track, params, **kwargs):
        super().__init__(track, params, **kwargs)
        self.query_ruleset_params = QueryRulesetParams(track, params)

    def params(self):
        try:
            query = next(self._queries_iterator)
            return {
                "method": "POST",
                "path": "/_search",
                "body": {
                    "query": {
                        "rule": {
                            "match_criteria": {"rule_key": random.choice(["match", "no-match"])},
                            "ruleset_ids": [self.query_ruleset_params.ruleset_id],
                            "organic": {"query_string": {"query": query, "default_field": self._params["search-fields"]}},
                        }
                    },
                    "size": self._params["size"],
                },
            }
        except StopIteration:
            self._queries_iterator = iter(self._sample_queries)
            return self.params()


class PinnedSearchParamSource(QueryIteratorParamSource):
    def __init__(self, track, params, **kwargs):
        super().__init__(track, params, **kwargs)
        self.query_ruleset_params = QueryRulesetParams(track, params)
        self.ids = ids_samples()

    def params(self):
        try:
            query = next(self._queries_iterator)
            return {
                "method": "POST",
                "path": "/_search",
                "body": {
                    "query": {
                        "pinned": {
                            "organic": {"query_string": {"query": query, "default_field": self._params["search-fields"]}},
                            "ids": [random.choice(self.ids)],
                        }
                    },
                    "size": self._params["size"],
                },
            }
        except StopIteration:
            self._queries_iterator = iter(self._sample_queries)
            return self.params()


class RetrieverParamSource(QueryIteratorParamSource):
    def __init__(self, track, params, **kwargs):
        super().__init__(track, params, **kwargs)
        self._index_name = params.get("index", track.indices[0].name if len(track.indices) == 1 else "_all")
        self._search_fields = self._params["search-fields"]
        self._rerank = params.get("rerank", False)
        self._reranker = params.get("reranker", "random_reranker")
        self._size = params.get("size", 20)

    def params(self):
        standard_retriever = {
            "standard": {"query": {"query_string": {"query": next(self._queries_iterator), "default_field": self._search_fields}}}
        }

        retriever = standard_retriever
        if self._rerank:
            retriever = {self._reranker: {"retriever": standard_retriever, "field": self._search_fields, "rank_window_size": self._size}}

        try:
            return {
                "method": "POST",
                "path": f"/{self._index_name}/_search",
                "body": {"retriever": retriever, "size": self._size},
            }
        except StopIteration:
            self._queries_iterator = iter(self._sample_queries)
            return self.params()


# TODO Add other queries, check default fields for search. Compare them with other DSL queries
class EsqlSearchParamSource(QueryIteratorParamSource):
    def __init__(self, track, params, **kwargs):
        super().__init__(track, params, **kwargs)
        self._index_name = params.get("index", track.indices[0].name if len(track.indices) == 1 else "_all")
        self._search_fields = self._params["search-fields"]
        self._size = params.get("size", 20)
        self._query_type = self._params["query-type"]
        self._detailed_results = params.get("detailed-results", False)
        # "source" returns the whole _source blob; "ids-only" returns just the
        # identifiers, so the fetch phase carries no field materialisation.
        self._fetch_mode = params.get("fetch-mode", "source")
        self._num_chunks = num_chunks_param(params)
        self._snippets_type = params.get("snippets-type", "semantic")
        if self._snippets_type not in ("semantic", "lexical"):
            raise ValueError(f"'snippets-type' must be 'semantic' or 'lexical', got [{self._snippets_type}]")
        self._implicit_limit = params.get("implicit-limit", False)
        self._fetch_phase = params.get("fetch-phase", False)

    def _semantic_params(self, query):
        # "num-chunks" 0 leaves out the EVAL, the baseline for the added cost. "implicit-limit" leaves out the LIMIT.
        # The fetch_phase pragma is only accepted by snapshot builds.
        field = self._search_fields
        limit = "" if self._implicit_limit else f" | LIMIT { self._size }"
        if self._num_chunks:
            # An explicit type makes TOP_SNIPPETS fail instead of silently falling back to lexical snippets.
            options = f'{{"type": "{ self._snippets_type }", "num_snippets": { self._num_chunks }, "order": "score"}}'
            function = f'TOP_SNIPPETS({ field }, "{ query }", { options })'
            tail = f" | EVAL chunks = { function } | KEEP _id, chunks"
        else:
            tail = " | KEEP _id"
        params = {
            "query": f'FROM { self._index_name } METADATA _id, _score | WHERE MATCH({ field }, "{ query }") | SORT _score DESC{ limit }{ tail }',
            "detailed-results": self._detailed_results,
        }
        if self._fetch_phase:
            params["body"] = {"accept_pragma_risks": True, "pragma": {"fetch_phase": True}}
        return params

    def params(self):
        try:
            query = next(self._queries_iterator)
            if self._query_type == "semantic":
                return self._semantic_params(query)
            if self._query_type == "query-string":
                query_body = f'QSTR("{ query }", {{"default_field": "{ self._search_fields }" }})'
            elif self._query_type == "match":
                query_body = f'MATCH(title, "{ query }") OR MATCH(content, "{ query }")'
            elif self._query_type == "kql":
                # Pass the field as an option rather than embedding it as "<field>:<query>".
                # The "*:..." form takes KQL's explicit-field path, which builds a
                # BooleanQuery of per-field matches (scores summed) and resolves the
                # wildcard to date fields too; the DSL counterpart takes the default-field
                # path, which builds a dis_max (scores maxed) and skips date fields.
                query_body = f'KQL("{ query }", {{"default_field": "{ self._search_fields }" }})'
            elif self._query_type == "match_phrase":
                query_body = f'MATCH_PHRASE(title, "{ query }") OR MATCH_PHRASE(content, "{ query }")'
            else:
                raise ValueError("Unknown query type: " + self._query_type)

            if self._fetch_mode == "ids-only":
                metadata, projection = "_id, _score", " | KEEP _id, _score"
            elif self._fetch_mode == "source":
                metadata, projection = "_id, _score, _source", " | KEEP _id, _score, _source"
            else:
                raise ValueError("Unknown fetch mode: " + self._fetch_mode)

            return {
                "query": f"FROM {self._index_name} METADATA { metadata } | WHERE { query_body }{ projection } | SORT _score DESC | LIMIT { self._size }",
                # the runner reads this off the params dict, so it has to be passed
                # through explicitly - an operation-level property alone never reaches it
                "detailed-results": self._detailed_results,
            }

        except StopIteration:
            self._queries_iterator = iter(self._sample_queries)
            return self.params()


class QueryParamSource(QueryIteratorParamSource):
    def __init__(self, track, params, **kwargs):
        super().__init__(track, params, **kwargs)
        self._index_name = params.get("index", track.indices[0].name if len(track.indices) == 1 else "_all")
        self._cache = params.get("cache", False)
        self._query_type = self._params["query-type"]
        self._detailed_results = params.get("detailed-results", False)
        # Mirrors EsqlSearchParamSource: "ids-only" turns _source off so the DSL
        # response carries the same payload as ESQL's KEEP _id, _score.
        self._fetch_mode = params.get("fetch-mode", "source")
        self._num_chunks = num_chunks_param(params)

    def params(self):
        try:
            query = next(self._queries_iterator)
            if self._query_type == "semantic":
                query_body = {"semantic": {"field": self._params["search-fields"], "query": query}}
            elif self._query_type == "query-string":
                query_body = {"query_string": {"query": query, "default_field": self._params["search-fields"]}}
            elif self._query_type == "kql":
                query_body = {"kql": {"query": query, "default_field": self._params["search-fields"]}}
            elif self._query_type == "match":
                query_body = {"bool": {"should": [{"match": {"title": query}}, {"match": {"content": query}}]}}
            elif self._query_type == "multi_match":
                query_body = {"bool": {"should": [{"match": {"title": query}}, {"match": {"content": query}}]}}
            elif self._query_type == "match_phrase":
                query_body = {"bool": {"should": [{"match_phrase": {"title": query}}, {"match_phrase": {"content": query}}]}}
            else:
                raise ValueError("Unknown query type: " + self._query_type)

        except StopIteration:
            self._queries_iterator = iter(self._sample_queries)
            return self.params()

        body = {
            "query": query_body,
            "size": self._params["size"],
        }
        if self._query_type == "semantic":
            body["_source"] = False
            body["track_total_hits"] = False
            if self._num_chunks:
                field = self._params["search-fields"]
                body["highlight"] = {"fields": {field: {"type": "semantic", "number_of_fragments": self._num_chunks, "order": "score"}}}
        elif self._fetch_mode == "ids-only":
            body["_source"] = False
        elif self._fetch_mode != "source":
            raise ValueError("Unknown fetch mode: " + self._fetch_mode)

        return {
            "body": body,
            "index": self._index_name,
            "cache": self._cache,
            "detailed-results": self._detailed_results,
        }


class SettingsParamSource:
    # Splits flat as_settings into index.* -> PUT /<index>/_settings and
    # everything else -> PUT /_cluster/settings (persistent only).

    def __init__(self, track, params, **kwargs):
        if len(track.indices) == 1:
            default_index = track.indices[0].name
        else:
            default_index = "_all"
        self._index_name = params.get("index", default_index)
        self._params = params

        settings = params.get("settings") or {}
        if not isinstance(settings, dict):
            raise ValueError(f"Each as_settings entry must be an object, got [{type(settings).__name__}]: {settings!r}")
        index_settings = {}
        cluster_settings = {}
        for key, value in settings.items():
            if key.startswith("index."):
                index_settings[key[len("index.") :]] = value
            else:
                cluster_settings[key] = value

        self._index_settings = index_settings
        self._cluster_body = {"persistent": cluster_settings} if cluster_settings else {}
        self.infinite = True

    def partition(self, partition_index, total_partitions):
        return self

    def params(self):
        # Pass through operation params (e.g. retries) so Retry can see them.
        p = dict(self._params)
        p["index"] = self._index_name
        p["index_settings"] = self._index_settings
        p["cluster_body"] = self._cluster_body
        return p


class ConfigureSettingsRunner(runner.Runner):
    async def __call__(self, es, params):
        index = params["index"]
        index_settings = params.get("index_settings") or {}
        cluster_body = params.get("cluster_body") or {}

        if index_settings:
            self.logger.info("Applying index settings to [%s]: %s", index, index_settings)
            await es.perform_request(method="PUT", path=f"/{index}/_settings", body={"index": index_settings})
        if cluster_body:
            self.logger.info("Applying cluster settings: %s", cluster_body)
            await es.perform_request(method="PUT", path="/_cluster/settings", body=cluster_body)

    def __repr__(self, *args, **kwargs):
        return "configure-settings"


class AssertDocCountRunner(runner.Runner):
    """Fails the race unless every index holds exactly the expected number of documents."""

    async def __call__(self, es, params):
        expected = int(params["expected-count"])
        for index in params["indices"]:
            actual = (await es.count(index=index))["count"]
            if actual != expected:
                raise exceptions.RallyAssertionError(
                    f"Index [{index}] holds [{actual}] documents but [{expected}] were expected. The snapshot sample is the first "
                    f"[{expected}] documents of the corpus indexed by a single client, so a different count means indexing failed."
                )
        return {"weight": 1, "unit": "ops", "success": True}

    def __repr__(self, *args, **kwargs):
        return "semantic-chunks-assert-doc-count"


def register(registry):
    registry.register_param_source("query-search", QueryParamSource)
    registry.register_param_source("create-search-application-param-source", CreateSearchApplicationParamSource)
    registry.register_param_source("search-application-search-param-source", SearchApplicationSearchParamSource)
    registry.register_param_source("create-query-ruleset-param-source", CreateQueryRulesetParamSource)
    registry.register_param_source("query-rules-search-param-source", QueryRulesSearchParamSource)
    registry.register_param_source("pinned-search-param-source", PinnedSearchParamSource)
    registry.register_param_source("retriever-search", RetrieverParamSource)
    registry.register_param_source("esql-search", EsqlSearchParamSource)
    registry.register_param_source("settings-param-source", SettingsParamSource)
    registry.register_runner("semantic-chunks-assert-doc-count", AssertDocCountRunner(), async_runner=True)
    # Retry transient connection/timeout failures; retries come from the schedule.
    registry.register_runner("configure-settings", runner.Retry(ConfigureSettingsRunner()), async_runner=True)
