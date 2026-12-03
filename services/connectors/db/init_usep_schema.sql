-- USEP ingestion database: the one place the schema is defined (PostgreSQL 13+).
-- Source of the data-model tables: "USEP Ingestion Database: data model" (Connector sheet).
-- Run at app startup by db.base.create_tables. Also runnable by hand:
--   psql "$DATABASE_URL" -1 -v ON_ERROR_STOP=1 -f init_usep_schema.sql   (-1 = one transaction)
--
-- Safe to re-run. Creates missing tables, adds missing columns, keys, NOT NULL and seed rows.
-- Never drops, renames or retypes anything. Every id is a UUID v7 (project rule).
-- Known limit: an existing table with an old integer id column is not converted, so its foreign keys
-- fail and startup stops with an error. shortcut: drop the old tables by hand, then start again.

SET LOCAL client_min_messages = warning;  -- silences "already exists, skipping" notices on re-runs

-- UUID v7: 48-bit millisecond timestamp, then random bits, so ids sort by creation time.
-- The built-in uuidv7() needs PostgreSQL 18; this script supports 13+.
CREATE OR REPLACE FUNCTION usep_uuid_v7() RETURNS uuid LANGUAGE sql VOLATILE AS $$
    SELECT encode(
        set_bit(set_bit(
            overlay(uuid_send(gen_random_uuid())
                    PLACING substring(int8send(floor(extract(epoch FROM clock_timestamp()) * 1000)::bigint) FROM 3)
                    FROM 1 FOR 6),
        52, 1), 53, 1),
        'hex')::uuid
$$;

-- Adds a named constraint only when no constraint with that name exists on the table.
CREATE OR REPLACE PROCEDURE usep_add_constraint(tbl text, cname text, ddl text)
LANGUAGE plpgsql AS $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid = tbl::regclass AND conname = cname) THEN
        EXECUTE format('ALTER TABLE %I ADD CONSTRAINT %I %s', tbl, cname, ddl);
    END IF;
END
$$;

-- ============================================================================
-- 1. Data-model tables (Connector sheet). Each starts with its id so every table exists before a
--    foreign key points at it. Columns follow in section 2.
-- ============================================================================
CREATE TABLE IF NOT EXISTS tenant             (id uuid PRIMARY KEY DEFAULT usep_uuid_v7());
CREATE TABLE IF NOT EXISTS groups             (id uuid PRIMARY KEY DEFAULT usep_uuid_v7());
CREATE TABLE IF NOT EXISTS users              (id uuid PRIMARY KEY DEFAULT usep_uuid_v7());
CREATE TABLE IF NOT EXISTS status             (id uuid PRIMARY KEY DEFAULT usep_uuid_v7());
CREATE TABLE IF NOT EXISTS connector_type     (id uuid PRIMARY KEY DEFAULT usep_uuid_v7());
CREATE TABLE IF NOT EXISTS connector          (id uuid PRIMARY KEY DEFAULT usep_uuid_v7());
CREATE TABLE IF NOT EXISTS connector_activity (id uuid PRIMARY KEY DEFAULT usep_uuid_v7());
CREATE TABLE IF NOT EXISTS normalize          (id uuid PRIMARY KEY DEFAULT usep_uuid_v7());
CREATE TABLE IF NOT EXISTS config_type        (id uuid PRIMARY KEY DEFAULT usep_uuid_v7());
CREATE TABLE IF NOT EXISTS configuration      (id uuid PRIMARY KEY DEFAULT usep_uuid_v7());
CREATE TABLE IF NOT EXISTS schedule_type      (id uuid PRIMARY KEY DEFAULT usep_uuid_v7());
CREATE TABLE IF NOT EXISTS schedule           (id uuid PRIMARY KEY DEFAULT usep_uuid_v7());
CREATE TABLE IF NOT EXISTS trace_type         (id uuid PRIMARY KEY DEFAULT usep_uuid_v7());
CREATE TABLE IF NOT EXISTS audit_log          (id uuid PRIMARY KEY DEFAULT usep_uuid_v7());
CREATE TABLE IF NOT EXISTS avatar             (id uuid PRIMARY KEY DEFAULT usep_uuid_v7());

-- ============================================================================
-- 2. Columns. Adds any column that is missing from an existing table.
-- ============================================================================
ALTER TABLE tenant ADD COLUMN IF NOT EXISTS t_name text, ADD COLUMN IF NOT EXISTS t_address text,
    ADD COLUMN IF NOT EXISTS t_website text, ADD COLUMN IF NOT EXISTS t_logo text;

ALTER TABLE groups ADD COLUMN IF NOT EXISTS role_type text;

