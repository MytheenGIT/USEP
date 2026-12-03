-- USEP ingestion database: the one place the schema is defined (PostgreSQL 13+).
-- Source of the data-model tables: "USEP Ingestion Database: data model" (Connector sheet).
-- Run at app startup by db.base.create_tables. Also runnable by hand:
--   psql "$DATABASE_URL" -1 -v ON_ERROR_STOP=1 -f init_usep_schema.sql   (-1 = one transaction)
--
-- Naming rule: a table whose name has more than one word keeps its name, but every column of that table
-- starts with a 2-character alias (connector_type has ct_id, ct_type, ct_name). Single-word tables keep their names.
-- Aliases: ct connector_type, ca connector_activity, cf config_type, st schedule_type, tt trace_type, al audit_log,
-- isr ingestion_sync_runs, ro raw_object, rb raw_blob, sc sync_cursor, qr quarantine_record, cs console_scheduler_settings,
-- rs run_snapshot.
--
-- Safe to re-run. Creates missing tables, adds missing columns, keys, NOT NULL and seed rows.
-- Never drops, renames or retypes anything. Every id is a UUID v7 (project rule).
-- Renamed names are not applied to existing databases: those are rebuilt (drop the schema, then start again).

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
CREATE TABLE IF NOT EXISTS tenant        (id uuid PRIMARY KEY DEFAULT usep_uuid_v7());
CREATE TABLE IF NOT EXISTS groups        (id uuid PRIMARY KEY DEFAULT usep_uuid_v7());
CREATE TABLE IF NOT EXISTS users         (id uuid PRIMARY KEY DEFAULT usep_uuid_v7());
CREATE TABLE IF NOT EXISTS status        (id uuid PRIMARY KEY DEFAULT usep_uuid_v7());
CREATE TABLE IF NOT EXISTS connector_type (ct_id uuid PRIMARY KEY DEFAULT usep_uuid_v7()); 
CREATE TABLE IF NOT EXISTS connector     (id uuid PRIMARY KEY DEFAULT usep_uuid_v7());
CREATE TABLE IF NOT EXISTS connector_activity (ca_id uuid PRIMARY KEY DEFAULT usep_uuid_v7());
CREATE TABLE IF NOT EXISTS normalize     (id uuid PRIMARY KEY DEFAULT usep_uuid_v7());
CREATE TABLE IF NOT EXISTS config_type   (cf_id uuid PRIMARY KEY DEFAULT usep_uuid_v7()); 
CREATE TABLE IF NOT EXISTS configuration (id uuid PRIMARY KEY DEFAULT usep_uuid_v7());
CREATE TABLE IF NOT EXISTS schedule_type (st_id uuid PRIMARY KEY DEFAULT usep_uuid_v7()); 
CREATE TABLE IF NOT EXISTS schedule      (id uuid PRIMARY KEY DEFAULT usep_uuid_v7());
CREATE TABLE IF NOT EXISTS trace_type    (tt_id uuid PRIMARY KEY DEFAULT usep_uuid_v7()); 
CREATE TABLE IF NOT EXISTS audit_log     (al_id uuid PRIMARY KEY DEFAULT usep_uuid_v7()); 
CREATE TABLE IF NOT EXISTS avatar        (id uuid PRIMARY KEY DEFAULT usep_uuid_v7());

-- ============================================================================
-- 2. Columns. Adds any column that is missing from an existing table.
-- ============================================================================
ALTER TABLE tenant ADD COLUMN IF NOT EXISTS t_name text, ADD COLUMN IF NOT EXISTS t_address text,
    ADD COLUMN IF NOT EXISTS t_website text, ADD COLUMN IF NOT EXISTS t_logo text;

ALTER TABLE groups ADD COLUMN IF NOT EXISTS role_type text;

ALTER TABLE users ADD COLUMN IF NOT EXISTS u_firstname text, ADD COLUMN IF NOT EXISTS u_lastname text,
    ADD COLUMN IF NOT EXISTS u_image text, ADD COLUMN IF NOT EXISTS u_tenant_id uuid,
    ADD COLUMN IF NOT EXISTS u_email text, ADD COLUMN IF NOT EXISTS u_phone_no text,
    ADD COLUMN IF NOT EXISTS u_theme text NOT NULL DEFAULT 'system',
    ADD COLUMN IF NOT EXISTS u_role uuid,
    ADD COLUMN IF NOT EXISTS u_password text;  -- a password hash, never the password; null for the console's built-in admin

