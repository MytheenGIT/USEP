-- Removes the previous data model (public) and the current one (esl). Destructive: run when starting fresh.
-- db/reset_database.sh runs this after taking a backup, then db/init/001_schema.sql builds the new model in esl.
DROP TABLE IF EXISTS public.audit_event, public.audit_log, public.avatar, public.config_type, public.configuration,
    public.connector, public.connector_activity, public.connector_type, public.console_scheduler_settings,
    public.groups, public.ingestion_sync_runs, public.normalize, public.quarantine_record, public.raw_blob,
    public.raw_object, public.run_snapshot, public.schedule, public.schedule_type, public.status,
    public.sync_cursor, public.tenant, public.trace_type, public.users CASCADE;
DROP FUNCTION IF EXISTS public.audit_log_append_only();
-- The current model in esl is dropped too, so the reset rebuilds it from db/init/001_schema.sql.
DROP SCHEMA IF EXISTS esl CASCADE;