ALTER TABLE users ADD COLUMN IF NOT EXISTS user_firstname text, ADD COLUMN IF NOT EXISTS user_lastname text,
    ADD COLUMN IF NOT EXISTS user_image text, ADD COLUMN IF NOT EXISTS user_tenant_id uuid,
    ADD COLUMN IF NOT EXISTS user_email text, ADD COLUMN IF NOT EXISTS user_phone_no text,
    ADD COLUMN IF NOT EXISTS user_theme text NOT NULL DEFAULT 'system',
    ADD COLUMN IF NOT EXISTS user_role uuid,
    ADD COLUMN IF NOT EXISTS user_password text;  -- a password hash, never the password; null for the console's built-in admin

ALTER TABLE status ADD COLUMN IF NOT EXISTS type text, ADD COLUMN IF NOT EXISTS name text;

ALTER TABLE connector_type ADD COLUMN IF NOT EXISTS type text, ADD COLUMN IF NOT EXISTS name text;

ALTER TABLE connector ADD COLUMN IF NOT EXISTS connector_status_name text,
    ADD COLUMN IF NOT EXISTS connector_type_id uuid, ADD COLUMN IF NOT EXISTS connector_password text,  -- encrypted by the app
    ADD COLUMN IF NOT EXISTS connector_url text, ADD COLUMN IF NOT EXISTS connector_project_id text,
    ADD COLUMN IF NOT EXISTS connector_query text, ADD COLUMN IF NOT EXISTS connector_user_email text,
    ADD COLUMN IF NOT EXISTS connector_repo_list text[] NOT NULL DEFAULT '{}',
    ADD COLUMN IF NOT EXISTS connector_tenant_id uuid;

ALTER TABLE connector_activity ADD COLUMN IF NOT EXISTS connector_id uuid,
    ADD COLUMN IF NOT EXISTS connector_activity_start_time timestamptz,
    ADD COLUMN IF NOT EXISTS connector_activity_endtime timestamptz,
    ADD COLUMN IF NOT EXISTS connector_activity_size bigint,
    ADD COLUMN IF NOT EXISTS connector_activity_hash_key text,
    ADD COLUMN IF NOT EXISTS connector_activity_executed_start_time timestamptz,
    ADD COLUMN IF NOT EXISTS connector_activity_executed_end_time timestamptz,
    ADD COLUMN IF NOT EXISTS connector_activity_status_name text NOT NULL DEFAULT 'IN_PROGRESS',
    ADD COLUMN IF NOT EXISTS connector_activity_details text,
    ADD COLUMN IF NOT EXISTS connector_activity_executed_by uuid,
    ADD COLUMN IF NOT EXISTS normalize_hashkey text;

ALTER TABLE normalize ADD COLUMN IF NOT EXISTS normalize_connector_activity_id uuid,
    ADD COLUMN IF NOT EXISTS status text, ADD COLUMN IF NOT EXISTS normalize_details text,
    ADD COLUMN IF NOT EXISTS normalize_size bigint, ADD COLUMN IF NOT EXISTS normalize_startdate timestamptz,
    ADD COLUMN IF NOT EXISTS normalize_enddate timestamptz, ADD COLUMN IF NOT EXISTS normalize_hashkey text;

ALTER TABLE config_type ADD COLUMN IF NOT EXISTS config_type text,
    ADD COLUMN IF NOT EXISTS config_type_description text, ADD COLUMN IF NOT EXISTS config_type_field text;

ALTER TABLE configuration ADD COLUMN IF NOT EXISTS configuration_connector_id uuid,
    ADD COLUMN IF NOT EXISTS configuration_user_id uuid,
    ADD COLUMN IF NOT EXISTS configuration_config_type_field_value text,
    ADD COLUMN IF NOT EXISTS configuration_config_type_field uuid;

ALTER TABLE schedule_type ADD COLUMN IF NOT EXISTS st_type text;

ALTER TABLE schedule ADD COLUMN IF NOT EXISTS scheduler_configuration_id uuid,
    ADD COLUMN IF NOT EXISTS scheduler_configuration_id_value text, ADD COLUMN IF NOT EXISTS scheduler_st_type uuid;

ALTER TABLE trace_type ADD COLUMN IF NOT EXISTS type text, ADD COLUMN IF NOT EXISTS name text;

