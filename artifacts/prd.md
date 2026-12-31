# Video Detectors Product Requirements

## 1. Overview

Video Detectors is a centrally managed, multi-tenant surveillance platform that processes RTSP video streams from IP cameras and detects:

- Firearms
- Fire
- Crowds

Additional detector types should be supported through configuration without requiring changes to the core appliance or inference pipeline.

The MVP is intended for security operations centers (SOC) and IT administrators who need to monitor camera health, review AI findings, and notify downstream systems.

## 2. Goals

- Centralize camera, appliance, detector, and webhook management for multiple tenants.
- Continuously analyze short clips from RTSP cameras using tenant-specific detector configurations.
- Present detected events to a human reviewer before external notification.
- Detect camera and appliance failures and notify administrators.
- Support horizontal deployment of appliance and inference services.

## 3. Non-Goals

The MVP does not include:

- Native mobile applications.
- On-device AI model hosting or model training.
- Continuous raw-video storage; only short candidate clips and review evidence are retained.
- Emergency services integration or guaranteed legal/forensic evidence handling.
- Automatic webhook dispatch when a detector produces a finding that has not been confirmed by a human reviewer.

## 4. Users and Roles

- **Tenant administrator:** manages tenants' cameras, appliances, detectors, pauses, and webhooks.
- **Security reviewer:** reviews detected frames and clips, approves or rejects detections, and adds review notes.
- **Appliance operator:** monitors appliance and camera health.
- **Downstream system:** receives confirmed detection events through webhooks.

## 5. Core User Stories

1. As an administrator, I can enable or disable a camera and assign one or more detectors to it.
2. As an administrator, I can temporarily pause surveillance for a camera and set an automatic resume time.
3. As an administrator, I can view camera and appliance health, including offline or failing streams.
4. As an administrator, I can configure and test webhook endpoints for a tenant.
5. As a reviewer, I can inspect a detected frame and the surrounding 5-second clip before making a decision.
6. As a reviewer, I can confirm or reject a detection and record my decision.
7. As a downstream system, I receive a signed webhook only after a reviewer confirms a detection.

## 6. System Scope

### 6.1 RTSP Cameras

- Cameras expose video through RTSP.
- A camera belongs to one tenant and is assigned to one appliance or a candidate appliance pool.
- Camera settings include name, RTSP URL, enabled state, detector assignments, and optional pause window.
- RTSP credentials must be stored securely and redacted from logs and API responses.

### 6.2 Edge Appliance

- An appliance belongs to one tenant and runs as a worker, manager, or hybrid role.
- A worker pulls RTSP streams and creates exactly 5-second MP4 clips for analysis.
- A manager reconciles camera assignments, detects orphaned cameras, and identifies failing appliances.
- The appliance should support approximately 40 concurrently managed cameras per pod as an MVP capacity target.
- Clips are discarded when the camera frame has not changed enough to be a useful candidate, while a periodic keepalive check continues.
- The appliance polls or is notified of configuration changes and reconciles newly assigned cameras promptly.
- Camera stream failures are classified and reported to the configuration backend.

### 6.3 Configuration Backend

- Provides the tenant-scoped source of truth for tenants, appliances, cameras, detectors, pauses, notifications, and webhooks.
- Enforces tenant isolation for every API and data operation.
- Accepts appliance heartbeats and health reports.
- Records an audit trail for configuration changes and reviewer decisions.

### 6.4 Inference Backend

- Receives MP4 clips and the camera, tenant, and configured detector context.
- Runs attached detector jobs concurrently for each clip.
- Stops remaining detector jobs when a detector returns a confirmed result for the clip.
- Captures an evidence frame and links it to the 5-second clip.
- Creates a review item with confidence, detector type, evidence, and source camera context.
- Does not send a webhook until a human reviewer confirms the result.
- Records approval/rejection decisions, webhook attempts, delivery status, and errors.

### 6.5 Administration UI

The UI provides:

- Tenant and appliance management.
- Camera CRUD, enable/disable controls, detector assignment, and timed pause controls.
- Camera, appliance, and webhook health views.
- A live review queue with evidence frame, bounding box, clip playback, confidence, and source context.
- Confirm/reject review actions and review history.
- A test-clip workflow for validating detector configuration.
- UI and real-time notifications for camera or appliance failures.

## 7. Detection Workflow

1. An appliance registers with the configuration backend.
2. The appliance retrieves its tenant-scoped cameras and detector assignments.
3. The appliance connects to each enabled, unpaused RTSP stream and records a 5-second clip.
4. The appliance drops stagnant clips and sends candidate clips to the inference backend.
5. The inference backend evaluates each attached detector concurrently.
6. When a detector is confident that a threat is present, processing stops early and the backend creates a review item.
7. A reviewer receives a UI notification and inspects the evidence.
8. If confirmed, the system sends the configured webhook payload and records delivery status.
9. If rejected, no webhook is sent and the decision is retained for auditing and future tuning.

