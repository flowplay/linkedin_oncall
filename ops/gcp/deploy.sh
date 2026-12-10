#!/usr/bin/env bash
# Deploys Oncall to Cloud Run with a Cloud SQL for MySQL database.
#
# Creates (or updates) these resources:
#   - Artifact Registry repo  $AR_REPO           container image
#   - Cloud SQL instance      $SQL_INSTANCE      MySQL, database `oncall`, user `oncall`
#   - Secret                  $CONFIG_SECRET     the filled-in configs/config.cloudrun.yaml
#   - Service account         $SERVICE_ACCOUNT   Cloud SQL client + secret accessor
#   - Cloud Run job           oncall-migrate     creates the schema (ONCALL_ROLE=migrate)
#   - Cloud Run service       $SERVICE           web UI/API + scheduler + notifier, 1 instance
#                                                (ONCALL_ROLE=cloudrun)
# and, when DOMAIN is set (stage `lb`):
#   - Global external Application Load Balancer for https://$DOMAIN (Google-managed
#     certificate, HTTP->HTTPS redirect), with IAP limited to $IAP_MEMBERS,
#     except /api/v0/ical/* (public calendar feeds), which bypasses IAP
#   - A record for $DOMAIN in Cloud DNS zone $DNS_ZONE
#
# Usage:
#   PROJECT_ID=my-project REGION=us-west1 CONFIG_FILE=path/to/config.yaml \
#     [DOMAIN=oncall.example.com DNS_ZONE=example-zone IAP_MEMBERS=domain:example.com] \
#     ops/gcp/deploy.sh [all|infra|image|migrate|app|lb]
#
# CONFIG_FILE is your filled-in copy of configs/config.cloudrun.yaml. On the
# first run, `infra` prints the DB password it generated; put it in the config
# file before running `migrate` and `app`.
set -euo pipefail

: "${PROJECT_ID:?set PROJECT_ID}"
: "${REGION:?set REGION}"
SQL_INSTANCE="${SQL_INSTANCE:-oncall-mysql}"
SQL_VERSION="${SQL_VERSION:-MYSQL_9_7}"
# Shared-core tier: enough for a few dozen users, but not covered by the Cloud SQL SLA.
SQL_TIER="${SQL_TIER:-db-g1-small}"
SQL_EDITION="${SQL_EDITION:-ENTERPRISE}"
AR_REPO="${AR_REPO:-oncall}"
CONFIG_SECRET="${CONFIG_SECRET:-oncall-config}"
SERVICE="${SERVICE:-oncall}"
SA_NAME="${SA_NAME:-oncall-run}"
SERVICE_ACCOUNT="${SA_NAME}@${PROJECT_ID}.iam.gserviceaccount.com"
# Mark images built from uncommitted changes so they are never mistaken for a commit.
IMAGE_TAG="${IMAGE_TAG:-$(git rev-parse --short HEAD)$(git diff --quiet HEAD || echo "-dirty-$(date +%Y%m%d%H%M%S)")}"
IMAGE="${REGION}-docker.pkg.dev/${PROJECT_ID}/${AR_REPO}/oncall:${IMAGE_TAG}"
INSTANCE_CONN="${PROJECT_ID}:${REGION}:${SQL_INSTANCE}"
# Without DOMAIN: set to true to make the run.app URL reachable without Google
# IAM auth. Only do this once a real auth module (not
# oncall.auth.modules.debug) is configured.
ALLOW_UNAUTHENTICATED="${ALLOW_UNAUTHENTICATED:-false}"
# With DOMAIN: the service only accepts traffic from the load balancer, and IAP
# lets in only IAP_MEMBERS (comma-separated IAM members, e.g. domain:example.com).
DOMAIN="${DOMAIN:-}"
DNS_ZONE="${DNS_ZONE:-}"
IAP_MEMBERS="${IAP_MEMBERS:-}"

gc() { gcloud --project "$PROJECT_ID" "$@"; }

