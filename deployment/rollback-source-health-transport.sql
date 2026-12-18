-- Disable scanner/dashboard opt-in first, then review and run manually.
BEGIN;
DROP TABLE ajob_scan_coverage.scan_window;
DROP SCHEMA ajob_scan_coverage;
DROP ROLE ajob_coverage_reader;
DROP ROLE ajob_coverage_writer;
COMMIT;
