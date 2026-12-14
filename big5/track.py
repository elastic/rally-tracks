import collections
import random
import zlib

# Letters that are rare in natural-language and log text. A wildcard built only from these has a negligible chance of
# matching a real term, so the expensive clause keeps matching nothing, as the benchmark intends.
RARE_LETTERS = "zqxjkvwy"
# Number of random characters between the two ``*``. Long enough that a collision with a real term is implausible.
WILDCARD_LENGTH = 8


class TermFilterLeadingWildcardParamSource:
    """
    Generates ``bool`` filter searches that pair a ``term`` (or single value ``terms``) filter with a ``query_string``
    leading wildcard on ``message``, using a different wildcard for every request.

    A fixed wildcard would let the node query cache reuse the result of the expensive clause after a couple of requests,
    which would hide the cost the benchmark is meant to measure. Because the wildcard is unique per request (including
    during warmup) nothing can be served from the cache.

    Operation parameters:
    * ``term-value`` (mandatory): the value to filter on.
    * ``filter-type`` (default ``term``): ``term`` or ``terms`` (a single value ``terms`` filter).
    * ``field`` (default ``aws.cloudwatch.log_stream``): the keyword field to filter on.
    """

    # We need to stick to the param source API
    # noinspection PyUnusedLocal
    def __init__(self, track, params, **kwargs):
        self._params = params
        self.infinite = True
        self._term_value = params["term-value"]
        self._filter_type = params.get("filter-type", "term")
        if self._filter_type not in ("term", "terms"):
            raise ValueError(f"filter-type must be 'term' or 'terms' but was [{self._filter_type}]")
        self._field = params.get("field", "aws.cloudwatch.log_stream")
        self._index = params.get("index") or (track.data_streams[0].name if track.data_streams else "_all")
        # Be predictably random. The seed is derived from what distinguishes this operation (so each operation case gets
        # its own sequence) and is combined with the client in partition(). zlib.crc32 is stable across processes,
        # unlike hash().
        self._seed = zlib.crc32(f"{self._filter_type}/{self._field}/{self._term_value}".encode())
        self._random = random.Random(self._seed)
        # Remember the most recent wildcards so that none is repeated close enough together for the query cache to notice.
        self._recent = collections.deque(maxlen=4096)
        self._recent_set = set()

    # We need to stick to the param source API
    # noinspection PyUnusedLocal
    def partition(self, partition_index, total_partitions):
        # Give every client its own stream of wildcards so that clients do not generate the same ones.
        self._random = random.Random(self._seed + partition_index)
        return self

    def _wildcard(self):
        while True:
            wildcard = "*" + "".join(self._random.choice(RARE_LETTERS) for _ in range(WILDCARD_LENGTH)) + "*"
            if wildcard not in self._recent_set:
                break
        if len(self._recent) == self._recent.maxlen:
            self._recent_set.discard(self._recent[0])
        self._recent.append(wildcard)
        self._recent_set.add(wildcard)
        return wildcard

    def params(self):
        if self._filter_type == "term":
            term_filter = {"term": {self._field: self._term_value}}
        else:
            term_filter = {"terms": {self._field: [self._term_value]}}
        result = {
            "index": self._index,
            "body": {
                "query": {
                    "bool": {
                        "filter": [
                            term_filter,
                            {"query_string": {"fields": ["message"], "query": self._wildcard()}},
                        ]
                    }
                }
            },
        }
        if "cache" in self._params:
            result["cache"] = self._params["cache"]
        return result


def register(registry):
    registry.register_param_source("big5-term-filter-leading-wildcard", TermFilterLeadingWildcardParamSource)