# Settings shared by the job and the service.
common_flags=(
  --image "$IMAGE"
  --region "$REGION"
  --service-account "$SERVICE_ACCOUNT"
  --set-cloudsql-instances "$INSTANCE_CONN"
  # The entrypoint writes ONCALL_CONFIG to a file and points oncall at it.
  --set-secrets "ONCALL_CONFIG=${CONFIG_SECRET}:latest"
)

infra() {
  gc services enable run.googleapis.com sqladmin.googleapis.com \
    artifactregistry.googleapis.com secretmanager.googleapis.com cloudbuild.googleapis.com
  if [[ -n "$DOMAIN" ]]; then
    gc services enable compute.googleapis.com dns.googleapis.com iap.googleapis.com
  fi

  gc artifacts repositories describe "$AR_REPO" --location "$REGION" >/dev/null 2>&1 ||
    gc artifacts repositories create "$AR_REPO" --location "$REGION" --repository-format docker

  if ! gc sql instances describe "$SQL_INSTANCE" >/dev/null 2>&1; then
    gc sql instances create "$SQL_INSTANCE" \
      --database-version "$SQL_VERSION" --edition "$SQL_EDITION" --tier "$SQL_TIER" \
      --region "$REGION" --storage-auto-increase \
      --backup --enable-bin-log --deletion-protection
  fi
  gc sql databases describe oncall --instance "$SQL_INSTANCE" >/dev/null 2>&1 ||
    gc sql databases create oncall --instance "$SQL_INSTANCE" \
      --charset utf8mb4 --collation utf8mb4_bin
  if ! gc sql users list --instance "$SQL_INSTANCE" --format 'value(name)' | grep -qx oncall; then
    local pw
    pw="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
    gc sql users create oncall --instance "$SQL_INSTANCE" --host % --password "$pw"
    echo ">>> Created MySQL user 'oncall' with password: $pw"
    echo ">>> Put it in db.conn.kwargs.password in your config file."
  fi

  gc iam service-accounts describe "$SERVICE_ACCOUNT" >/dev/null 2>&1 ||
    gc iam service-accounts create "$SA_NAME" --display-name "Oncall on Cloud Run"
  gc projects add-iam-policy-binding "$PROJECT_ID" \
    --member "serviceAccount:${SERVICE_ACCOUNT}" --role roles/cloudsql.client --condition None >/dev/null
}

config_secret() {
  : "${CONFIG_FILE:?set CONFIG_FILE to your filled-in configs/config.cloudrun.yaml}"
  if grep -v '^[[:space:]]*#' "$CONFIG_FILE" | grep -q REPLACE_ME; then
    echo "$CONFIG_FILE still contains REPLACE_ME values" >&2
    exit 1
  fi
  # Catch a truncated or mangled file before it reaches the running service.
  local key
  for key in db session auth require_auth notifications reminder user_validator messengers; do
    if ! grep -q "^${key}:" "$CONFIG_FILE"; then
      echo "$CONFIG_FILE has no top-level '${key}:' section" >&2
      exit 1
    fi
  done
  if gc secrets describe "$CONFIG_SECRET" >/dev/null 2>&1; then
    gc secrets versions add "$CONFIG_SECRET" --data-file "$CONFIG_FILE"
  else
    gc secrets create "$CONFIG_SECRET" --replication-policy automatic --data-file "$CONFIG_FILE"
  fi
  gc secrets add-iam-policy-binding "$CONFIG_SECRET" \
    --member "serviceAccount:${SERVICE_ACCOUNT}" --role roles/secretmanager.secretAccessor >/dev/null
}

image() {
  gc builds submit --region "$REGION" --tag "$IMAGE" .
}

migrate() {
  gc run jobs deploy oncall-migrate "${common_flags[@]}" \
    --set-env-vars ONCALL_ROLE=migrate \
    --max-retries 0 --task-timeout 10m
  gc run jobs execute oncall-migrate --region "$REGION" --wait
}

