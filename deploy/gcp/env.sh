#!/usr/bin/env bash
# Shared GCP deployment configuration for Video Detectors.
# Override any variable in your environment before invoking a script.

# Prevent gcloud from ever hanging on hidden interactive prompts
export CLOUDSDK_CORE_DISABLE_PROMPTS=1

export PROJECT_ID="${PROJECT_ID:-adk-agents-518720}"
export REGION="${REGION:-us-central1}"
export GITHUB_REPO="${GITHUB_REPO:-khaledhikmat/video-surveillance}"

# Artifact Registry
export AR_REPO="${AR_REPO:-video-surveillance}"
export AR_REGISTRY="${REGION}-docker.pkg.dev/${PROJECT_ID}/${AR_REPO}"

# Cloud SQL (PostgreSQL 15)
export SQL_INSTANCE="${SQL_INSTANCE:-video-surveillance-pg}"
export SQL_TIER="${SQL_TIER:-db-f1-micro}"
export SQL_DB_CONFIG="${SQL_DB_CONFIG:-video_config}"
export SQL_DB_SESSIONS="${SQL_DB_SESSIONS:-adk_sessions}"
export SQL_USER="${SQL_USER:-video_app}"
export CLOUDSQL_CONN="${PROJECT_ID}:${REGION}:${SQL_INSTANCE}"

# Cloud Storage (evidence frames & 5s MP4 clips)
export EVIDENCE_BUCKET="${EVIDENCE_BUCKET:-${PROJECT_ID}-video-evidence}"

# Cloud Tasks queue (durable async inference dispatch)
export CLOUD_TASKS_QUEUE_NAME="${CLOUD_TASKS_QUEUE_NAME:-video-surveillance-infer-queue}"
export CLOUD_TASKS_QUEUE="projects/${PROJECT_ID}/locations/${REGION}/queues/${CLOUD_TASKS_QUEUE_NAME}"

# Cloud Run service names
export SVC_CONFIG="${SVC_CONFIG:-video-surveillance-config}"
export SVC_INFERENCE="${SVC_INFERENCE:-video-surveillance-inference}"
export SVC_FRONTEND="${SVC_FRONTEND:-video-surveillance-ui}"
export SVC_WEBHOOK="${SVC_WEBHOOK:-video-surveillance-mock-webhook}"
export DEPLOY_MOCK_WEBHOOK="${DEPLOY_MOCK_WEBHOOK:-true}"
export ENABLE_FRONTEND_IAP="${ENABLE_FRONTEND_IAP:-true}"

# Dedicated least-privilege Service Accounts
export SA_CONFIG_NAME="${SA_CONFIG_NAME:-vs-config-sa}"
export SA_INFERENCE_NAME="${SA_INFERENCE_NAME:-vs-inference-sa}"
export SA_FRONTEND_NAME="${SA_FRONTEND_NAME:-vs-frontend-sa}"
export SA_DEPLOYER_NAME="${SA_DEPLOYER_NAME:-vs-github-deployer}"

export SA_CONFIG="${SA_CONFIG_NAME}@${PROJECT_ID}.iam.gserviceaccount.com"
export SA_INFERENCE="${SA_INFERENCE_NAME}@${PROJECT_ID}.iam.gserviceaccount.com"
export SA_FRONTEND="${SA_FRONTEND_NAME}@${PROJECT_ID}.iam.gserviceaccount.com"
export SA_DEPLOYER="${SA_DEPLOYER_NAME}@${PROJECT_ID}.iam.gserviceaccount.com"

# Secret Manager secret names
export SECRET_GEMINI_API_KEY="${SECRET_GEMINI_API_KEY:-vs-gemini-api-key}"
export SECRET_INTERNAL_API_KEY="${SECRET_INTERNAL_API_KEY:-vs-internal-api-key}"
export SECRET_DB_PASSWORD="${SECRET_DB_PASSWORD:-vs-db-password}"

# Inference model & async/GCS ingest settings
export DETECTOR_MODEL="${DETECTOR_MODEL:-gemini-helium}"
export DESCRIPTION_MODE="${DESCRIPTION_MODE:-frame_only}" # frame_only | frame_and_clip | disabled
export DESCRIPTION_MODEL="${DESCRIPTION_MODEL:-}"
export DETECTION_EXECUTION_MODE="${DETECTION_EXECUTION_MODE:-respect_detector}" # respect_detector | no_abort | abort_on_first
export INFER_DEFAULT_MODE="${INFER_DEFAULT_MODE:-sync}" # sync | async
export INFER_QUEUE_BACKEND="${INFER_QUEUE_BACKEND:-cloud_tasks}" # cloud_tasks | memory
export INFER_WORKERS="${INFER_WORKERS:-4}"
export INFER_QUEUE_MAX_SIZE="${INFER_QUEUE_MAX_SIZE:-128}"
export GOOGLE_GENAI_USE_VERTEXAI="${GOOGLE_GENAI_USE_VERTEXAI:-false}" # true enables native Vertex AI Part.from_uri("gs://...")
export GOOGLE_CLOUD_LOCATION="${GOOGLE_CLOUD_LOCATION:-global}"
export MOCK_INFERENCE="${MOCK_INFERENCE:-false}"

# OpenTelemetry cloud export (traces + custom latency histograms -> Cloud Monitoring)
export OTEL_TO_CLOUD="${OTEL_TO_CLOUD:-true}"
export OTEL_METRICS_FLUSH_MIN_INTERVAL_SEC="${OTEL_METRICS_FLUSH_MIN_INTERVAL_SEC:-10.0}"