## 8. Functional Requirements

### Camera and Appliance Management

- **CAM-1:** Administrators can create, update, and remove cameras within a tenant.
- **CAM-2:** The system can enable or disable surveillance for a camera without removing its configuration.
- **CAM-3:** Administrators can pause surveillance until a specified end time or resume it manually.
- **CAM-4:** Administrators can assign multiple detectors to a camera.
- **CAM-5:** New or reassigned cameras are reconciled by an appliance within 60 seconds.
- **CAM-6:** Appliance reassignment supports moving a camera away from an unavailable appliance.
- **APL-1:** Appliances send heartbeats and health metrics to the configuration backend.
- **APL-2:** A camera unavailable for the configured timeout generates a failure notification.
- **APL-3:** An appliance or manager can detect an orphaned or failed-camera assignment and initiate reconciliation.

### Detection and Review

- **DET-1:** Each clip is evaluated by only the detectors assigned to the source camera.
- **DET-2:** Detector execution is isolated so one detector failure does not stop unrelated detector jobs.
- **DET-3:** A detection must include confidence, detector type, timestamp, source camera, evidence frame, and clip reference.
- **DET-4:** All clip processing pauses for a camera remain effective until the pause expires or is manually cleared.
- **REV-1:** A reviewer can confirm or reject a pending detection exactly once.
- **REV-2:** Confirmed detections trigger all tenant webhooks configured for the matching event type.
- **REV-3:** Rejected detections are not sent downstream.
- **REV-4:** The system records reviewer identity, decision time, and optional notes.

### Notifications and Webhooks

- **NOT-1:** Camera and appliance failures create UI notifications.
- **NOT-2:** Email delivery is supported when an SMTP configuration and recipient list are configured.
- **WH-1:** Webhook payloads include event ID, tenant ID, detector type, confidence, camera metadata, timestamps, and evidence references.
- **WH-2:** Webhook deliveries are signed with an HMAC SHA-256 signature.
- **WH-3:** Failed webhook deliveries are retried with bounded exponential backoff.
- **WH-4:** Delivery attempts and final status are visible in the UI and available through the API.

## 9. Non-Functional Requirements

- **Scalability:** The MVP appliance target is 40 active cameras per pod; each inference instance can process clips concurrently based on available compute and model quotas.
- **Availability:** Core configuration operations remain available during individual appliance or inference-instance failures.
- **Isolation:** Credentials and data are isolated per tenant. One tenant cannot access another tenant's resources or events.
- **Security:** APIs use authentication and authorization. RTSP and webhook secrets are encrypted at rest and excluded from logs.
- **Integrity:** Detection review decisions are immutable after submission. Webhook delivery status and configuration changes are auditable.
- **Observability:** Services expose health checks and structured logs with correlation IDs for clip and detection workflows.
- **Compatibility:** Appliances support RTSP and MP4/H.264 input/output paths supported by FFmpeg.
- **Deployability:** Docker Compose is sufficient for local MVP deployment; cloud container deployment should require configuration changes only.

## 10. Proposed Architecture and Technology

| Subsystem | Responsibility | Proposed Technology | Workspace Location |
|---|---|---|---|
| Edge Appliance | RTSP capture, 5-second MP4 generation, motion filtering, health monitoring, reconciliation | Go and FFmpeg | `appliance/` |
| Inference Backend | Parallel detector processing, evidence extraction, human review workflow, webhook dispatch | Python, Google ADK Workflows, Gemini | `inference-backend/` |
| Configuration Backend | Tenant configuration, health state, notifications, audit records, webhooks | Python, FastAPI, SQLAlchemy, SQLite | `configuration-backend/` |
| Administration UI | Configuration, review queue, health, notification, and audit views | React, TypeScript, Vite | `frontend/` |
| Webhook Receiver | Local integration and HMAC verification test receiver | Python | `mock-webhook/` |

SQLite is appropriate for local and MVP deployment. PostgreSQL may be introduced before production scale or for high availability requirements.

## 11. MVP Acceptance Criteria

- An administrator can add a tenant camera and assign all three detector types.
- A camera enabled on an appliance receives and processes configuration within 60 seconds.
- A 5-second MP4 clip is generated and submitted for inference.
- Stagnant clips are not sent to the inference backend.
- A firearm, fire, or crowd detection appears in the UI review queue with its evidence frame and clip reference.
- A reviewer can confirm or reject the detection, and the decision is retained.
- Confirmation dispatches a signed webhook to the configured receiver.
- Rejection produces no webhook.
- A disconnected RTSP camera produces a UI notification.
- Email notification delivery is successful when SMTP is configured.
- A newly assigned or reassigned camera is reconciled without manual appliance restart.
- A camera pause prevents clip submission until the configured resume time or manual resumption.
- The end-to-end smoke test covers the core happy path and at least one failure path.

