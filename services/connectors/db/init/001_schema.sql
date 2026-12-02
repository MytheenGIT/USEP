-- The platform's data model, as in the Excel sheet "Connector". docker-compose's db-init service runs every script in
-- this folder at every start, in name order (000 first), so every statement must be safe to run again: CREATE TABLE
-- IF NOT EXISTS, ADD COLUMN IF NOT EXISTS, and seed rows with ON CONFLICT DO NOTHING.
-- Lookup tables come first so the foreign keys below them resolve.

CREATE TABLE IF NOT EXISTS tenant (
    id INT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    t_name TEXT NOT NULL,
    t_address TEXT,
    t_website TEXT,
    t_logo TEXT
);

-- The sheet calls this table "Groups" (it was "role" before; 000_legacy_renames.sql renames an old database).
CREATE TABLE IF NOT EXISTS groups (
    id INT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    role_type TEXT NOT NULL UNIQUE
);

CREATE TABLE IF NOT EXISTS status (
    id INT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    type TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS connector_type (
    id INT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    type TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL  -- shown in the UI
);

CREATE TABLE IF NOT EXISTS trace_type (
    id INT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    type TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS schedule_type (
    id INT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    st_type TEXT NOT NULL UNIQUE
);

CREATE TABLE IF NOT EXISTS config_type (
    id INT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    config_type TEXT NOT NULL UNIQUE,
    config_type_description TEXT,
    config_type_field TEXT
);

CREATE TABLE IF NOT EXISTS avatar (
    id INT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    avatar TEXT NOT NULL
);

-- "user" is a reserved word in Postgres, hence "users".
CREATE TABLE IF NOT EXISTS users (
    id INT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_firstname TEXT NOT NULL,
    user_lastname TEXT,
    user_image TEXT,
    user_tenant_id INT NOT NULL REFERENCES tenant (id),
    user_email TEXT NOT NULL UNIQUE,
    user_phone_no TEXT,
    user_theme TEXT NOT NULL DEFAULT 'system' CHECK (user_theme IN ('dark', 'light', 'system')),
    user_role INT NOT NULL REFERENCES groups (id),
    user_password TEXT  -- a password hash, never the password itself; null for the console's single built-in
                         -- admin account, which the app still checks against an environment variable, not this row
);
-- Databases created before the line above: bring them to the same, nullable shape.
ALTER TABLE users ALTER COLUMN user_password DROP NOT NULL;

CREATE TABLE IF NOT EXISTS connector (
    id INT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    connector_status_name TEXT REFERENCES status (type),
    connector_type_id INT NOT NULL REFERENCES connector_type (id),
    connector_password TEXT,  -- the connector's token, stored encrypted by the application, never in plain text
    connector_url TEXT,
    connector_project_id TEXT,
    connector_query TEXT,
    connector_user_email TEXT,
    connector_repo_list TEXT[] NOT NULL DEFAULT '{}',
    connector_tenant_id INT NOT NULL REFERENCES tenant (id)
);

-- One row per read of a connector. Its id is the folder name in S3: raw_data/<connector_id>/<id>/*.json
CREATE TABLE IF NOT EXISTS connector_activity (
    id INT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    connector_id INT NOT NULL REFERENCES connector (id),
    connector_activity_start_time TIMESTAMPTZ,
    connector_activity_endtime TIMESTAMPTZ,
    connector_activity_size BIGINT,
    connector_activity_hash_key TEXT,
    connector_activity_executed_start_time TIMESTAMPTZ,
    connector_activity_executed_end_time TIMESTAMPTZ,
    connector_activity_status_name TEXT NOT NULL DEFAULT 'IN_PROGRESS' REFERENCES status (type),
    connector_activity_details TEXT,  -- the error message, when the activity failed
    connector_activity_executed_by INT REFERENCES users (id)  -- empty when the scheduler started it
);
CREATE INDEX IF NOT EXISTS ix_connector_activity_connector_id ON connector_activity (connector_id);

-- The hash of the normalized JSON stored in S3 for this activity (the sheet's normalize_hashkey).
ALTER TABLE connector_activity ADD COLUMN IF NOT EXISTS normalize_hashkey TEXT;

-- One row per normalization run of a connector activity.
CREATE TABLE IF NOT EXISTS normalize (
    id INT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    normalize_connector_activity_id INT NOT NULL REFERENCES connector_activity (id),
    status TEXT REFERENCES status (type),
    normalize_details TEXT,
    normalize_size BIGINT,
    normalize_startdate TIMESTAMPTZ,
    normalize_enddate TIMESTAMPTZ,
    normalize_hashkey TEXT
);
CREATE INDEX IF NOT EXISTS ix_normalize_connector_activity_id ON normalize (normalize_connector_activity_id);

CREATE TABLE IF NOT EXISTS configuration (
    id INT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    configuration_connector_id INT REFERENCES connector (id),
    configuration_user_id INT REFERENCES users (id),
    configuration_config_type_field_value TEXT,
    configuration_config_type_field INT REFERENCES config_type (id)
);

CREATE TABLE IF NOT EXISTS schedule (
    id INT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    scheduler_configuration_id INT REFERENCES configuration (id),
    scheduler_configuration_id_value TEXT,
    scheduler_st_type INT REFERENCES schedule_type (id)
);

CREATE TABLE IF NOT EXISTS audit_log (
    id INT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    created_by INT REFERENCES users (id),
    last_update_by INT REFERENCES users (id),
    last_update_date TIMESTAMPTZ,
    tenant_id INT REFERENCES tenant (id),
    trace_type INT REFERENCES trace_type (id),
    trace_id INT,  -- the id of the row this entry is about, in the table trace_type names
    details TEXT   -- PASSED, or FAILED with the message the system gave
);
CREATE INDEX IF NOT EXISTS ix_audit_log_trace ON audit_log (trace_type, trace_id);

-- The sheet's version field: every audit entry carries the version of the data model it was written under.
ALTER TABLE audit_log ADD COLUMN IF NOT EXISTS version TEXT NOT NULL DEFAULT '1.0.0';

INSERT INTO groups (role_type) VALUES ('ADMIN') ON CONFLICT DO NOTHING;

INSERT INTO status (type, name) VALUES
    ('PASSED', 'Passed'), ('FAILED', 'Failed'), ('IN_PROGRESS', 'In progress')
ON CONFLICT DO NOTHING;

INSERT INTO connector_type (type, name) VALUES
    ('JIRA', 'Jira'), ('CONFLUENCE', 'Confluence'), ('FIGMA', 'Figma'), ('GITLAB', 'GitLab'),
    ('GITHUB', 'GitHub'), ('SERVICENOW', 'ServiceNow'), ('ADO', 'Azure DevOps')
ON CONFLICT DO NOTHING;

-- The sheet writes these as "FULL DATA INGESTION" and "DELTA INGESTION"; the code uses the underscore form.
INSERT INTO schedule_type (st_type) VALUES ('FULL_DATA_INGESTION'), ('DELTA_INGESTION') ON CONFLICT DO NOTHING;

INSERT INTO config_type (config_type) VALUES ('INGESTION'), ('LLM'), ('DATA') ON CONFLICT DO NOTHING;

INSERT INTO trace_type (type, name) VALUES ('CONNECTOR_ACTIVITY', 'Connector activity') ON CONFLICT DO NOTHING;
