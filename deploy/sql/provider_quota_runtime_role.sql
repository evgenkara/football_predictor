\set ON_ERROR_STOP on

-- Usage:
--   psql --set=quota_role=magicscore_provider_quota \
--        --set=quota_database=football_predictor \
--        --file deploy/sql/provider_quota_runtime_role.sql
-- Create the LOGIN role separately with an operator-supplied password.

REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA public FROM :"quota_role";
REVOKE ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA public FROM :"quota_role";
GRANT CONNECT ON DATABASE :"quota_database" TO :"quota_role";
GRANT USAGE ON SCHEMA public TO :"quota_role";

GRANT SELECT ON TABLE
    provider_data_provider,
    provider_data_providerendpoint,
    provider_data_providerquotapolicy
TO :"quota_role";

GRANT SELECT, INSERT, UPDATE ON TABLE
    provider_data_providerquotawindow,
    provider_data_providerrequestreservation,
    provider_data_providerquotadebit,
    provider_data_providerrequestmetric
TO :"quota_role";

GRANT USAGE, SELECT ON SEQUENCE
    provider_data_providerquotawindow_id_seq,
    provider_data_providerrequestreservation_id_seq,
    provider_data_providerquotadebit_id_seq,
    provider_data_providerrequestmetric_id_seq
TO :"quota_role";

-- Deliberately no football_*, predictions_* or provider RAW/identity DML grants.
