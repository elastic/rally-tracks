import math
import random

from esrally.track.params import ParamSource

SKU_NATIVE = "a"
SKU_OTHER = "b"

# Test mode only shrinks corpus files, so a generated corpus has to cap itself. 100 parents with 10 children each is 1,100 Lucene
# documents, close to the 1,000 documents test mode keeps per corpus file, and still gives each indexing client a slice.
TEST_MODE_PARENTS = 100
TEST_MODE_CHILDREN = 10


def generate_parent(seed, parent_id, children, native_selectivity):
    """Builds one parent document. Each parent is seeded on its own, so the data does not depend on how many clients index it."""
    rng = random.Random(f"{seed}:{parent_id}")
    items = []
    for _ in range(children):
        items.append(
            {
                "sku": SKU_NATIVE if rng.random() < native_selectivity else SKU_OTHER,
                "qty": rng.randint(1, 20),
                "price": rng.randint(1, 50),
            }
        )
    return {"product_id": f"p{parent_id}", "items": items}


class NestedProductsBulkParamSource(ParamSource):
    def __init__(self, track, params, **kwargs):
        super().__init__(track, params, **kwargs)
        self._index_name = params.get("index", "nested_products")
        self._parents = params.get("parents", 100000)
        self._children = params.get("children", 100)
        self._native_selectivity = params.get("native_selectivity", 0.01)
        self._seed = params.get("seed", 42)
        self._bulk_size = params.get("bulk-size", 1000)
        if self._parents < 1 or self._children < 1 or self._bulk_size < 1:
            raise ValueError("parents, children and bulk-size must be positive")
        if not 0 <= self._native_selectivity <= 1:
            raise ValueError("native_selectivity must be between 0 and 1")
        # esrally releases before elastic/rally#2268 have no test_mode attribute.
        if getattr(track, "test_mode", False):
            self._parents = min(self._parents, TEST_MODE_PARENTS)
            self._children = min(self._children, TEST_MODE_CHILDREN)
        self._start = 0
        self._end = self._parents
        self._next = self._start

    def partition(self, partition_index, total_partitions):
        partition = NestedProductsBulkParamSource(self.track, self._params, **self.kwargs)
        partition._start = self._parents * partition_index // total_partitions
        partition._end = self._parents * (partition_index + 1) // total_partitions
        partition._next = partition._start
        return partition

    def size(self):
        return math.ceil((self._end - self._start) / self._bulk_size)

    @property
    def percent_completed(self):
        total = self._end - self._start
        return 1.0 if total == 0 else (self._next - self._start) / total

    def params(self):
        if self._next >= self._end:
            raise StopIteration()
        batch_end = min(self._next + self._bulk_size, self._end)
        body = []
        for parent_id in range(self._next, batch_end):
            body.append({"index": {"_index": self._index_name}})
            body.append(generate_parent(self._seed, parent_id, self._children, self._native_selectivity))
        count = batch_end - self._next
        self._next = batch_end
        return {
            "body": body,
            "bulk-size": count,
            "action-metadata-present": True,
            "unit": "docs",
            "index": self._index_name,
            "type": "",
        }


def register(registry):
    registry.register_param_source("nested-products-bulk", NestedProductsBulkParamSource)
