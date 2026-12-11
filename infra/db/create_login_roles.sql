-- create_login_roles.sql — user login per container (ARCHITECTURE.md 8.2)
-- Jalankan SETELAH migrasi, sebagai migrator:
--   psql "$MIGRATOR_DSN" \
--     -v pw_api="$(cat secrets/db_password_app_api)" \
--     -v pw_worker="$(cat secrets/db_password_app_worker)" \
--     -v pw_costgw="$(cat secrets/db_password_app_costgw)" \
--     -v pw_iggw="$(cat secrets/db_password_app_iggw)" \
--     -v pw_retention="$(cat secrets/db_password_app_retention)" \
--     -f infra/db/create_login_roles.sql
-- Group role (api_role, dst.) dibuat oleh migrasi 0002_roles.sql.

CREATE ROLE app_api       LOGIN PASSWORD :'pw_api'       IN ROLE api_role;
CREATE ROLE app_worker    LOGIN PASSWORD :'pw_worker'    IN ROLE worker_role;
CREATE ROLE app_costgw    LOGIN PASSWORD :'pw_costgw'    IN ROLE costgw_role;
CREATE ROLE app_iggw      LOGIN PASSWORD :'pw_iggw'      IN ROLE iggw_role;
CREATE ROLE app_retention LOGIN PASSWORD :'pw_retention' IN ROLE retention_role;

-- user aplikasi tidak boleh membuat objek
REVOKE CREATE ON SCHEMA public FROM app_api, app_worker, app_costgw, app_iggw, app_retention;
