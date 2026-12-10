# Running Oncall on Google Cloud

Oncall runs on Cloud Run, with Cloud SQL for MySQL as its database. The same
Docker image is deployed twice. The `ONCALL_ROLE` environment variable picks
what each copy runs:

| Resource | Kind | `ONCALL_ROLE` | Runs |
|---|---|---|---|
| `oncall` | Cloud Run service | `cloudrun` | Web UI and API (uWSGI on :8080), plus `oncall-scheduler` and `oncall-notifier` as uWSGI daemons |
| `oncall-migrate` | Cloud Run job | `migrate` | Applies `db/schema.v0.sql`, then exits |

The service is pinned to exactly one instance (`--min-instances 1
--max-instances 1`). The scheduler and notifier must run as a single copy, or
shifts would be scheduled twice and reminders sent twice. It also keeps its CPU
between requests (`--no-cpu-throttling`), because the scheduler and notifier
loop in the background. One instance is plenty for a few dozen users. If you
ever need to scale out, move the scheduler and notifier into a separate
single-instance resource, such as a Cloud Run worker pool, first.

During a deploy, the old and new revisions overlap for a few seconds. A
scheduler or notifier run can rarely land in that window. That's acceptable at
this size.

Every container connects to Cloud SQL through Cloud Run's built-in Cloud SQL
connection, which is a unix socket at `/cloudsql/PROJECT:REGION:INSTANCE`.
This needs no public IP allowlist, no VPC connector and no TLS setup. The
config file comes from Secret Manager as the `ONCALL_CONFIG` environment
variable. `ops/entrypoint.py` writes it to a file readable only by the oncall
user, and removes it from the environment of the processes it starts.

## Deploy

Prerequisites: `gcloud` authenticated against the target project, and
permission to create the resources listed at the top of `deploy.sh`.

```bash
export PROJECT_ID=my-project REGION=us-west1

# 1. APIs, Artifact Registry, Cloud SQL (MySQL 9.7, db-g1-small), DB `oncall`, user `oncall`, service account.
#    Prints the generated DB password on first run.
ops/gcp/deploy.sh infra

# 2. Fill in a copy of the config. Keep it out of git.
cp configs/config.cloudrun.yaml ~/oncall-gcp-config.yaml
#    set: db password, unix_socket (/cloudsql/$PROJECT_ID:$REGION:oncall-mysql),
#         session keys, and oncall_host / public_calendar_base_url once you know the URL
export CONFIG_FILE=~/oncall-gcp-config.yaml

# 3. Build the image with Cloud Build, create the schema, deploy the service.
ops/gcp/deploy.sh image
ops/gcp/deploy.sh migrate      # set ONCALL_LOAD_DUMMY_DATA=1 on the job for demo data
ops/gcp/deploy.sh app          # deploys the service, prints its URL
```

### Custom domain behind IAP

Set `DOMAIN`, `DNS_ZONE` (a Cloud DNS zone in the same project) and
`IAP_MEMBERS`, then run `ops/gcp/deploy.sh lb` after `app`. That stage creates:

- a global external Application Load Balancer with a Google-managed
  certificate, plus an HTTP-to-HTTPS redirect;
- IAP on the backend, using the Google-managed OAuth client, with
  `roles/iap.httpsResourceAccessor` granted to each member in `IAP_MEMBERS`;
- an A record for the domain.

With `DOMAIN` set, `app` deploys the service with
`--ingress internal-and-cloud-load-balancing --no-invoker-iam-check`. The
`run.app` URL then returns 404, so the app can only be reached through the
load balancer. The certificate becomes active 15–60 minutes after the DNS
record resolves.

**Login.** Set `auth.module` and `auth.sso_module` to `oncall.auth.modules.iap`
and fill in `auth.iap` (see `configs/config.cloudrun.yaml`). Oncall then
verifies the `X-Goog-IAP-JWT-Assertion` header IAP signs on every request:
ES256 signature against Google's keys, issuer, audience and expiry. It uses
the email in it as the username, so there is no second login. Password login
is refused.
- **New users:** created on their first visit, with their email as a contact.
  `admin_users` become Oncall admins.
- **Username limit:** usernames are limited to 45 characters by the `user`
  table, so longer email addresses are rejected.
- **CSRF:** requests that change data must also carry the `X-CSRF-TOKEN`
  header. The Oncall UI always sends it, and cross-site requests can't, which
  blocks CSRF through the IAP cookie.
- **Audience:** the value for `auth.iap.audience` is printed by
  `ops/gcp/deploy.sh lb`.

**Public calendar feeds.** The URL map sends `/api/v0/ical/*` to a second
backend service, `oncall-public-backend`, on the same Cloud Run service with
IAP off, so calendar apps can subscribe. Everything else that reaches the app
through that backend has no IAP identity. With `require_auth: True` it gets
401, except the endpoints that are public anyway: the healthcheck, static
files, and the login splash page.