ALTER TABLE status ADD COLUMN IF NOT EXISTS status_type text, ADD COLUMN IF NOT EXISTS status_name text;

ALTER TABLE connector_type ADD COLUMN IF NOT EXISTS ct_type text, ADD COLUMN IF NOT EXISTS ct_name text;

ALTER TABLE connector ADD COLUMN IF NOT EXISTS connector_status_name text,
    ADD COLUMN IF NOT EXISTS ct_id uuid,  -- the connector's type (ct)
    ADD COLUMN IF NOT EXISTS connector_password text,  -- encrypted by the app
    ADD COLUMN IF NOT EXISTS connector_url text, ADD COLUMN IF NOT EXISTS connector_project_id text,
    ADD COLUMN IF NOT EXISTS connector_query text, ADD COLUMN IF NOT EXISTS connector_user_email text,
    ADD COLUMN IF NOT EXISTS connector_repo_list text[] NOT NULL DEFAULT '{}',
    ADD COLUMN IF NOT EXISTS connector_tenant_id uuid;

ALTER TABLE connector_activity ADD COLUMN IF NOT EXISTS ca_connector_id uuid,
    ADD COLUMN IF NOT EXISTS ca_start_time timestamptz,
    ADD COLUMN IF NOT EXISTS ca_endtime timestamptz,
    ADD COLUMN IF NOT EXISTS ca_size bigint,
    ADD COLUMN IF NOT EXISTS ca_hash_key text,
    ADD COLUMN IF NOT EXISTS ca_executed_start_time timestamptz,
    ADD COLUMN IF NOT EXISTS ca_executed_end_time timestamptz,
    ADD COLUMN IF NOT EXISTS ca_status_name text NOT NULL DEFAULT 'IN_PROGRESS',
    ADD COLUMN IF NOT EXISTS ca_details text,
    ADD COLUMN IF NOT EXISTS ca_executed_by uuid,
    ADD COLUMN IF NOT EXISTS ca_normalize_hashkey text;

ALTER TABLE normalize ADD COLUMN IF NOT EXISTS normalize_ca_id uuid,
    ADD COLUMN IF NOT EXISTS status text, ADD COLUMN IF NOT EXISTS normalize_details text,
    ADD COLUMN IF NOT EXISTS normalize_size bigint, ADD COLUMN IF NOT EXISTS normalize_startdate timestamptz,
    ADD COLUMN IF NOT EXISTS normalize_enddate timestamptz, ADD COLUMN IF NOT EXISTS normalize_hashkey text;

ALTER TABLE config_type ADD COLUMN IF NOT EXISTS cf_type text,
    ADD COLUMN IF NOT EXISTS cf_description text, ADD COLUMN IF NOT EXISTS cf_field text;

ALTER TABLE configuration ADD COLUMN IF NOT EXISTS configuration_connector_id uuid,
    ADD COLUMN IF NOT EXISTS configuration_user_id uuid,
    ADD COLUMN IF NOT EXISTS configuration_cf_value text,
    ADD COLUMN IF NOT EXISTS configuration_cf_id uuid;

ALTER TABLE schedule_type ADD COLUMN IF NOT EXISTS st_type text;

ALTER TABLE schedule ADD COLUMN IF NOT EXISTS scheduler_configuration_id uuid,
    ADD COLUMN IF NOT EXISTS scheduler_configuration_id_value text, ADD COLUMN IF NOT EXISTS scheduler_st_id uuid;

ALTER TABLE trace_type ADD COLUMN IF NOT EXISTS tt_type text, ADD COLUMN IF NOT EXISTS tt_name text;

-- al: the sheet's audit entries, and also the hash-chained trail the app writes (one chain per trace).
ALTER TABLE audit_log ADD COLUMN IF NOT EXISTS al_created_at timestamptz NOT NULL DEFAULT now(),
    ADD COLUMN IF NOT EXISTS al_created_by uuid, ADD COLUMN IF NOT EXISTS al_last_update_by uuid,
    ADD COLUMN IF NOT EXISTS al_last_update_date timestamptz,
    ADD COLUMN IF NOT EXISTS al_tenant_id uuid, ADD COLUMN IF NOT EXISTS al_trace_type uuid,
    ADD COLUMN IF NOT EXISTS al_trace_id uuid,
    ADD COLUMN IF NOT EXISTS al_details jsonb,
    ADD COLUMN IF NOT EXISTS al_version text NOT NULL DEFAULT '1.0.0',  -- the data model version the entry was written under
    ADD COLUMN IF NOT EXISTS al_source varchar(32), ADD COLUMN IF NOT EXISTS al_action varchar(64),
    ADD COLUMN IF NOT EXISTS al_status varchar(32), ADD COLUMN IF NOT EXISTS al_app_version varchar(32),
    ADD COLUMN IF NOT EXISTS al_prev_hash varchar(64), ADD COLUMN IF NOT EXISTS al_hash varchar(64);

