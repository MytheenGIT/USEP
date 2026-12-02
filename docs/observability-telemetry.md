# Telemetry: traces, logs and metrics to S3

Traces, logs and metrics are sent with OpenTelemetry to an OTLP collector. The collector writes them to S3 as gzip-compressed OTLP JSON, in hourly folders.

## Layout

```
s3://<bucket>/observability/otel/traces/year=YYYY/month=MM/day=DD/hour=HH/traces_*.json.gz
s3://<bucket>/observability/otel/logs/year=YYYY/month=MM/day=DD/hour=HH/logs_*.json.gz
s3://<bucket>/observability/otel/metrics/year=YYYY/month=MM/day=DD/hour=HH/metrics_*.json.gz
```

The bucket, region, prefixes and 90-day retention are in `observability/config/telemetry-storage.yaml`. `observability/tools/apply_s3_lifecycle.py` applies the retention as S3 lifecycle rules.

## Code

- `src/usep/observability/telemetry.py`: `setup(service, version, component, environment)` installs the tracer, meter and logger providers and returns a shutdown function. Exports go to `OTEL_EXPORTER_OTLP_ENDPOINT`.
- `log.py`: the JSON log formatter and the redacting OTLP log handler. Only allow-listed fields leave the process, and sensitive values are withheld.
- `metrics.py`: the metric catalogue. Each metric has a fixed label set and rejects identifier labels.
- `context.py`, `propagation.py`, `serverless.py`: request context, trace propagation and flushing on return.
- `observability/otel-collector.yaml`: the collector pipelines. Traces use tail sampling. The S3 exporters write each signal to its prefix.
- `src/usep/ingestion/sensitive/detector.py` and `src/usep/core/errors.py`: the sensitive-data detector and error helpers the telemetry code uses.

## Run it locally

Start an S3-compatible endpoint and a collector that writes to it. `observability/config/otel-collector.local.yaml` points the S3 exporters at a container named `usep-local-s3`. `observability/tools/local_s3.py` runs an in-memory S3 endpoint with the bucket created.

Send test telemetry, then check what reached S3:

```bash
OTEL_EXPORTER_OTLP_ENDPOINT=http://127.0.0.1:14317 DEPLOY_ENV=poc python observability/tools/send_test_telemetry.py
# wait about 45 seconds: traces are held for 30 seconds by tail sampling
python observability/tools/check_s3_telemetry.py --endpoint http://127.0.0.1:4566
```

Against AWS, omit `--endpoint` and use AWS credentials from the environment.

## Tests

```bash
python -m pytest tests/unit/observability -q
```
