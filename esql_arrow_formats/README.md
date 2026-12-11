# ES|QL response format comparison

The `compare-formats` challenge indexes the first day of the `http_logs` corpus and sends
the same numeric and mixed-schema ES|QL queries as JSON and Arrow responses. Each query
returns at most 10,000 rows. After indexing, the track merges segments and waits for
background merges to finish. Each query sorts by all its output columns before limiting
the results, so both formats encode the same rows even when indexing order differs.
Sorting adds query work; check measured variance before treating small format differences
as meaningful. The order of the format pairs is reversed between the two shapes to expose
order effects.
Arrow tasks also pass `format=arrow` as a request parameter: older Rally versions that
ignore the new operation-level `format` option must fail on an Arrow response rather
than silently record JSON results under an Arrow task name.

Use the per-task `service_time` metric for time through receipt of the complete response,
and `esql_response_bytes` for the decompressed HTTP response body size, not bytes transferred
over the network. The latter is stored in
Rally's raw metrics store (`rally-metrics-*`), not its aggregate results (`rally-results-*`)
or standard summary. `processing_time` also includes client-side parsing, but is not
a like-for-like decode comparison: Rally selectively parses JSON, while the
Elasticsearch Python client fully decodes Arrow into a PyArrow table. PyArrow is
a Rally dependency rather than a track dependency.

The output is large, but sorting the indexed corpus also adds query work. This benchmark
does not isolate server-side serialization. Compare repeated runs and task variance on
the target hardware; if sorting masks format differences, narrow the input or use index
sorting before enabling the nightly. The challenge requires a Rally version that supports
opt-in `format` on the `esql` operation.
