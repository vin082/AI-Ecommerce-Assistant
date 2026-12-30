# EU GCP Deployment Walkthrough — E-Commerce Customer Support Representative

All compute, AI inference, embeddings, DLP, storage, and Pub/Sub topics are pinned strictly to **`europe-west1`** (`INV-01`).

---

## Option A: Low-Cost Single-Service Learning Deploy (`cloudbuild.path-a.yaml`)

Deploys `web-bff` alone on Cloud Run using live EU Vertex AI Gemini (`gemini-2.5-flash`), EU `text-embedding-005`, EU Cloud DLP, EU GCS, and ephemeral `/tmp/ecom_local.db` (`$0` Cloud SQL cost).

```bash
export PROJECT_ID="your-gcp-project-id"
export REGION="europe-west1"

gcloud config set project "$PROJECT_ID"

# 1. Enable required APIs
gcloud services enable \
  run.googleapis.com \
  aiplatform.googleapis.com \
  dlp.googleapis.com \
  artifactregistry.googleapis.com \
  cloudbuild.googleapis.com \
  secretmanager.googleapis.com \
  storage.googleapis.com

# 2. EU Artifact Registry & EU GCS Bucket
gcloud artifacts repositories create ecom-support \
  --repository-format=docker \
  --location="$REGION"

gcloud storage buckets create "gs://ecom-support-artifacts-${PROJECT_ID}" \
  --location="$REGION" \
  --uniform-bucket-level-access \
  --public-access-prevention

# 3. Single-service SA + least-privilege EU roles
gcloud iam service-accounts create sa-ecom-web --display-name="E-Com Path A Learning SA"

for role in roles/aiplatform.user roles/dlp.user; do
  gcloud projects add-iam-policy-binding "$PROJECT_ID" \
    --member="serviceAccount:sa-ecom-web@${PROJECT_ID}.iam.gserviceaccount.com" \
    --role="$role"
done

gcloud storage buckets add-iam-policy-binding "gs://ecom-support-artifacts-${PROJECT_ID}" \
  --member="serviceAccount:sa-ecom-web@${PROJECT_ID}.iam.gserviceaccount.com" \
  --role="roles/storage.objectAdmin"

# 4. Secrets in Secret Manager (replicated in EU)
openssl rand -hex 32 | gcloud secrets create ecom-customer-jwt-key --replication-policy=user-managed --locations="$REGION" --data-file=-
openssl rand -hex 24 | gcloud secrets create ecom-supervisor-admin-token --replication-policy=user-managed --locations="$REGION" --data-file=-

for sec in ecom-customer-jwt-key ecom-supervisor-admin-token; do
  gcloud secrets add-iam-policy-binding "$sec" \
    --member="serviceAccount:sa-ecom-web@${PROJECT_ID}.iam.gserviceaccount.com" \
    --role="roles/secretmanager.secretAccessor"
done

# 5. Run tests + 8 red-team evals + build + deploy to europe-west1
gcloud builds submit --config=deploy/cloudbuild.path-a.yaml .
```

Retrieve your supervisor password anytime:
```bash
gcloud secrets versions access latest --secret=ecom-supervisor-admin-token --project="$PROJECT_ID"
```

---

## Option B: Full 5-Service EU Production Topology (`cloudbuild.yaml` + Terraform)

1. Provision EU resources via `infra/terraform/` (Artifact Registry, Secret Manager shells, 5 least-privilege Service Accounts, EU GCS bucket, EU Pub/Sub `hitl-escalations` + DLQ, and Cloud Armor WAF).
2. Create an EU Cloud SQL PostgreSQL 16 instance (`--region=europe-west1`) and enable `CREATE EXTENSION vector;`.
3. Store the DSN in `ecom-cloudsql-app-dsn` and JWT/admin secrets in `ecom-customer-jwt-key` & `ecom-supervisor-admin-token`.
4. Submit `gcloud builds submit --config=deploy/cloudbuild.yaml .`.
5. Bind `roles/run.invoker` for `sa-ecom-web-prod` on internal services, attach `--add-cloudsql-instances`, and create the Pub/Sub push subscription targeting `hitl-worker/internal/pubsub/hitl`.

---

## Teardown (Avoid Idle Cloud Charges)

```bash
gcloud run services delete ecom-customer-representative --region="$REGION" --quiet
gcloud artifacts repositories delete ecom-support --location="$REGION" --quiet
gcloud storage rm -r "gs://ecom-support-artifacts-${PROJECT_ID}"
```