ALTER TABLE avatar ADD COLUMN IF NOT EXISTS avatar text;

-- ============================================================================
-- 3. Unique values (the diagram's UK). Added before the foreign keys that point at them.
-- ============================================================================
CALL usep_add_constraint('groups',         'uq_groups_role_type',   'UNIQUE (role_type)');
CALL usep_add_constraint('users',          'uq_users_u_email',      'UNIQUE (u_email)');
CALL usep_add_constraint('status',         'uq_status_type',        'UNIQUE (status_type)');
CALL usep_add_constraint('connector_type', 'uq_ct_type',            'UNIQUE (ct_type)');
CALL usep_add_constraint('config_type',    'uq_cf_type',            'UNIQUE (cf_type)');
CALL usep_add_constraint('schedule_type',  'uq_st_type',            'UNIQUE (st_type)');
CALL usep_add_constraint('trace_type',     'uq_tt_type',            'UNIQUE (tt_type)');
CALL usep_add_constraint('users', 'ck_users_u_theme', $c$CHECK (u_theme IN ('dark', 'light', 'system'))$c$);

-- ============================================================================
-- 4. Foreign keys. Optional links (|o in the diagram) are nullable; required links (||) are NOT NULL.
-- ============================================================================
CALL usep_add_constraint('users', 'fk_users_tenant', 'FOREIGN KEY (u_tenant_id) REFERENCES tenant (id)');
CALL usep_add_constraint('users', 'fk_users_role', 'FOREIGN KEY (u_role) REFERENCES groups (id)');

CALL usep_add_constraint('connector', 'fk_connector_status', 'FOREIGN KEY (connector_status_name) REFERENCES status (status_type)');
CALL usep_add_constraint('connector', 'fk_connector_ct', 'FOREIGN KEY (ct_id) REFERENCES connector_type (ct_id)');
CALL usep_add_constraint('connector', 'fk_connector_tenant', 'FOREIGN KEY (connector_tenant_id) REFERENCES tenant (id)');

CALL usep_add_constraint('connector_activity', 'fk_ca_connector', 'FOREIGN KEY (ca_connector_id) REFERENCES connector (id)');
CALL usep_add_constraint('connector_activity', 'fk_ca_status', 'FOREIGN KEY (ca_status_name) REFERENCES status (status_type)');
CALL usep_add_constraint('connector_activity', 'fk_ca_executed_by', 'FOREIGN KEY (ca_executed_by) REFERENCES users (id)');

CALL usep_add_constraint('normalize', 'fk_normalize_ca', 'FOREIGN KEY (normalize_ca_id) REFERENCES connector_activity (ca_id)');
CALL usep_add_constraint('normalize', 'fk_normalize_status', 'FOREIGN KEY (status) REFERENCES status (status_type)');

CALL usep_add_constraint('configuration', 'fk_configuration_connector', 'FOREIGN KEY (configuration_connector_id) REFERENCES connector (id)');
CALL usep_add_constraint('configuration', 'fk_configuration_user', 'FOREIGN KEY (configuration_user_id) REFERENCES users (id)');
CALL usep_add_constraint('configuration', 'fk_configuration_cf', 'FOREIGN KEY (configuration_cf_id) REFERENCES config_type (cf_id)');

CALL usep_add_constraint('schedule', 'fk_schedule_configuration', 'FOREIGN KEY (scheduler_configuration_id) REFERENCES configuration (id)');
CALL usep_add_constraint('schedule', 'fk_schedule_st', 'FOREIGN KEY (scheduler_st_id) REFERENCES schedule_type (st_id)');

CALL usep_add_constraint('audit_log', 'fk_al_tenant', 'FOREIGN KEY (al_tenant_id) REFERENCES tenant (id)');
CALL usep_add_constraint('audit_log', 'fk_al_tt', 'FOREIGN KEY (al_trace_type) REFERENCES trace_type (tt_id)');
CALL usep_add_constraint('audit_log', 'fk_al_created_by', 'FOREIGN KEY (al_created_by) REFERENCES users (id)');
CALL usep_add_constraint('audit_log', 'fk_al_last_update_by', 'FOREIGN KEY (al_last_update_by) REFERENCES users (id)');

-- Required links (||) and required values are NOT NULL. SET NOT NULL is a no-op when already set.
-- connector.connector_status_name stays nullable: the registry does not set it yet (see the registry docstring).
ALTER TABLE groups ALTER COLUMN role_type SET NOT NULL;
ALTER TABLE tenant ALTER COLUMN t_name SET NOT NULL;
ALTER TABLE users ALTER COLUMN u_firstname SET NOT NULL, ALTER COLUMN u_email SET NOT NULL,
    ALTER COLUMN u_tenant_id SET NOT NULL, ALTER COLUMN u_role SET NOT NULL;
ALTER TABLE status ALTER COLUMN status_type SET NOT NULL, ALTER COLUMN status_name SET NOT NULL;
ALTER TABLE connector_type ALTER COLUMN ct_type SET NOT NULL, ALTER COLUMN ct_name SET NOT NULL;
ALTER TABLE connector ALTER COLUMN ct_id SET NOT NULL, ALTER COLUMN connector_tenant_id SET NOT NULL;
ALTER TABLE connector_activity ALTER COLUMN ca_connector_id SET NOT NULL;
ALTER TABLE normalize ALTER COLUMN normalize_ca_id SET NOT NULL;
ALTER TABLE config_type ALTER COLUMN cf_type SET NOT NULL;
ALTER TABLE configuration ALTER COLUMN configuration_connector_id SET NOT NULL;
ALTER TABLE schedule ALTER COLUMN scheduler_configuration_id SET NOT NULL;
ALTER TABLE schedule_type ALTER COLUMN st_type SET NOT NULL;
ALTER TABLE trace_type ALTER COLUMN tt_type SET NOT NULL, ALTER COLUMN tt_name SET NOT NULL;
ALTER TABLE audit_log ALTER COLUMN al_tenant_id SET NOT NULL, ALTER COLUMN al_created_at SET NOT NULL,
    ALTER COLUMN al_details SET NOT NULL, ALTER COLUMN al_source SET NOT NULL, ALTER COLUMN al_action SET NOT NULL,
    ALTER COLUMN al_status SET NOT NULL, ALTER COLUMN al_app_version SET NOT NULL, ALTER COLUMN al_hash SET NOT NULL;
ALTER TABLE avatar ALTER COLUMN avatar SET NOT NULL;

-- ============================================================================
-- 5. Seed rows for the lookup tables. Re-running adds nothing that already exists.
-- ============================================================================
INSERT INTO groups (role_type) VALUES ('ADMIN') ON CONFLICT (role_type) DO NOTHING;

INSERT INTO status (status_type, status_name) VALUES
    ('PASSED', 'Passed'), ('FAILED', 'Failed'), ('IN_PROGRESS', 'In progress')
ON CONFLICT (status_type) DO NOTHING;

INSERT INTO connector_type (ct_type, ct_name) VALUES
    ('JIRA', 'Jira'), ('CONFLUENCE', 'Confluence'), ('FIGMA', 'Figma'), ('GITLAB', 'GitLab'),
    ('GITHUB', 'GitHub'), ('SERVICENOW', 'ServiceNow'), ('ADO', 'Azure DevOps')
ON CONFLICT (ct_type) DO NOTHING;

-- The sheet writes these as "FULL DATA INGESTION" and "DELTA INGESTION"; the code uses the underscore form.
INSERT INTO schedule_type (st_type) VALUES ('FULL_DATA_INGESTION'), ('DELTA_INGESTION') ON CONFLICT (st_type) DO NOTHING;

INSERT INTO config_type (cf_type) VALUES ('INGESTION'), ('LLM'), ('DATA') ON CONFLICT (cf_type) DO NOTHING;

INSERT INTO trace_type (tt_type, tt_name) VALUES ('CONNECTOR_ACTIVITY', 'Connector activity') ON CONFLICT (tt_type) DO NOTHING;

-- ============================================================================
-- 6. Indexes and the append-only audit trail.
-- ============================================================================
CREATE INDEX IF NOT EXISTS ix_ca_connector_id ON connector_activity (ca_connector_id);
CREATE INDEX IF NOT EXISTS ix_normalize_ca_id ON normalize (normalize_ca_id);
CREATE INDEX IF NOT EXISTS ix_al_tenant_id ON audit_log (al_tenant_id);
CREATE INDEX IF NOT EXISTS ix_al_trace_id ON audit_log (al_trace_id);
CREATE INDEX IF NOT EXISTS ix_al_trace ON audit_log (al_trace_type, al_trace_id);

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
    isr_id uuid PRIMARY KEY DEFAULT usep_uuid_v7(),
    isr_tenant_id uuid,
    isr_ca_id varchar(64),
    isr_source varchar(32) NOT NULL,
    isr_status varchar(16) NOT NULL,
    isr_started_at timestamptz NOT NULL,
    isr_finished_at timestamptz NOT NULL,
    isr_documents_count integer NOT NULL DEFAULT 0,
    isr_cursor text,
    isr_errors jsonb NOT NULL DEFAULT '[]'
);
CREATE INDEX IF NOT EXISTS ix_isr_tenant_id ON ingestion_sync_runs (isr_tenant_id);
CREATE INDEX IF NOT EXISTS ix_isr_ca_id ON ingestion_sync_runs (isr_ca_id);
CREATE INDEX IF NOT EXISTS ix_isr_source ON ingestion_sync_runs (isr_source);