app() {
  local access_flags=(--ingress all --no-allow-unauthenticated)
  if [[ -n "$DOMAIN" ]]; then
    # Only the load balancer can reach the service, and IAP on the load
    # balancer does the authentication, so Cloud Run's own IAM check is off.
    access_flags=(--ingress internal-and-cloud-load-balancing --no-invoker-iam-check)
  elif [[ "$ALLOW_UNAUTHENTICATED" == true ]]; then
    access_flags=(--ingress all --allow-unauthenticated)
  fi

  # The scheduler and notifier run inside this service, so it must be exactly
  # one instance (a second would schedule shifts and send reminders twice),
  # always running, with CPU kept between requests for their background loops.
  gc run deploy "$SERVICE" "${common_flags[@]}" \
    --set-env-vars ONCALL_ROLE=cloudrun \
    --port 8080 --cpu 1 --memory 512Mi --concurrency 20 \
    --min-instances 1 --max-instances 1 --no-cpu-throttling \
    --startup-probe httpGet.path=/healthcheck,httpGet.port=8080,initialDelaySeconds=5,periodSeconds=5,failureThreshold=12 \
    "${access_flags[@]}"

  # Keep the schema job on the same image, so one-off executions of it run
  # the same code as the service.
  if exists gc run jobs describe oncall-migrate --region "$REGION"; then
    gc run jobs update oncall-migrate --region "$REGION" --image "$IMAGE" >/dev/null
  fi

  gc run services describe "$SERVICE" --region "$REGION" --format 'value(status.url)'
}

exists() { "$@" >/dev/null 2>&1; }