-- audit_log: the sheet's audit entries, and also the hash-chained trail the app writes (one chain per trace).
ALTER TABLE audit_log ADD COLUMN IF NOT EXISTS created_at timestamptz NOT NULL DEFAULT now(),
    ADD COLUMN IF NOT EXISTS created_by uuid, ADD COLUMN IF NOT EXISTS last_update_by uuid,
    ADD COLUMN IF NOT EXISTS last_update_date timestamptz,
    ADD COLUMN IF NOT EXISTS tenant_id uuid, ADD COLUMN IF NOT EXISTS trace_type uuid,
    ADD COLUMN IF NOT EXISTS trace_id uuid,
    ADD COLUMN IF NOT EXISTS details jsonb,
    ADD COLUMN IF NOT EXISTS version text NOT NULL DEFAULT '1.0.0',  -- the data model version the entry was written under
    ADD COLUMN IF NOT EXISTS source varchar(32), ADD COLUMN IF NOT EXISTS action varchar(64),
    ADD COLUMN IF NOT EXISTS status varchar(32), ADD COLUMN IF NOT EXISTS app_version varchar(32),
    ADD COLUMN IF NOT EXISTS prev_hash varchar(64), ADD COLUMN IF NOT EXISTS hash varchar(64);

ALTER TABLE avatar ADD COLUMN IF NOT EXISTS avatar text;