CREATE TABLE IF NOT EXISTS raw_object (
    ro_tenant_id uuid NOT NULL,
    ro_source varchar(32) NOT NULL,
    ro_object_type varchar(64) NOT NULL,
    ro_object_id varchar(512) NOT NULL,
    ro_content_hash varchar(64) NOT NULL,
    ro_scope_id text NOT NULL,
    ro_object_key text NOT NULL,
    ro_byte_size integer NOT NULL,
    ro_ca_id uuid NOT NULL,
    ro_imported_at timestamptz NOT NULL,
    ro_published_at timestamptz,
    ro_wrapped_dek bytea,
    ro_kek_id varchar(128) NOT NULL,
    ro_tombstoned_at timestamptz,
    ro_first_seen_extra_at timestamptz,
    PRIMARY KEY (ro_tenant_id, ro_source, ro_object_type, ro_object_id, ro_content_hash)
);
CREATE INDEX IF NOT EXISTS ix_ro_scope_id ON raw_object (ro_scope_id);

CREATE TABLE IF NOT EXISTS raw_blob (
    rb_key varchar(1024) PRIMARY KEY,
    rb_data bytea NOT NULL,
    rb_created_at timestamptz NOT NULL
);

CREATE TABLE IF NOT EXISTS sync_cursor (
    sc_tenant_id uuid NOT NULL,
    sc_key varchar(1024) NOT NULL,
    sc_cursor text NOT NULL,
    sc_updated_at timestamptz NOT NULL,
    PRIMARY KEY (sc_tenant_id, sc_key)
);

