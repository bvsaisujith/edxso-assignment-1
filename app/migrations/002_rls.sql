-- 002_rls: least-privilege app roles, forced row level security and the few
-- SECURITY DEFINER functions the API needs before a user id is known.
--
-- Roles are created by app.migrate before this file runs:
--   edxso_api      NOBYPASSRLS  API runtime (every query is scoped by RLS)
--   edxso_worker   NOBYPASSRLS  worker + reconciler (jobs/wallets/ledger only)
--   edxso_exporter NOBYPASSRLS  metrics exporter (SELECT on jobs only)
--
-- No application role bypasses RLS. Each role gets only the policies it needs,
-- and the table owner (the bootstrap role, e.g. "edxso") keeps an owner policy
-- so FORCE RLS is compatible with backups, migrations and SECURITY DEFINER
-- functions even when the owner is not a superuser.
--
-- This file is backward compatible: a pre-hardening image connecting as the
-- table owner keeps full access through the owner policies.

-- ---------------------------------------------------------------- helpers
-- Transaction-local current user id (set by app.db.user_connection).
CREATE OR REPLACE FUNCTION app_user_id() RETURNS uuid
LANGUAGE sql STABLE
AS $$
    SELECT NULLIF(current_setting('app.user_id', true), '')::uuid
$$;

-- True when the current app.user_id belongs to an admin. SECURITY DEFINER so
-- the lookup itself is not filtered by the users RLS policy.
CREATE OR REPLACE FUNCTION app_is_admin() RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp
AS $$
    SELECT EXISTS (
        SELECT 1 FROM users u WHERE u.id = app_user_id() AND u.role = 'admin'
    )
$$;

-- Registration happens before any user id exists. The API role has no direct
-- INSERT on users/wallets; it can only call this function.
CREATE OR REPLACE FUNCTION register_user(
    p_id uuid,
    p_email text,
    p_password_hash text,
    p_initial_credits integer
) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp
AS $$
BEGIN
    INSERT INTO users (id, email, password_hash, role)
    VALUES (p_id, p_email, p_password_hash, 'user');
    INSERT INTO wallets (user_id, balance, reserved)
    VALUES (p_id, p_initial_credits, 0);
END
$$;

