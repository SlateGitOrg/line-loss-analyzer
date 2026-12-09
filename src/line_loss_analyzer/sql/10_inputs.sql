-- Input tables. Timestamps are plant-local (no time zone, no DST change in the window);
-- durations are in seconds; ideal rates are units per minute.

CREATE OR REPLACE TABLE state_events (
    line_id     VARCHAR   NOT NULL,
    ts          TIMESTAMP NOT NULL,
    state       VARCHAR   NOT NULL CHECK (state IN ('RUNNING', 'STOPPED', 'IDLE')),
    reason_code VARCHAR
);

CREATE OR REPLACE TABLE reason_codes (
    code     VARCHAR NOT NULL,
    category VARCHAR NOT NULL
        CHECK (category IN ('breakdown', 'changeover', 'adjustment', 'starved', 'blocked'))
);

CREATE OR REPLACE TABLE planned_downtime (
    line_id  VARCHAR   NOT NULL,
    start_ts TIMESTAMP NOT NULL,
    end_ts   TIMESTAMP NOT NULL,
    kind     VARCHAR   NOT NULL CHECK (kind IN ('break', 'planned_maintenance', 'no_orders'))
);

CREATE OR REPLACE TABLE shifts (
    shift_id VARCHAR   NOT NULL,
    start_ts TIMESTAMP NOT NULL,
    end_ts   TIMESTAMP NOT NULL
);

CREATE OR REPLACE TABLE counter_reads (
    line_id        VARCHAR   NOT NULL,
    ts             TIMESTAMP NOT NULL,
    total_counter  BIGINT    NOT NULL,
    reject_counter BIGINT    NOT NULL
);

CREATE OR REPLACE TABLE production_orders (
    line_id  VARCHAR   NOT NULL,
    order_id VARCHAR   NOT NULL,
    sku      VARCHAR   NOT NULL,
    start_ts TIMESTAMP NOT NULL,
    end_ts   TIMESTAMP NOT NULL
);

CREATE OR REPLACE TABLE skus (
    sku               VARCHAR       NOT NULL,
    ideal_rate_per_min DECIMAL(18, 6) NOT NULL
);
