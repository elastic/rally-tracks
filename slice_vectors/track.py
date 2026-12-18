import copy
import math

from esrally.track.params import ParamSource

DISTRIBUTION_LOGNORMAL = "lognormal"
DISTRIBUTION_ZIPF = "zipf"
DISTRIBUTION_PARETO = "pareto"
DISTRIBUTION_UNIFORM = "uniform"
DISTRIBUTIONS = (DISTRIBUTION_LOGNORMAL, DISTRIBUTION_ZIPF, DISTRIBUTION_PARETO, DISTRIBUTION_UNIFORM)

ORDER_SEQUENTIAL = "sequential"
ORDER_INTERLEAVED = "interleaved"
ORDERS = (ORDER_SEQUENTIAL, ORDER_INTERLEAVED)

SELECTION_UNIFORM = "uniform"
SELECTION_BY_SIZE = "by-size"
SELECTIONS = (SELECTION_UNIFORM, SELECTION_BY_SIZE)

# Slices are ranked by size; a band is a [lo, hi) percentile range of that ranking.
SIZE_BANDS = {
    "small": (0.0, 0.5),
    "medium": (0.5, 0.9),
    "large": (0.9, 1.0),
}

FILTERS = (None, "numeric", "term", "text")

BASE_TIMESTAMP_MS = 1_735_689_600_000  # 2025-01-01T00:00:00Z
ONE_YEAR_MS = 365 * 24 * 3600 * 1000
PRICE_MAX = 1000.0


def _round_vectors(matrix):
    import numpy as np

    # rounding keeps the JSON payload small (~7 bytes per component instead of ~18)
    return np.round(matrix.astype(np.float64), 4)


class SliceLayout:
    """Deterministic description of how many documents each slice holds.

    Slice ``i`` is named ``<prefix><i zero-padded>`` so names increase monotonically with ``i``. Global document numbers ``0..total-1``
    are assigned to slices in contiguous ranges, i.e. slice ``i`` owns documents ``[start(i), start(i) + size(i))``. Every client builds
    the same layout from the same parameters, so no state needs to be shared between processes.
    """

    def __init__(self, params):
        import numpy as np

        self.total_docs = int(params.get("total-docs", 2_000_000))
        self.num_slices = int(params.get("num-slices", 1000))
        self.distribution = params.get("slice-distribution", DISTRIBUTION_LOGNORMAL)
        self.sigma = float(params.get("slice-sigma", 2.0))
        self.pareto_alpha = float(params.get("slice-pareto-alpha", 1.5))
        self.min_docs = int(params.get("slice-min-docs", 1))
        self.prefix = params.get("slice-prefix", "slice-")
        self.seed = int(params.get("seed", 42))

        if self.distribution not in DISTRIBUTIONS:
            raise ValueError(f"slice-distribution must be one of: {', '.join(DISTRIBUTIONS)}")
        if self.num_slices < len(SIZE_BANDS):
            raise ValueError(f"num-slices must be at least {len(SIZE_BANDS)} to fill all search size bands")
        if self.total_docs <= 0:
            raise ValueError("total-docs must be positive")
        if self.min_docs < 1:
            raise ValueError("slice-min-docs must be at least 1")
        if self.sigma <= 0 or self.pareto_alpha <= 0:
            raise ValueError("slice-sigma and slice-pareto-alpha must be positive")
        if self.min_docs * self.num_slices > self.total_docs:
            raise ValueError("total-docs is too small for num-slices * slice-min-docs")

        if self.distribution == DISTRIBUTION_UNIFORM:
            docs_per_slice, remainder = divmod(self.total_docs, self.num_slices)
            sizes = np.full(self.num_slices, docs_per_slice, dtype=np.int64)
            sizes[:remainder] += 1
        else:
            rng = np.random.default_rng([self.seed, 1])
            if self.distribution == DISTRIBUTION_LOGNORMAL:
                weights = rng.lognormal(mean=0.0, sigma=self.sigma, size=self.num_slices)
            elif self.distribution == DISTRIBUTION_ZIPF:
                # Shuffling keeps slice number independent of the weight assigned by rank.
                weights = 1.0 / np.arange(1, self.num_slices + 1, dtype=np.float64) ** self.sigma
                rng.shuffle(weights)
            else:
                # Pareto draws have minimum 1 after shifting, and smaller alpha gives a heavier tail.
                weights = rng.pareto(self.pareto_alpha, size=self.num_slices) + 1.0

            # Give each slice the minimum first, then spread the rest by weight.
            spread = self.total_docs - self.min_docs * self.num_slices
            sizes = (self.min_docs + np.floor(weights / weights.sum() * spread)).astype(np.int64)
            sizes[int(np.argmax(sizes))] += self.total_docs - int(sizes.sum())

        self.sizes = sizes
        self.ends = np.cumsum(sizes)
        self._rank_order = np.argsort(sizes, kind="stable")

    def slice_index(self, doc_numbers):
        import numpy as np

        return np.searchsorted(self.ends, doc_numbers, side="right")

    def name(self, index):
        return f"{self.prefix}{int(index):08d}"

    def names(self, indices):
        return [self.name(i) for i in indices]

    def band_indices(self, band):
        lo, hi = SIZE_BANDS[band]
        start = int(lo * self.num_slices)
        end = int(hi * self.num_slices)
        return self._rank_order[start:end]