lb() {
  : "${DOMAIN:?set DOMAIN}" "${DNS_ZONE:?set DNS_ZONE}" "${IAP_MEMBERS:?set IAP_MEMBERS}"
  local name="$SERVICE" ip
  exists gc compute addresses describe "$name-ip" --global ||
    gc compute addresses create "$name-ip" --global --ip-version IPV4
  ip="$(gc compute addresses describe "$name-ip" --global --format 'value(address)')"

  exists gc compute network-endpoint-groups describe "$name-neg" --region "$REGION" ||
    gc compute network-endpoint-groups create "$name-neg" --region "$REGION" \
      --network-endpoint-type serverless --cloud-run-service "$SERVICE"
  if ! exists gc compute backend-services describe "$name-backend" --global; then
    gc compute backend-services create "$name-backend" --global \
      --load-balancing-scheme EXTERNAL_MANAGED
    gc compute backend-services add-backend "$name-backend" --global \
      --network-endpoint-group "$name-neg" --network-endpoint-group-region "$REGION"
  fi
  # A second backend for the same service, without IAP, used only for the
  # public calendar feeds (/api/v0/ical/<key>) so calendar apps can fetch them.
  # The app still requires login for everything else that reaches it this way.
  if ! exists gc compute backend-services describe "$name-public-backend" --global; then
    gc compute backend-services create "$name-public-backend" --global \
      --load-balancing-scheme EXTERNAL_MANAGED
    gc compute backend-services add-backend "$name-public-backend" --global \
      --network-endpoint-group "$name-neg" --network-endpoint-group-region "$REGION"
  fi

  # HTTPS: certificate, URL map, proxy, forwarding rule.
  exists gc compute ssl-certificates describe "$name-cert" --global ||
    gc compute ssl-certificates create "$name-cert" --global --domains "$DOMAIN"
  exists gc compute url-maps describe "$name-urlmap" --global ||
    gc compute url-maps create "$name-urlmap" --global --default-service "$name-backend"
  if ! gc compute url-maps describe "$name-urlmap" --global \
      --format 'value(pathMatchers[].name)' | grep -qw public-ical; then
    gc compute url-maps add-path-matcher "$name-urlmap" --global \
      --path-matcher-name public-ical --new-hosts "$DOMAIN" \
      --default-service "$name-backend" \
      --backend-service-path-rules "/api/v0/ical/*=$name-public-backend"
  fi
  exists gc compute target-https-proxies describe "$name-https-proxy" --global ||
    gc compute target-https-proxies create "$name-https-proxy" --global \
      --url-map "$name-urlmap" --ssl-certificates "$name-cert"
  exists gc compute forwarding-rules describe "$name-https" --global ||
    gc compute forwarding-rules create "$name-https" --global \
      --load-balancing-scheme EXTERNAL_MANAGED --address "$name-ip" \
      --target-https-proxy "$name-https-proxy" --ports 443

  # HTTP: redirect everything to HTTPS.
  if ! exists gc compute url-maps describe "$name-redirect" --global; then
    gc compute url-maps import "$name-redirect" --global --quiet --source /dev/stdin <<YAML
name: $name-redirect
defaultUrlRedirect:
  httpsRedirect: true
  redirectResponseCode: MOVED_PERMANENTLY_DEFAULT
YAML
  fi
  exists gc compute target-http-proxies describe "$name-http-proxy" --global ||
    gc compute target-http-proxies create "$name-http-proxy" --global --url-map "$name-redirect"
  exists gc compute forwarding-rules describe "$name-http" --global ||
    gc compute forwarding-rules create "$name-http" --global \
      --load-balancing-scheme EXTERNAL_MANAGED --address "$name-ip" \
      --target-http-proxy "$name-http-proxy" --ports 80

  # IAP calls Cloud Run as its service agent, which Google does not create
  # until asked. Create it (REST call, so the gcloud beta component is not
  # needed) and let it invoke the service.
  curl -fsS -X POST -H "Authorization: Bearer $(gcloud auth print-access-token)" \
    -H "x-goog-user-project: $PROJECT_ID" -H "Content-Type: application/json" -d '{}' \
    "https://serviceusage.googleapis.com/v1beta1/projects/$PROJECT_ID/services/iap.googleapis.com:generateServiceIdentity" >/dev/null
  local project_number
  project_number="$(gc projects describe "$PROJECT_ID" --format 'value(projectNumber)')"
  gc run services add-iam-policy-binding "$SERVICE" --region "$REGION" \
    --member "serviceAccount:service-${project_number}@gcp-sa-iap.iam.gserviceaccount.com" \
    --role roles/run.invoker >/dev/null

  # IAP with the Google-managed OAuth client; only IAP_MEMBERS get in.
  gc iap web enable --resource-type backend-services --service "$name-backend"
  local member
  for member in ${IAP_MEMBERS//,/ }; do
    gc iap web add-iam-policy-binding --resource-type backend-services \
      --service "$name-backend" --member "$member" \
      --role roles/iap.httpsResourceAccessor --condition None >/dev/null
  done

  # DNS
  if exists gc dns record-sets describe "$DOMAIN." --zone "$DNS_ZONE" --type A; then
    gc dns record-sets update "$DOMAIN." --zone "$DNS_ZONE" --type A --ttl 300 --rrdatas "$ip"
  else
    gc dns record-sets create "$DOMAIN." --zone "$DNS_ZONE" --type A --ttl 300 --rrdatas "$ip"
  fi

  echo ">>> https://$DOMAIN -> $ip"
  echo ">>> auth.iap.audience for the config: /projects/$(gc projects describe "$PROJECT_ID" --format 'value(projectNumber)')/global/backendServices/$(gc compute backend-services describe "$name-backend" --global --format 'value(id)')"
  echo ">>> The managed certificate becomes ACTIVE 15-60 min after DNS resolves:"
  echo ">>>   gcloud --project $PROJECT_ID compute ssl-certificates describe $name-cert --global --format 'value(managed.status)'"
}

case "${1:-all}" in
  infra)   infra ;;
  image)   image ;;
  migrate) config_secret; migrate ;;
  app)     config_secret; app ;;
  lb)      lb ;;
  all)     infra; config_secret; image; migrate; app; [[ -z "$DOMAIN" ]] || lb ;;
  *) echo "usage: $0 [all|infra|image|migrate|app|lb]" >&2; exit 2 ;;
esac
