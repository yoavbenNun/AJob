-- Operator-only, not in src/storage/migrations or invoked by deployment.
-- First run must be reviewed on disposable PostgreSQL. Apply as database admin.
BEGIN;

CREATE ROLE ajob_coverage_reader NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS;
CREATE ROLE ajob_coverage_writer NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS;
CREATE SCHEMA ajob_scan_coverage;
REVOKE ALL ON SCHEMA ajob_scan_coverage FROM PUBLIC;

-- All values are fixed types. Source IDs are independently assigned operational
-- labels, checked against the catalog frozen in this migration.
CREATE TABLE ajob_scan_coverage.scan_window (
    ring_slot SMALLINT PRIMARY KEY CHECK (ring_slot BETWEEN 0 AND 11),
    window_slot TIMESTAMPTZ NOT NULL CHECK (isfinite(window_slot)),
    completed INTEGER,
    expected INTEGER,
    deferred INTEGER,
    source_ids TEXT[] NOT NULL,
    source_states SMALLINT[] NOT NULL,
    raw_counts INTEGER[] NOT NULL,
    passed_counts INTEGER[] NOT NULL,
    new_counts INTEGER[] NOT NULL,
    CHECK (
        (completed IS NULL AND expected IS NULL AND deferred IS NULL)
        OR (completed IS NOT NULL AND expected IS NOT NULL
            AND expected BETWEEN 1 AND 128 AND completed BETWEEN 0 AND expected
            AND (deferred IS NULL OR deferred BETWEEN 0 AND expected - completed))
    ),
    CHECK (cardinality(source_ids) <= 128 AND array_position(source_ids, NULL) IS NULL),
    CHECK (source_ids <@ ARRAY[
        'source-01', 'source-02', 'source-03', 'source-04', 'source-05', 'source-06',
        'source-07', 'source-08', 'source-09', 'source-10', 'source-11', 'source-12',
        'source-13', 'source-14', 'source-15', 'source-16', 'source-17', 'source-18',
        'source-19', 'source-20', 'source-21', 'source-22', 'source-23', 'source-24',
        'source-25', 'source-26', 'source-27', 'source-28', 'source-29', 'source-30',
        'source-31', 'source-32', 'source-33', 'source-34', 'source-35', 'source-36',
        'source-37', 'source-38', 'source-39', 'source-40', 'source-41', 'source-42',
        'source-43', 'source-44', 'source-45', 'source-46', 'source-47', 'source-48',
        'source-49', 'source-50', 'source-51', 'source-52', 'source-53'
    ]::TEXT[]),
    CHECK (cardinality(source_states) = cardinality(source_ids)
        AND array_position(source_states, NULL) IS NULL
        AND 1 <= ALL(source_states) AND 4 >= ALL(source_states)),
    CHECK (cardinality(raw_counts) = cardinality(source_ids)
        AND 0 <= ALL(raw_counts) AND 10000000 >= ALL(raw_counts)),
    CHECK (cardinality(passed_counts) = cardinality(source_ids)
        AND 0 <= ALL(passed_counts) AND 10000000 >= ALL(passed_counts)),
    CHECK (cardinality(new_counts) = cardinality(source_ids)
        AND 0 <= ALL(new_counts) AND 10000000 >= ALL(new_counts))
);

ALTER TABLE ajob_scan_coverage.scan_window ENABLE ROW LEVEL SECURITY;
ALTER TABLE ajob_scan_coverage.scan_window FORCE ROW LEVEL SECURITY;
REVOKE ALL ON ajob_scan_coverage.scan_window FROM PUBLIC;
-- Explicitly remove grants on these new objects if project defaults add
-- Supabase's API roles. Do not alter default privileges or other schemas.
DO $$
DECLARE api_role TEXT;
BEGIN
    FOREACH api_role IN ARRAY ARRAY['anon', 'authenticated', 'service_role'] LOOP
        IF EXISTS (SELECT FROM pg_roles WHERE rolname = api_role) THEN
            EXECUTE format('REVOKE ALL ON SCHEMA ajob_scan_coverage FROM %I', api_role);
            EXECUTE format('REVOKE ALL ON ajob_scan_coverage.scan_window FROM %I', api_role);
        END IF;
    END LOOP;
END $$;

GRANT USAGE ON SCHEMA ajob_scan_coverage TO ajob_coverage_reader, ajob_coverage_writer;
GRANT SELECT ON ajob_scan_coverage.scan_window TO ajob_coverage_reader;
-- Writer SELECT is limited to this same operational table so a retry can
-- preserve counts from a completed source. No DELETE, TRUNCATE, or schema CREATE.
GRANT SELECT, INSERT, UPDATE ON ajob_scan_coverage.scan_window TO ajob_coverage_writer;
CREATE POLICY reader_select ON ajob_scan_coverage.scan_window FOR SELECT TO ajob_coverage_reader USING (true);
CREATE POLICY writer_select ON ajob_scan_coverage.scan_window FOR SELECT TO ajob_coverage_writer USING (true);
CREATE POLICY writer_insert ON ajob_scan_coverage.scan_window FOR INSERT TO ajob_coverage_writer WITH CHECK (true);
CREATE POLICY writer_update ON ajob_scan_coverage.scan_window FOR UPDATE TO ajob_coverage_writer USING (true) WITH CHECK (true);

-- No production login membership is assigned by this migration.
COMMIT;