def _coprime_multiplier(n):
    """An odd multiplier close to n / golden-ratio that is coprime with n, for a Weyl-sequence permutation of 0..n-1."""
    a = int(n * 0.6180339887) | 1
    while math.gcd(a, n) != 1:
        a += 2
    return a


class SliceBulkParamSource(ParamSource):
    def __init__(self, track, params, **kwargs):
        super().__init__(track, params, **kwargs)
        self._index_name = params.get("index", track.indices[0].name)
        self._bulk_size = int(params.get("bulk-size", 500))
        self._dims = int(params.get("dims", 1024))
        self._order = params.get("ingest-order", ORDER_SEQUENTIAL)
        self._auto_ids = bool(params.get("auto-ids", False))
        self._num_categories = int(params.get("num-categories", 100))
        self._vocab_size = int(params.get("vocab-size", 5000))
        self._words_per_doc = int(params.get("words-per-doc", 20))
        self._seed = int(params.get("seed", 42))
        if self._order not in ORDERS:
            raise ValueError(f"ingest-order must be one of: {', '.join(ORDERS)}")
        if min(self._bulk_size, self._dims, self._num_categories, self._vocab_size, self._words_per_doc) < 1:
            raise ValueError("bulk-size, dims, num-categories, vocab-size and words-per-doc must be at least 1")

        self._layout = SliceLayout(params)
        self._vocab = [f"term{i}" for i in range(self._vocab_size)]
        self._multiplier = _coprime_multiplier(self._layout.total_docs)
        self._offset = self._seed % self._layout.total_docs

        # positions [_start, _end) of the ingest sequence handled by this client
        self._start = 0
        self._end = self._layout.total_docs
        self._pos = 0
        self._rng = None
        self.total_bulks = math.ceil(self._layout.total_docs / self._bulk_size)
        self.current_bulk = 0

    @property
    def infinite(self):
        return False

    def partition(self, partition_index, total_partitions):
        import numpy as np

        part = copy.copy(self)
        per_client = math.ceil(self._layout.total_docs / total_partitions)
        part._start = min(partition_index * per_client, self._layout.total_docs)
        part._end = min(part._start + per_client, self._layout.total_docs)
        part._pos = part._start
        part._rng = np.random.default_rng([self._seed, 2, partition_index])
        part.total_bulks = max(1, math.ceil((part._end - part._start) / self._bulk_size))
        part.current_bulk = 0
        return part

    @property
    def percent_completed(self):
        return min(1.0, self.current_bulk / self.total_bulks)

    def _doc_numbers(self, positions):
        if self._order == ORDER_SEQUENTIAL:
            return positions
        return (positions * self._multiplier + self._offset) % self._layout.total_docs

    def params(self):
        import numpy as np

        if self._pos >= self._end:
            raise StopIteration
        if self._rng is None:
            # partition() was not called (e.g. a unit test); behave as a single client
            self._rng = np.random.default_rng([self._seed, 2, 0])

        n = min(self._bulk_size, self._end - self._pos)
        positions = np.arange(self._pos, self._pos + n, dtype=np.int64)
        self._pos += n
        self.current_bulk += 1

        doc_numbers = self._doc_numbers(positions)
        slices = self._layout.names(self._layout.slice_index(doc_numbers))

        rng = self._rng
        vectors = _round_vectors(rng.standard_normal((n, self._dims), dtype=np.float32)).tolist()
        # zipf-distributed categories and words so that filters have a mix of selective and unselective values
        categories = np.minimum(rng.zipf(1.5, size=n), self._num_categories) - 1
        word_ids = np.minimum(rng.zipf(1.2, size=(n, self._words_per_doc)), self._vocab_size) - 1
        prices = np.round(rng.uniform(0.0, PRICE_MAX, size=n), 2).tolist()
        ratings = rng.integers(1, 6, size=n).tolist()
        timestamps = (BASE_TIMESTAMP_MS + rng.integers(0, ONE_YEAR_MS, size=n)).tolist()

        bulk_data = []
        for i in range(n):
            if self._auto_ids:
                bulk_data.append({"create": {"_index": self._index_name, "_slice": slices[i]}})
            else:
                bulk_data.append({"index": {"_index": self._index_name, "_id": str(int(doc_numbers[i])), "_slice": slices[i]}})
            bulk_data.append(
                {
                    "@timestamp": timestamps[i],
                    "category": f"cat-{int(categories[i])}",
                    "price": prices[i],
                    "rating": ratings[i],
                    "body": " ".join(self._vocab[w] for w in word_ids[i]),
                    "emb": vectors[i],
                }
            )

        return {
            "body": bulk_data,
            "bulk-size": n,
            "action-metadata-present": True,
            "unit": "docs",
            "index": self._index_name,
            "type": "",
        }


