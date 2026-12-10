# Change Log
All notable changes to this project will be documented in this file.

## [Unreleased]

### Added
 - Google Cloud deployment as a single-instance Cloud Run service, a Cloud Run job for schema and Cloud SQL for MySQL
 - `ONCALL_ROLE` (`all`, `cloudrun`, `migrate`) and `ONCALL_CONFIG` environment variables for the Docker image
 - MySQL connections over a unix socket (`db.conn.kwargs.unix_socket`) in the Docker entrypoint
 - `oncall.auth.modules.iap`: log users in from Google Cloud IAP's signed JWT, creating them on first visit
 - `sendgrid_messenger` (email via SendGrid) and `slack_messenger` (Slack DMs) for per-user notifications
### Changed
 - Docker Compose and CI now run MySQL 9.7 LTS
 - Default DB connection charset is now `utf8mb4`
 - Removed deprecated integer display widths
 - Dropped duplicate index `team_subscription_team_id_fk_idx`
### Fixed
 - `/healthcheck` no longer requires login when `require_auth` is on
 - db/schema-update.v0-1602184489.sql used MariaDB-only `ADD COLUMN IF NOT EXISTS`; it now runs on MySQL
 - Docker DB bootstrap and .ci/setup_mysql.sh work with MariaDB's `mysql` client against MySQL's self-signed certificate

## [2.1.7] - 2024-03-12

### Added
 - bumped cryptography dependency
### Changed

### Fixed

## [2.1.6] - 2024-03-11

### Added
 - New multi-team scheduler type which allows checking all teams for potential scheduling conficts when scheduling events. The new multi-team schema should be inserted into the `schema` table as shown in db/schema.v0.sql
### Changed

### Fixed


## [2.0.0] - 2023-06-06
WARNING: this version adds a change to the MYSQL schema! Make changes to the schema before deploying new 2.0.0 version.

### Added
 - MINOR added the ability to designate teams as "api managed" which will prevent changes to team info from being done via the UI
### Changed
 - MAJOR added the `api_managed_roster` column to the `team` table in the MYSQL schema. Before running 2.0.0 the MYSQL schema must be updated with the new column to avoid errors, to do so run `mysql -u root -p  oncall < ./db/schema-update.v2.0.0_2023-06-06.sql`

### Fixed
