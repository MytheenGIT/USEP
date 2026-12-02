-- Renames from earlier versions of the data model, so a database created before the sheet changed keeps its rows.
-- Runs first (000 sorts before 001). Every step checks that the old name exists and the new one does not, so on a
-- new database, or one already renamed, this does nothing.

DO $$
BEGIN
    IF to_regclass('public.role') IS NOT NULL AND to_regclass('public.groups') IS NULL THEN
        ALTER TABLE role RENAME TO groups;
    END IF;

    IF EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema = 'public'
               AND table_name = 'audit_log' AND column_name = 'message')
       AND NOT EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema = 'public'
               AND table_name = 'audit_log' AND column_name = 'details') THEN
        ALTER TABLE audit_log RENAME COLUMN message TO details;
    END IF;

    IF EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema = 'public'
               AND table_name = 'connector_activity' AND column_name = 'connector_activity_message')
       AND NOT EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema = 'public'
               AND table_name = 'connector_activity' AND column_name = 'connector_activity_details') THEN
        ALTER TABLE connector_activity RENAME COLUMN connector_activity_message TO connector_activity_details;
    END IF;
END $$;
