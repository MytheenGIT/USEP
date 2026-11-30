-- Audit records (LLD 2.8, USEP_Observability 6.2). Append-only: the trigger rejects UPDATE and DELETE,
-- and a unique (tenant_id, chain_seq) keeps one chain head per tenant (OI-91).
CREATE TABLE IF NOT EXISTS audit_record (
    audit_id     uuid        PRIMARY KEY,
    tenant_id    uuid        NOT NULL,
    chain_seq    bigint      NOT NULL CHECK (chain_seq >= 1),
    at           timestamptz NOT NULL,
    actor        text        NOT NULL,
    component    text        NOT NULL,
    action       text        NOT NULL,
    phase        text        NOT NULL,
    status       text        NOT NULL,
    version      text        NOT NULL,
    run_id       uuid,
    trace_id     text,
    evidence_ref text,
    details      jsonb       NOT NULL DEFAULT '{}'::jsonb,
    prev_hash    text        NOT NULL,
    record_hash  text        NOT NULL,
    UNIQUE (tenant_id, chain_seq)
);

CREATE INDEX IF NOT EXISTS audit_record_run_idx ON audit_record (tenant_id, run_id, chain_seq);

CREATE OR REPLACE FUNCTION audit_record_append_only() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'audit_record is append-only: % is not allowed', TG_OP
        USING ERRCODE = 'insufficient_privilege';
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS audit_record_no_update_delete ON audit_record;
CREATE TRIGGER audit_record_no_update_delete
    BEFORE UPDATE OR DELETE ON audit_record
    FOR EACH ROW EXECUTE FUNCTION audit_record_append_only();

-- TRUNCATE removes every row without firing the row trigger, so it has its own.
DROP TRIGGER IF EXISTS audit_record_no_truncate ON audit_record;
CREATE TRIGGER audit_record_no_truncate
    BEFORE TRUNCATE ON audit_record
    FOR EACH STATEMENT EXECUTE FUNCTION audit_record_append_only();

-- Deployment step (role name is per environment): the application role gets INSERT and SELECT only.
--   REVOKE UPDATE, DELETE, TRUNCATE ON audit_record FROM <application role>;
