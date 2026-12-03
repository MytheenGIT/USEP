-- The platform's data model, as in the workbook "Ingestion DataModel.xlsx". Lives in the esl schema.
-- docker-compose's db-init service runs this at every start. Every statement is safe to run again:
-- CREATE ... IF NOT EXISTS and seed rows with ON CONFLICT DO NOTHING.
-- Lookup tables come first so the foreign keys below them resolve.

CREATE SCHEMA IF NOT EXISTS esl;
SET search_path TO esl;
-- Every id is a UUID. The application generates UUID v7; the default covers rows inserted by hand and the seeds below.

CREATE TABLE IF NOT EXISTS tenant (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    t_name TEXT NOT NULL,
    t_address TEXT,
    t_website TEXT,
    t_logo TEXT
);

CREATE TABLE IF NOT EXISTS groups (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    role_type TEXT NOT NULL UNIQUE
);

CREATE TABLE IF NOT EXISTS status (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    type TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS connector_type (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    type TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS trace_type (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    type TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS schedule_type (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    st_type TEXT NOT NULL UNIQUE
);

CREATE TABLE IF NOT EXISTS config_type (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    config_type TEXT NOT NULL UNIQUE,
    config_type_description TEXT,
    config_type_field TEXT
);

CREATE TABLE IF NOT EXISTS avatar (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    avatar TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS users (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_firstname TEXT NOT NULL,
    user_lastname TEXT NOT NULL,
    user_image TEXT,
    user_tenant_id UUID NOT NULL REFERENCES tenant(id),
    user_email TEXT NOT NULL UNIQUE,
    user_phone_no TEXT,
    user_theme TEXT NOT NULL CHECK (user_theme IN ('dark', 'light', 'system')),
    user_role UUID NOT NULL REFERENCES groups(id),
    user_password TEXT NOT NULL  -- a password hash, never the password
);

CREATE TABLE IF NOT EXISTS connector (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    connector_status_name TEXT NOT NULL REFERENCES status(type),
    connector_type_id UUID NOT NULL REFERENCES connector_type(id),
    connector_password TEXT,  -- encrypted token, never plain text
    connector_url TEXT,
    connector_project_id TEXT,
    connector_query TEXT,
    connector_user_email TEXT,
    connector_repo_list TEXT[],
    connector_tenant_id UUID NOT NULL REFERENCES tenant(id)
);

CREATE TABLE IF NOT EXISTS connector_activity (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    connector_id UUID NOT NULL REFERENCES connector(id),
    connector_activity_start_time TIMESTAMPTZ NOT NULL,
    connector_activity_endtime TIMESTAMPTZ,
    connector_activity_size BIGINT,
    connector_activity_hash_key TEXT,  -- hash of the raw JSON written to S3
    connector_activity_has_error BOOLEAN NOT NULL DEFAULT FALSE,
    connector_activity_sync_type_id UUID REFERENCES schedule_type(id),  -- FULL_DATA_INGESTION or DELTA_INGESTION
    connector_activity_cursor JSONB,  -- where a DELTA run stopped, per scope; read by the next delta run
    connector_activity_executed_start_time TIMESTAMPTZ,
    connector_activity_executed_end_time TIMESTAMPTZ,
    connector_activity_status_name TEXT NOT NULL REFERENCES status(type),
    connector_activity_message TEXT,  -- error message when the run failed
    connector_activity_executed_by UUID REFERENCES users(id)  -- empty for scheduler runs
);

CREATE TABLE IF NOT EXISTS configuration (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    configuration_connector_id UUID NOT NULL REFERENCES connector(id),
    configuration_user_id UUID NOT NULL REFERENCES users(id),
    configuration_config_type_field_value TEXT,
    configuration_config_type_field UUID NOT NULL REFERENCES config_type(id)
);

CREATE TABLE IF NOT EXISTS schedule (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    scheduler_configuration_id UUID NOT NULL REFERENCES configuration(id),
    scheduler_configuration_id_value TEXT,
    scheduler_st_type UUID NOT NULL REFERENCES schedule_type(id)
);

CREATE TABLE IF NOT EXISTS audit_log (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    created_by UUID REFERENCES users(id),
    last_update_by UUID REFERENCES users(id),
    last_update_date TIMESTAMPTZ,
    tenant_id UUID NOT NULL REFERENCES tenant(id),
    trace_type UUID REFERENCES trace_type(id),
    trace_id UUID,
    details TEXT,  -- PASSED with the type, or FAILED with the message from the system
    version TEXT NOT NULL DEFAULT '1.0.0',
    prev_hash TEXT,  -- hash of the previous event in the same trace (the chain)
    hash TEXT  -- SHA-256 over prev_hash and this event's canonical body
);

CREATE TABLE IF NOT EXISTS normalization (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    normalize_connector_activity_id UUID NOT NULL REFERENCES connector_activity(id),
    normalize_status_name TEXT NOT NULL REFERENCES status(type),
    normalize_details TEXT,
    normalize_size BIGINT,
    normalize_startdate TIMESTAMPTZ,
    normalize_enddate TIMESTAMPTZ,
    normalize_hashkey TEXT  -- hash over the sorted per-file hashes of one run
);

-- audit_log is append-only: no UPDATE or DELETE, even for the table owner.
CREATE OR REPLACE FUNCTION audit_log_append_only() RETURNS trigger AS $$
BEGIN RAISE EXCEPTION 'audit_log is append-only'; END; $$ LANGUAGE plpgsql;
DROP TRIGGER IF EXISTS audit_log_append_only ON audit_log;
CREATE TRIGGER audit_log_append_only BEFORE UPDATE OR DELETE ON audit_log
    FOR EACH ROW EXECUTE FUNCTION audit_log_append_only();

-- Seed rows. Values the workbook names; ADO is added because the app has an Azure DevOps connector.
INSERT INTO groups (role_type) VALUES ('ADMIN') ON CONFLICT (role_type) DO NOTHING;
INSERT INTO status (type, name) VALUES
    ('PASSED', 'Passed'),
    ('FAILED', 'Failed'),
    ('IN_PROGRESS', 'In progress')
ON CONFLICT (type) DO NOTHING;
INSERT INTO connector_type (type, name) VALUES
    ('JIRA', 'Jira'),
    ('CONFLUENCE', 'Confluence'),
    ('FIGMA', 'Figma'),
    ('GITLAB', 'GitLab'),
    ('GITHUB', 'GitHub'),
    ('SERVICE_NOW', 'ServiceNow'),
    ('ADO', 'Azure DevOps')
ON CONFLICT (type) DO NOTHING;
INSERT INTO schedule_type (st_type) VALUES ('FULL_DATA_INGESTION'), ('DELTA_INGESTION')
ON CONFLICT (st_type) DO NOTHING;
INSERT INTO config_type (config_type) VALUES ('INGESTION'), ('LLM'), ('DATA')
ON CONFLICT (config_type) DO NOTHING;
