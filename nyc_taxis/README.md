## NYC taxis track

This track contains the rides that have been performed in yellow taxis in New York in 2015. It can be downloaded from http://www.nyc.gov/html/tlc/html/about/trip_record_data.shtml.

This has only been tested with the 2015 dump, but this should work with any dump of the yellow taxis, and should be easy to adapt to the green taxis.

Once downloaded, you can generate the mappings with:

```
python3 _tools/parse.py mappings
```

And the json documents  can be generated with:

```  
python3 _tools/parse.py json file_name.csv > documents.json
```

Finally the json docs can be compressed with:

```
bzip2 -k documents.json
```

### Example Document

```json
{
  "total_amount": 6.3,
  "improvement_surcharge": 0.3,
  "pickup_location": [
    -73.92259216308594,
    40.7545280456543
  ],
  "pickup_datetime": "2015-01-01 00:34:42",
  "trip_type": "1",
  "dropoff_datetime": "2015-01-01 00:38:34",
  "rate_code_id": "1",
  "tolls_amount": 0.0,
  "dropoff_location": [
    -73.91363525390625,
    40.76552200317383
  ],
  "passenger_count": 1,
  "fare_amount": 5.0,
  "extra": 0.5,
  "trip_distance": 0.88,
  "tip_amount": 0.0,
  "store_and_fwd_flag": "N",
  "payment_type": "2",
  "mta_tax": 0.5,
  "vendor_id": "2"
}
```

### Parameters

This track allows to overwrite the following parameters using `--track-params`:

* `bulk_size` (default: 10000)
* `bulk_indexing_clients` (default: 8): Number of clients that issue bulk indexing requests.
* `ingest_percentage` (default: 100): A number between 0 and 100 that defines how much of the document corpus should be ingested.
* `conflicts` (default: "random"): Type of id conflicts to simulate. Valid values are: 'sequential' (A document id is replaced with a document id with a sequentially increasing id), 'random' (A document id is replaced with a document id with a random other id).
* `conflict_probability` (default: 25): A number between 0 and 100 that defines the probability of id conflicts. Only used by the `update` challenge. Combining ``conflicts=sequential`` and ``conflict-probability=0`` makes Rally generate index ids by itself, instead of relying on Elasticsearch's [automatic id generation](https://www.elastic.co/guide/en/elasticsearch/reference/current/docs-index_.html#_automatic_id_generation).
* `on_conflict` (default: "index"): Whether to use an "index" or an "update" action when simulating an id conflict. Only used by the `update` challenge.
* `recency` (default: 0): A number between 0 and 1 that defines whether to bias towards more recent ids when simulating conflicts. See the [Rally docs](http://esrally.readthedocs.io/en/latest/track.html#bulk) for the full definition of this parameter. Only used by the `update` challenge.
* `number_of_replicas` (default: 0)
* `number_of_shards` (default: 1)
* `source_mode` (default: stored): Should the `_source` be `stored` to disk exactly as sent (the default), thrown away (`disabled`), or reconstructed on the fly (`synthetic`)
* `force_merge_max_num_segments` (default: unset): An integer specifying the max amount of segments the force-merge operation should use.
* `index_settings`: A list of index settings. Index settings defined elsewhere (e.g. `number_of_replicas`) need to be overridden explicitly.
* `cluster_health` (default: "green"): The minimum required cluster health.
* `error_level` (default: "non-fatal"): Available for bulk operations only to specify ignore-response-error-level.
* `detailed_results` (default: `false`): Adds additional [metadata](https://esrally.readthedocs.io/en/latest/track.html?highlight=detailed-results#meta-data) to challenges using the track `update` operation. Be aware using this option can add client side overhead due to the deserialization of API responses.
* `post_ingest_sleep` (default: false): Whether to pause after ingest and prior to subsequent operations.
* `post_ingest_sleep_duration` (default: 30): Sleep duration in seconds.
* `include_non_serverless_index_settings` (default: true for non-serverless clusters, false for serverless clusters): Whether to include non-serverless index settings.
* `include_force_merge` (default: true for non-serverless clusters, false for serverless clusters): Whether to include force merge operation.
* `include_target_throughput` (default: true for non-serverless clusters, false for serverless clusters): Whether to apply target throughput.

### Parameters specific to autoscale-v2 challenge

This challenge is intended for serverless index tier autoscaler testing. It consists of configurable number of steps provided with array parameters.
Note: `include_target_throughput` parameter is ignored in this challenge.

* `as_clients` (default: [8,16,32]): An array with the number of indexing clients to be used in each step.
* `as_warmup_time_periods` (default: [300,300,300]): An array with warm-up time period, in seconds, of every step.
* `as_time_periods` (default: [300,300,300]): An array with time period, in seconds, of every step.
* `as_target_throughputs` (default: [2,4,8]): An array with target throughput of each step, expressed in requests/s. Please use `bulk_size` parameter to translate this into docs/s. Target throughput is not configured if the values specified in this array are negative.

### Parameters specific to esql-into challenge

This challenge measures ES|QL `INTO` (`FROM nyc_taxis [| LIMIT n] | INTO nyc_into_dst`). It needs a snapshot build, where batch indexing is enabled. Every timed run includes the refresh `INTO` does when it finishes, so compare it with bulk indexing followed by a refresh.
Note: unlike the other challenges, it indexes the source `nyc_taxis` with 3 shards (`number_of_shards` default 3, not 1) and with `bulk_size` 5000 (not 10000).

* `into_rows` (default: 1000000 rows written per run, source sized by `ingest-percentage`): When set, the source holds exactly this many documents (`ingest-doc-count`), so the coordinator and data node placements write the same rows. It must be a multiple of `bulk_size` times `bulk_indexing_clients` (40,000 by default), otherwise Rally rejects it. When unset, including in `--test-mode`, the source is a percentage of the corpus rounded up to whole bulks per client, so it is slightly larger than the row count.
* `into_modes` (default: ["logsdb_columnar", "columnar", "logsdb", "standard"]): Index mode of the destination.
* `into_placement` (default: ["coordinator"]): `coordinator` writes from one driver on the coordinator (the `LIMIT` stops the pipeline from being pushed to the data nodes), `data_node` writes from one driver per slice on the data nodes.
* `into_warmup_runs` (default: 2) and `into_runs` (default: 3): Runs per mode and placement. Every run is its own task, and warm-up runs have `warmup` in their name.
* `into_dst_shards` (default: 3): Number of shards of the destination index.
* `into_include_geo` (default: false): Keep the two `geo_point` fields, which currently send the batch down the row path (elastic/elasticsearch#169412).
* `into_request_timeout` (default: 3600): Request timeout, in seconds, of the `INTO` queries.

### License

According to the [Open Data Law](https://opendata.cityofnewyork.us/open-data-law/) this data is available as public domain.