class SliceSearchParamSource:
    def __init__(self, track, params, **kwargs):
        import numpy as np

        self._index_name = params.get("index", track.indices[0].name)
        self._cache = params.get("cache", False)
        self._dims = int(params.get("dims", 1024))
        self._k = int(params.get("k", 10))
        self._num_candidates = int(params.get("num-candidates", 100))
        self._rescore_oversample = float(params.get("rescore-oversample", -1))
        self._query_type = params.get("query-type", "knn")
        self._filter = params.get("filter")
        self._size_band = params.get("size-band")
        self._selection = params.get("slice-selection", SELECTION_UNIFORM)
        self._num_categories = int(params.get("num-categories", 100))
        self._vocab_size = int(params.get("vocab-size", 5000))
        self._seed = int(params.get("seed", 42))

        if self._query_type not in ("knn", "lexical"):
            raise ValueError("query-type must be one of: knn, lexical")
        if self._filter not in FILTERS:
            raise ValueError(f"filter must be one of: {', '.join(str(f) for f in FILTERS)}")
        if self._size_band is not None and self._size_band not in SIZE_BANDS:
            raise ValueError(f"size-band must be one of: {', '.join(SIZE_BANDS)}")
        if self._selection not in SELECTIONS:
            raise ValueError(f"slice-selection must be one of: {', '.join(SELECTIONS)}")

        self._layout = SliceLayout(params)
        self._band = self._layout.band_indices(self._size_band) if self._size_band else None
        self._rng = np.random.default_rng([self._seed, 3])
        self.infinite = True

    def partition(self, partition_index, total_partitions):
        import numpy as np

        part = copy.copy(self)
        part._rng = np.random.default_rng([self._seed, 3, partition_index])
        return part

    def _pick_slice(self):
        if self._band is not None:
            return self._layout.name(self._band[self._rng.integers(len(self._band))])
        if self._selection == SELECTION_BY_SIZE:
            doc_number = int(self._rng.integers(self._layout.total_docs))
            return self._layout.name(self._layout.slice_index(doc_number))
        return self._layout.name(self._rng.integers(self._layout.num_slices))

    def _build_filter(self):
        rng = self._rng
        if self._filter == "numeric":
            low = round(float(rng.uniform(0, PRICE_MAX * 0.75)), 2)
            return {"range": {"price": {"gte": low, "lte": round(low + PRICE_MAX * 0.25, 2)}}}
        if self._filter == "term":
            category = int(min(rng.zipf(1.5), self._num_categories)) - 1
            return {"term": {"category": f"cat-{category}"}}
        if self._filter == "text":
            word = int(min(rng.zipf(1.2), self._vocab_size)) - 1
            return {"match": {"body": f"term{word}"}}
        return None

    def params(self):
        rng = self._rng
        slice_name = self._pick_slice()
        if self._query_type == "lexical":
            word = int(min(rng.zipf(1.2), self._vocab_size)) - 1
            body = {"query": {"match": {"body": f"term{word}"}}, "size": self._k, "_source": False}
        else:
            knn = {
                "field": "emb",
                "query_vector": _round_vectors(rng.standard_normal(self._dims)).tolist(),
                "k": self._k,
                "num_candidates": max(self._num_candidates, self._k),
            }
            knn_filter = self._build_filter()
            if knn_filter is not None:
                knn["filter"] = knn_filter
            if self._rescore_oversample >= 0:
                knn["rescore_vector"] = {"oversample": self._rescore_oversample}
            body = {"knn": knn, "size": self._k, "_source": False}

        return {
            "index": self._index_name,
            "cache": self._cache,
            "size": self._k,
            "body": body,
            "request-params": {"_slice": slice_name},
        }


def register(registry):
    registry.register_param_source("slice-bulk-param-source", SliceBulkParamSource)
    registry.register_param_source("slice-search-param-source", SliceSearchParamSource)