CREATE TABLE IF NOT EXISTS quarantine_record (
    qr_id uuid PRIMARY KEY,
    qr_tenant_id uuid NOT NULL,
    qr_source varchar(32) NOT NULL,
    qr_scope_id text NOT NULL,
    qr_object_type varchar(64) NOT NULL,
    qr_object_id varchar(512) NOT NULL,
    qr_reason_code varchar(16) NOT NULL,
    qr_detector_counts jsonb NOT NULL DEFAULT '{}',
    qr_created_at timestamptz NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_qr_tenant_id ON quarantine_record (qr_tenant_id);

CREATE TABLE IF NOT EXISTS console_scheduler_settings (
    cs_tenant_id uuid PRIMARY KEY,
    cs_enabled boolean NOT NULL DEFAULT false,
    cs_cron jsonb NOT NULL DEFAULT '{}',
    cs_updated_at timestamptz NOT NULL
);

CREATE TABLE IF NOT EXISTS run_snapshot (
    rs_ca_id uuid PRIMARY KEY,
    rs_tenant_id uuid NOT NULL,
    rs_source varchar(32) NOT NULL,
    rs_taken_at timestamptz NOT NULL,
    rs_config jsonb NOT NULL DEFAULT '{}',
    rs_config_hash varchar(64) NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_rs_tenant_id ON run_snapshot (rs_tenant_id);

DROP PROCEDURE usep_add_constraint(text, text, text);
