-- Daily rollup of metrics for the 13-month retention class (decision 4; HLD Table 9; OBS 8). One row per
-- metric, label set and day. Written by usep.observability.rollup from Prometheus, upserted on that key; never deleted.
CREATE TABLE IF NOT EXISTS metric_daily (
    day     date             NOT NULL,
    metric  text             NOT NULL,
    labels  jsonb            NOT NULL DEFAULT '{}'::jsonb,
    value   double precision NOT NULL,
    PRIMARY KEY (day, metric, labels)
);
CREATE INDEX IF NOT EXISTS metric_daily_metric_day_idx ON metric_daily (metric, day);