-- ============================================================================
-- 3. Unique values (the diagram's UK). Added before the foreign keys that point at them.
-- ============================================================================
CALL usep_add_constraint('groups',         'uq_groups_role_type',        'UNIQUE (role_type)');
CALL usep_add_constraint('users',          'uq_users_user_email',        'UNIQUE (user_email)');
CALL usep_add_constraint('status',         'uq_status_type',             'UNIQUE (type)');
CALL usep_add_constraint('connector_type', 'uq_connector_type_type',     'UNIQUE (type)');
CALL usep_add_constraint('config_type',    'uq_config_type_config_type', 'UNIQUE (config_type)');
CALL usep_add_constraint('schedule_type',  'uq_schedule_type_st_type',   'UNIQUE (st_type)');
CALL usep_add_constraint('trace_type',     'uq_trace_type_type',         'UNIQUE (type)');
CALL usep_add_constraint('users', 'ck_users_user_theme', $c$CHECK (user_theme IN ('dark', 'light', 'system'))$c$);

-- ============================================================================
-- 4. Foreign keys. Optional links (|o in the diagram) are nullable; required links (||) are NOT NULL.
-- ============================================================================
CALL usep_add_constraint('users', 'fk_users_tenant', 'FOREIGN KEY (user_tenant_id) REFERENCES tenant (id)');
CALL usep_add_constraint('users', 'fk_users_role', 'FOREIGN KEY (user_role) REFERENCES groups (id)');

CALL usep_add_constraint('connector', 'fk_connector_status', 'FOREIGN KEY (connector_status_name) REFERENCES status (type)');
CALL usep_add_constraint('connector', 'fk_connector_type', 'FOREIGN KEY (connector_type_id) REFERENCES connector_type (id)');
CALL usep_add_constraint('connector', 'fk_connector_tenant', 'FOREIGN KEY (connector_tenant_id) REFERENCES tenant (id)');

CALL usep_add_constraint('connector_activity', 'fk_connector_activity_connector', 'FOREIGN KEY (connector_id) REFERENCES connector (id)');
CALL usep_add_constraint('connector_activity', 'fk_connector_activity_status', 'FOREIGN KEY (connector_activity_status_name) REFERENCES status (type)');
CALL usep_add_constraint('connector_activity', 'fk_connector_activity_executed_by', 'FOREIGN KEY (connector_activity_executed_by) REFERENCES users (id)');

CALL usep_add_constraint('normalize', 'fk_normalize_connector_activity', 'FOREIGN KEY (normalize_connector_activity_id) REFERENCES connector_activity (id)');
CALL usep_add_constraint('normalize', 'fk_normalize_status', 'FOREIGN KEY (status) REFERENCES status (type)');

CALL usep_add_constraint('configuration', 'fk_configuration_connector', 'FOREIGN KEY (configuration_connector_id) REFERENCES connector (id)');
CALL usep_add_constraint('configuration', 'fk_configuration_user', 'FOREIGN KEY (configuration_user_id) REFERENCES users (id)');
CALL usep_add_constraint('configuration', 'fk_configuration_config_type', 'FOREIGN KEY (configuration_config_type_field) REFERENCES config_type (id)');

CALL usep_add_constraint('schedule', 'fk_schedule_configuration', 'FOREIGN KEY (scheduler_configuration_id) REFERENCES configuration (id)');
CALL usep_add_constraint('schedule', 'fk_schedule_schedule_type', 'FOREIGN KEY (scheduler_st_type) REFERENCES schedule_type (id)');

CALL usep_add_constraint('audit_log', 'fk_audit_log_tenant', 'FOREIGN KEY (tenant_id) REFERENCES tenant (id)');
CALL usep_add_constraint('audit_log', 'fk_audit_log_trace_type', 'FOREIGN KEY (trace_type) REFERENCES trace_type (id)');
CALL usep_add_constraint('audit_log', 'fk_audit_log_created_by', 'FOREIGN KEY (created_by) REFERENCES users (id)');
CALL usep_add_constraint('audit_log', 'fk_audit_log_last_update_by', 'FOREIGN KEY (last_update_by) REFERENCES users (id)');

-- Required links (||) and required values are NOT NULL. SET NOT NULL is a no-op when already set.
-- connector.connector_status_name stays nullable: the registry does not set it yet (see the registry docstring).
ALTER TABLE groups ALTER COLUMN role_type SET NOT NULL;
ALTER TABLE tenant ALTER COLUMN t_name SET NOT NULL;
ALTER TABLE users ALTER COLUMN user_firstname SET NOT NULL, ALTER COLUMN user_email SET NOT NULL,
    ALTER COLUMN user_tenant_id SET NOT NULL, ALTER COLUMN user_role SET NOT NULL;
ALTER TABLE status ALTER COLUMN type SET NOT NULL, ALTER COLUMN name SET NOT NULL;
ALTER TABLE connector_type ALTER COLUMN type SET NOT NULL, ALTER COLUMN name SET NOT NULL;
ALTER TABLE connector ALTER COLUMN connector_type_id SET NOT NULL, ALTER COLUMN connector_tenant_id SET NOT NULL;
ALTER TABLE connector_activity ALTER COLUMN connector_id SET NOT NULL;
ALTER TABLE normalize ALTER COLUMN normalize_connector_activity_id SET NOT NULL;
ALTER TABLE config_type ALTER COLUMN config_type SET NOT NULL;
ALTER TABLE configuration ALTER COLUMN configuration_connector_id SET NOT NULL;
ALTER TABLE schedule ALTER COLUMN scheduler_configuration_id SET NOT NULL;
ALTER TABLE schedule_type ALTER COLUMN st_type SET NOT NULL;
ALTER TABLE trace_type ALTER COLUMN type SET NOT NULL, ALTER COLUMN name SET NOT NULL;
ALTER TABLE audit_log ALTER COLUMN tenant_id SET NOT NULL, ALTER COLUMN created_at SET NOT NULL,
    ALTER COLUMN details SET NOT NULL, ALTER COLUMN source SET NOT NULL, ALTER COLUMN action SET NOT NULL,
    ALTER COLUMN status SET NOT NULL, ALTER COLUMN app_version SET NOT NULL, ALTER COLUMN hash SET NOT NULL;
ALTER TABLE avatar ALTER COLUMN avatar SET NOT NULL;

-- ============================================================================
-- 5. Seed rows for the lookup tables. Re-running adds nothing that already exists.
-- ============================================================================
INSERT INTO groups (role_type) VALUES ('ADMIN') ON CONFLICT (role_type) DO NOTHING;

INSERT INTO status (type, name) VALUES
    ('PASSED', 'Passed'), ('FAILED', 'Failed'), ('IN_PROGRESS', 'In progress')
ON CONFLICT (type) DO NOTHING;

INSERT INTO connector_type (type, name) VALUES
    ('JIRA', 'Jira'), ('CONFLUENCE', 'Confluence'), ('FIGMA', 'Figma'), ('GITLAB', 'GitLab'),
    ('GITHUB', 'GitHub'), ('SERVICENOW', 'ServiceNow'), ('ADO', 'Azure DevOps')
ON CONFLICT (type) DO NOTHING;

-- The sheet writes these as "FULL DATA INGESTION" and "DELTA INGESTION"; the code uses the underscore form.
INSERT INTO schedule_type (st_type) VALUES ('FULL_DATA_INGESTION'), ('DELTA_INGESTION') ON CONFLICT (st_type) DO NOTHING;

INSERT INTO config_type (config_type) VALUES ('INGESTION'), ('LLM'), ('DATA') ON CONFLICT (config_type) DO NOTHING;

INSERT INTO trace_type (type, name) VALUES ('CONNECTOR_ACTIVITY', 'Connector activity') ON CONFLICT (type) DO NOTHING;

-- ============================================================================
-- 6. Indexes and the append-only audit trail.
-- ============================================================================
CREATE INDEX IF NOT EXISTS ix_connector_activity_connector_id ON connector_activity (connector_id);
CREATE INDEX IF NOT EXISTS ix_normalize_connector_activity_id ON normalize (normalize_connector_activity_id);
CREATE INDEX IF NOT EXISTS ix_audit_log_tenant_id ON audit_log (tenant_id);
CREATE INDEX IF NOT EXISTS ix_audit_log_trace_id ON audit_log (trace_id);
CREATE INDEX IF NOT EXISTS ix_audit_log_trace ON audit_log (trace_type, trace_id);

-- Append-only (spec 7.5): refuse UPDATE and DELETE on the audit log, even for the table owner.
CREATE OR REPLACE FUNCTION audit_log_append_only() RETURNS trigger AS $$
BEGIN RAISE EXCEPTION 'audit_log is append-only'; END;
$$ LANGUAGE plpgsql;
DROP TRIGGER IF EXISTS audit_log_append_only ON audit_log;
CREATE TRIGGER audit_log_append_only BEFORE UPDATE OR DELETE ON audit_log
    FOR EACH ROW EXECUTE FUNCTION audit_log_append_only();

-- ============================================================================
-- 7. Pipeline tables: written by the ingestion code (db/models.py queries them). Created whole,
--    since the app owns them.
-- ============================================================================
CREATE TABLE IF NOT EXISTS ingestion_sync_runs (
    id uuid PRIMARY KEY DEFAULT usep_uuid_v7(),
    tenant_id uuid,
    connector_activity_id varchar(64),
    source varchar(32) NOT NULL,
    status varchar(16) NOT NULL,
    started_at timestamptz NOT NULL,
    finished_at timestamptz NOT NULL,
    documents_count integer NOT NULL DEFAULT 0,
    cursor text,
    errors jsonb NOT NULL DEFAULT '[]'
);
CREATE INDEX IF NOT EXISTS ix_ingestion_sync_runs_tenant_id ON ingestion_sync_runs (tenant_id);
CREATE INDEX IF NOT EXISTS ix_ingestion_sync_runs_connector_activity_id ON ingestion_sync_runs (connector_activity_id);
CREATE INDEX IF NOT EXISTS ix_ingestion_sync_runs_source ON ingestion_sync_runs (source);

CREATE TABLE IF NOT EXISTS raw_object (
    tenant_id uuid NOT NULL,
    source varchar(32) NOT NULL,
    object_type varchar(64) NOT NULL,
    object_id varchar(512) NOT NULL,
    content_hash varchar(64) NOT NULL,
    scope_id text NOT NULL,
    object_key text NOT NULL,
    byte_size integer NOT NULL,
    connector_activity_id uuid NOT NULL,
    imported_at timestamptz NOT NULL,
    published_at timestamptz,
    wrapped_dek bytea,
    kek_id varchar(128) NOT NULL,
    tombstoned_at timestamptz,
    first_seen_extra_at timestamptz,
    PRIMARY KEY (tenant_id, source, object_type, object_id, content_hash)
);
CREATE INDEX IF NOT EXISTS ix_raw_object_scope_id ON raw_object (scope_id);

CREATE TABLE IF NOT EXISTS raw_blob (
    key varchar(1024) PRIMARY KEY,
    data bytea NOT NULL,
    created_at timestamptz NOT NULL
);

CREATE TABLE IF NOT EXISTS sync_cursor (
    tenant_id uuid NOT NULL,
    key varchar(1024) NOT NULL,
    cursor text NOT NULL,
    updated_at timestamptz NOT NULL,
    PRIMARY KEY (tenant_id, key)
);

CREATE TABLE IF NOT EXISTS quarantine_record (
    id uuid PRIMARY KEY,
    tenant_id uuid NOT NULL,
    source varchar(32) NOT NULL,
    scope_id text NOT NULL,
    object_type varchar(64) NOT NULL,
    object_id varchar(512) NOT NULL,
    reason_code varchar(16) NOT NULL,
    detector_counts jsonb NOT NULL DEFAULT '{}',
    created_at timestamptz NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_quarantine_record_tenant_id ON quarantine_record (tenant_id);

CREATE TABLE IF NOT EXISTS console_scheduler_settings (
    tenant_id uuid PRIMARY KEY,
    enabled boolean NOT NULL DEFAULT false,
    cron jsonb NOT NULL DEFAULT '{}',
    updated_at timestamptz NOT NULL
);

CREATE TABLE IF NOT EXISTS run_snapshot (
    connector_activity_id uuid PRIMARY KEY,
    tenant_id uuid NOT NULL,
    source varchar(32) NOT NULL,
    taken_at timestamptz NOT NULL,
    config jsonb NOT NULL DEFAULT '{}',
    config_hash varchar(64) NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_run_snapshot_tenant_id ON run_snapshot (tenant_id);

DROP PROCEDURE usep_add_constraint(text, text, text);
