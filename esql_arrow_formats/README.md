# ES|QL response format comparison

The `compare-formats` challenge indexes the first day of the `http_logs` corpus and sends
the same numeric and mixed-schema ES|QL queries as JSON and Arrow responses. Each query
filters on `@timestamp < "1998-04-30T20:12:00Z"` with `LIMIT 10000`, so both formats
encode the same rows without paying the cost of a `SORT` (row order is not guaranteed).
After indexing, the track merges segments and waits for background merges to finish. The
order of the format pairs is reversed between the two shapes to expose order effects.

Use the per-task `service_time` metric for time through receipt of the complete response,
and `esql_response_bytes` for the decompressed HTTP response body size, not bytes transferred
over the network. The latter is stored in
Rally's raw metrics store (`rally-metrics-*`), not its aggregate results (`rally-results-*`)
or standard summary. `processing_time` also includes client-side parsing, but is not
a like-for-like decode comparison: Rally selectively parses JSON, while the
Elasticsearch Python client fully decodes Arrow into a PyArrow table. PyArrow is
a Rally dependency rather than a track dependency.
