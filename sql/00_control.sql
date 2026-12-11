CREATE SCHEMA IF NOT EXISTS control;
CREATE SCHEMA IF NOT EXISTS bronze;
CREATE SCHEMA IF NOT EXISTS silver;
CREATE SCHEMA IF NOT EXISTS gold;

-- Current state of every source file the pipeline knows about: one row per source-period.
CREATE TABLE IF NOT EXISTS control.load_control (
    source          VARCHAR NOT NULL,
    period          VARCHAR NOT NULL,   -- YYYY-MM for trips, YYYY for weather, 'static' for reference
    role            VARCHAR NOT NULL,   -- window (feeds the warehouse) | fixture (profiling evidence only)
    file_url        VARCHAR NOT NULL,
    local_path      VARCHAR,
    etag            VARCHAR,
    content_length  BIGINT,
    sha256          VARCHAR,
    row_count       BIGINT,
    status          VARCHAR NOT NULL,   -- loaded | quarantined (contract failure) | not_published | failed
    loaded_at       TIMESTAMP NOT NULL,
    PRIMARY KEY (source, period)
);

-- Append-only history of every load attempt, including skips and restatements.
CREATE SEQUENCE IF NOT EXISTS control.load_log_seq;
CREATE TABLE IF NOT EXISTS control.load_log (
    load_id         BIGINT DEFAULT nextval('control.load_log_seq') PRIMARY KEY,
    source          VARCHAR NOT NULL,
    period          VARCHAR NOT NULL,
    action          VARCHAR NOT NULL,   -- initial | restated | unchanged | not_published | failed
    etag            VARCHAR,
    sha256          VARCHAR,
    row_count       BIGINT,
    message         VARCHAR,
    logged_at       TIMESTAMP NOT NULL
);

-- One row per column per landed file; shows exactly when a column (e.g. cbd_congestion_fee) appears.
CREATE TABLE IF NOT EXISTS control.schema_inventory (
    source          VARCHAR NOT NULL,
    period          VARCHAR NOT NULL,
    column_position INTEGER NOT NULL,
    column_name     VARCHAR NOT NULL,
    data_type       VARCHAR NOT NULL,
    observed_at     TIMESTAMP NOT NULL,
    PRIMARY KEY (source, period, column_name)
);

-- Data contract: the columns each source is expected to deliver. Rows live in 01_contract.sql.
CREATE TABLE IF NOT EXISTS control.schema_contract (
    source          VARCHAR NOT NULL,
    column_name     VARCHAR NOT NULL,   -- compared case-insensitively
    required        BOOLEAN NOT NULL,   -- missing required column => file quarantined
    note            VARCHAR,
    PRIMARY KEY (source, column_name)
);

-- Result of checking each landed file against the contract.
CREATE TABLE IF NOT EXISTS control.contract_results (
    source          VARCHAR NOT NULL,
    period          VARCHAR NOT NULL,
    column_name     VARCHAR NOT NULL,
    issue           VARCHAR NOT NULL,   -- missing_required | missing_optional | new_column
    severity        VARCHAR NOT NULL,   -- fail | info | warn
    checked_at      TIMESTAMP NOT NULL,
    PRIMARY KEY (source, period, column_name)
);