Current deployment:

```bash
export PROJECT_ID=flowplay-labs REGION=us-west1 \
  DOMAIN=oncall.lab.flowplay.com DNS_ZONE=flowplay-lab-zone IAP_MEMBERS=domain:flowplay.com
# fetch the live config to edit it:
gcloud --project $PROJECT_ID secrets versions access latest --secret oncall-config > ~/oncall-gcp-config.yaml
```

To change the config, run `ops/gcp/deploy.sh app` again. It uploads a new
secret version and redeploys, so every container picks up the change. To ship
new code, run `image` and then `app` with the same `IMAGE_TAG`. `IMAGE_TAG`
defaults to the current git commit, with a `-dirty-<timestamp>` suffix if
there are uncommitted changes. That suffix differs between runs, so set
`IMAGE_TAG` explicitly when building from uncommitted changes. `app` also
moves the `oncall-migrate` job to the new image.

The script's defaults can be overridden with environment variables:
`SQL_INSTANCE`, `SQL_VERSION` (`MYSQL_9_7`), `SQL_TIER` (`db-g1-small`),
`SQL_EDITION`, `AR_REPO`, `CONFIG_SECRET`, `SERVICE` (`oncall`), `SA_NAME`,
`IMAGE_TAG`, `ALLOW_UNAUTHENTICATED`, `DOMAIN`, `DNS_ZONE` and `IAP_MEMBERS`.

`db-g1-small` is a shared-core tier. It is cheap and enough for this workload,
but the Cloud SQL SLA doesn't cover it. If instance creation rejects the tier
for MySQL 9.7, use `SQL_VERSION=MYSQL_8_4` or a dedicated-core tier such as
`SQL_TIER=db-custom-1-3840`. The tier only applies when the instance is
created. To change it later, run
`gcloud sql instances patch oncall-mysql --tier ...`.

## Notifications (reminders)

The notifier sends reminders, and messages about swapped or edited shifts,
through the messengers listed in `messengers:`. Two deliver to individual
users:

- **`sendgrid_messenger` (email):** needs a SendGrid API key with the "Mail
  Send" permission, and an authenticated domain or verified single sender for
  `from_email`. Set `sandbox_mode: True` to have SendGrid validate messages
  without delivering them.
- **`slack_messenger` (Slack DM):** needs a Slack app installed in the
  workspace, with a bot token that has the scopes `chat:write`, `users:read`
  and `users:read.email`. Users are matched by email address, or by a Slack
  user ID in their `slack` contact.

To turn sending on, add the messengers to the config and set
`notifier.skipsend: False`. `notifications.default_modes` sets the channels
for reminders of users who join a team after the change. Earlier users keep
their own settings, which they can change on their settings page.

`user_validator` is off. It would warn everyone with an upcoming shift and no
phone number every day, and users created through IAP never have one.

## Before real users

- **Authentication.** The template still uses `oncall.auth.modules.debug`,
  which accepts any password. For that reason `deploy.sh` deploys the web
  service with `--no-allow-unauthenticated`. Either configure a real auth
  module (LDAP, or your own `Authenticator`) and redeploy with
  `ALLOW_UNAUTHENTICATED=true`, or put the service behind Identity-Aware Proxy.
- **Public iCal links.** Calendar subscriptions (`/api/v0/ical/...`) must be
  reachable without Google sign-in. That only works once the service allows
  unauthenticated access.
- **Schema updates.** The `migrate` job applies only `schema.v0.sql`. That file
  is idempotent and already contains the current schema. Apply future
  `db/schema-update.*.sql` files deliberately, for example by running the
  `mysql` client in a one-off job.
- **DB password.** It is placed in a SQLAlchemy URL, so keep it URL-safe. The
  script generates one with `secrets.token_urlsafe`.

## Local test of the Cloud Run setup

The setup can be exercised without GCP. Run MySQL with its socket at a
`/cloudsql/...` path on a shared Docker volume, and pass the config through
`ONCALL_CONFIG`:

```bash
docker volume create oncall-sock
docker run -d --name sql -v oncall-sock:/cloudsql -e MYSQL_ROOT_PASSWORD=root \
  -e MYSQL_USER=oncall -e MYSQL_PASSWORD=testpw -e MYSQL_DATABASE=oncall \
  mysql:9.7 --socket=/cloudsql/proj:us-west1:oncall-mysql
docker build -t oncall .
docker run --rm -v oncall-sock:/cloudsql -e ONCALL_ROLE=migrate -e ONCALL_CONFIG="$(cat cfg.yaml)" oncall
docker run -d -p 8080:8080 -v oncall-sock:/cloudsql -e ONCALL_ROLE=cloudrun -e ONCALL_CONFIG="$(cat cfg.yaml)" oncall
curl localhost:8080/healthcheck   # GOOD
```
