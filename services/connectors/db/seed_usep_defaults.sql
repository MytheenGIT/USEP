-- USEP ingestion database: default values (schema esl), every INSERT the platform starts with. Runs at every start, after init_usep_schema.sql,
-- so the tables that other rows point at always have these values. Re-running adds only what is missing.

SET search_path TO esl;
SET client_min_messages = warning;

-- Users belong to a group; the console's built-in admin is recorded under ADMIN.
INSERT INTO groups (role_type) VALUES ('ADMIN') ON CONFLICT (role_type) DO NOTHING;

-- Kinds of configuration (cf_type).
INSERT INTO config_type (cf_type) VALUES ('INGESTION'), ('LLM'), ('DATA') ON CONFLICT (cf_type) DO NOTHING;

-- How a sync reads the source (st_type).
INSERT INTO schedule_type (st_type) VALUES ('DELTA_INGESTION'), ('FULL_INGESTION') ON CONFLICT (st_type) DO NOTHING;

-- What an audit entry is about (tt_type, tt_name).
INSERT INTO trace_type (tt_type, tt_name) VALUES
    ('CONNECTORS', 'CONNECTORS'), ('SCHEDULER', 'SCHEDULER'), ('CONNECTOR_ACTIVITY', 'CONNECTOR_ACTIVITY'),
    ('TENANT', 'TENANT'), ('USER', 'USER'), ('CONFIGURATION', 'CONFIGURATION')
ON CONFLICT (tt_type) DO NOTHING;

-- The states a connector or an activity can be in (status_type, status_name).
INSERT INTO status (status_type, status_name) VALUES
    ('SUCCESS', 'SUCCESS'), ('FAILED', 'FAILED'), ('IN_PROGRESS', 'IN_PROGRESS')
ON CONFLICT (status_type) DO NOTHING;

-- The sources the platform can read (ct_type, ct_name). The type is the code, the name is the label.
INSERT INTO connector_type (ct_type, ct_name) VALUES
    ('JIRA', 'JIRA'), ('CONFLUENCE', 'CONFLUENCE'), ('FIGMA', 'FIGMA'), ('GITLAB', 'GITLAB'), ('GITHUB', 'GITHUB'),
    ('SERVICENOW', 'SERVICE NOW'), ('ADO', 'ADO')
ON CONFLICT (ct_type) DO NOTHING;

-- The tenant (INGESTION_TENANT_ID in .env). Re-running updates its name, address and website to these values.
INSERT INTO tenant (id, t_name, t_address, t_website)
VALUES ('e8327925-c811-4b88-a51d-bddf8f4bd51d', 'UST', 'TRIVANDRUM', 'https://www.ust.com')
ON CONFLICT (id) DO UPDATE
   SET t_name = EXCLUDED.t_name, t_address = EXCLUDED.t_address, t_website = EXCLUDED.t_website;

-- The users: the console admin and the system user the connectors act as. Each is added only if its email is not there yet.
INSERT INTO users (u_firstname, u_tenant_id, u_email, u_role)
SELECT 'admin', t.id, 'admin@console.local', g.id
  FROM tenant t, groups g
 WHERE t.id = 'e8327925-c811-4b88-a51d-bddf8f4bd51d' AND g.role_type = 'ADMIN'
ON CONFLICT (u_email) DO NOTHING;

INSERT INTO users (u_firstname, u_tenant_id, u_email, u_role)
SELECT 'server', t.id, 'server@console.local', g.id
  FROM tenant t, groups g
 WHERE t.id = 'e8327925-c811-4b88-a51d-bddf8f4bd51d' AND g.role_type = 'ADMIN'
ON CONFLICT (u_email) DO NOTHING;