-- Login lookup before a token exists. Returns only what login verification needs.
CREATE OR REPLACE FUNCTION auth_get_user_by_email(p_email text)
RETURNS TABLE (id uuid, email text, role text, password_hash text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp
AS $$
    SELECT u.id, u.email, u.role, u.password_hash
    FROM users u
    WHERE u.email = p_email
$$;

REVOKE ALL ON FUNCTION app_is_admin() FROM PUBLIC;
REVOKE ALL ON FUNCTION register_user(uuid, text, text, integer) FROM PUBLIC;
REVOKE ALL ON FUNCTION auth_get_user_by_email(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app_user_id() TO edxso_api, edxso_worker, edxso_exporter;
GRANT EXECUTE ON FUNCTION app_is_admin() TO edxso_api;
GRANT EXECUTE ON FUNCTION register_user(uuid, text, text, integer) TO edxso_api;
GRANT EXECUTE ON FUNCTION auth_get_user_by_email(text) TO edxso_api;

-- ------------------------------------------------------------- privileges
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO edxso_api, edxso_worker, edxso_exporter;

-- API: read own user row, read/insert/update own jobs and wallet, read/insert ledger.
REVOKE ALL ON TABLE users, wallets, jobs, credit_ledger FROM edxso_api;
GRANT SELECT ON TABLE users TO edxso_api;
GRANT SELECT, INSERT, UPDATE ON TABLE wallets, jobs TO edxso_api;
GRANT SELECT, INSERT ON TABLE credit_ledger TO edxso_api;
GRANT USAGE, SELECT ON SEQUENCE credit_ledger_id_seq TO edxso_api;

-- Worker/reconciler: no users access; full DML on jobs, wallets and ledger only.
REVOKE ALL ON TABLE users, wallets, jobs, credit_ledger FROM edxso_worker;
GRANT SELECT, INSERT, UPDATE ON TABLE wallets, jobs TO edxso_worker;
GRANT SELECT, INSERT ON TABLE credit_ledger TO edxso_worker;
GRANT USAGE, SELECT ON SEQUENCE credit_ledger_id_seq TO edxso_worker;

-- Exporter: read-only counts on jobs, nothing else.
REVOKE ALL ON TABLE users, wallets, jobs, credit_ledger FROM edxso_exporter;
GRANT SELECT ON TABLE jobs TO edxso_exporter;

-- Also revoke the migration table from the application roles.
REVOKE ALL ON TABLE schema_migrations FROM PUBLIC, edxso_api, edxso_worker, edxso_exporter;

-- ------------------------------------------------------------ row security
ALTER TABLE users ENABLE ROW LEVEL SECURITY;
ALTER TABLE users FORCE ROW LEVEL SECURITY;
ALTER TABLE wallets ENABLE ROW LEVEL SECURITY;
ALTER TABLE wallets FORCE ROW LEVEL SECURITY;
ALTER TABLE jobs ENABLE ROW LEVEL SECURITY;
ALTER TABLE jobs FORCE ROW LEVEL SECURITY;
ALTER TABLE credit_ledger ENABLE ROW LEVEL SECURITY;
ALTER TABLE credit_ledger FORCE ROW LEVEL SECURITY;

-- Drop first so re-applying the file is harmless.
DROP POLICY IF EXISTS users_owner_all ON users;
DROP POLICY IF EXISTS wallets_owner_all ON wallets;
DROP POLICY IF EXISTS jobs_owner_all ON jobs;
DROP POLICY IF EXISTS credit_ledger_owner_all ON credit_ledger;
DROP POLICY IF EXISTS users_api_select_own ON users;
DROP POLICY IF EXISTS wallets_api_own ON wallets;
DROP POLICY IF EXISTS jobs_api_own ON jobs;
DROP POLICY IF EXISTS credit_ledger_api_own_select ON credit_ledger;
DROP POLICY IF EXISTS credit_ledger_api_own_insert ON credit_ledger;
DROP POLICY IF EXISTS wallets_worker_all ON wallets;
DROP POLICY IF EXISTS jobs_worker_all ON jobs;
DROP POLICY IF EXISTS credit_ledger_worker_all ON credit_ledger;
DROP POLICY IF EXISTS jobs_exporter_select ON jobs;

-- Owner/migrator policies (required because RLS is FORCEd).
CREATE POLICY users_owner_all ON users FOR ALL TO CURRENT_USER
    USING (true) WITH CHECK (true);
CREATE POLICY wallets_owner_all ON wallets FOR ALL TO CURRENT_USER
    USING (true) WITH CHECK (true);
CREATE POLICY jobs_owner_all ON jobs FOR ALL TO CURRENT_USER
    USING (true) WITH CHECK (true);
CREATE POLICY credit_ledger_owner_all ON credit_ledger FOR ALL TO CURRENT_USER
    USING (true) WITH CHECK (true);

-- API role policies.
-- users: a user can only ever see their own row.
CREATE POLICY users_api_select_own ON users FOR SELECT TO edxso_api
    USING (id = app_user_id());

-- wallets: own wallet only (admins may read/update any wallet).
CREATE POLICY wallets_api_own ON wallets FOR ALL TO edxso_api
    USING (user_id = app_user_id() OR app_is_admin())
    WITH CHECK (user_id = app_user_id() OR app_is_admin());

-- jobs: own jobs only; admins may read any job.
CREATE POLICY jobs_api_own ON jobs FOR ALL TO edxso_api
    USING (user_id = app_user_id() OR app_is_admin())
    WITH CHECK (user_id = app_user_id() OR app_is_admin());

-- credit_ledger: rows are visible/writable only through a job the caller owns
-- (or when the caller is an admin). The subquery on jobs is itself subject to
-- the jobs policy above.
CREATE POLICY credit_ledger_api_own_select ON credit_ledger FOR SELECT TO edxso_api
    USING (
        EXISTS (
            SELECT 1 FROM jobs j
            WHERE j.id = credit_ledger.job_id
              AND (j.user_id = app_user_id() OR app_is_admin())
        )
    );
CREATE POLICY credit_ledger_api_own_insert ON credit_ledger FOR INSERT TO edxso_api
    WITH CHECK (
        EXISTS (
            SELECT 1 FROM jobs j
            WHERE j.id = credit_ledger.job_id
              AND (j.user_id = app_user_id() OR app_is_admin())
        )
    );

-- Worker/reconciler policies: they process any user's job but never touch users.
CREATE POLICY wallets_worker_all ON wallets FOR ALL TO edxso_worker
    USING (true) WITH CHECK (true);
CREATE POLICY jobs_worker_all ON jobs FOR ALL TO edxso_worker
    USING (true) WITH CHECK (true);
CREATE POLICY credit_ledger_worker_all ON credit_ledger FOR ALL TO edxso_worker
    USING (true) WITH CHECK (true);

-- Exporter policy: aggregate counts over all jobs, read-only.
CREATE POLICY jobs_exporter_select ON jobs FOR SELECT TO edxso_exporter
    USING (true);
