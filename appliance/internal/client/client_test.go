package client

import (
	"context"
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"sync/atomic"
	"testing"
	"time"
)

// handlerTransport executes an http.Handler in-process via httptest.ResponseRecorder,
// avoiding TCP port binding so tests pass cleanly inside network-isolated sandboxes.
type handlerTransport struct {
	handler http.Handler
}

func (t handlerTransport) RoundTrip(req *http.Request) (*http.Response, error) {
	rec := httptest.NewRecorder()
	t.handler.ServeHTTP(rec, req)
	resp := rec.Result()
	resp.Request = req
	return resp, nil
}

func newTestHTTPClient(h http.Handler) *http.Client {
	return &http.Client{Transport: handlerTransport{handler: h}}
}

func TestConfigClientEndpointsAndETag(t *testing.T) {
	const apiKey = "test-secret-key"

	mux := http.NewServeMux()
	mux.HandleFunc("/api/v1/appliances/register", func(w http.ResponseWriter, r *http.Request) {
		if got := r.Header.Get("X-API-Key"); got != apiKey {
			http.Error(w, "unauthorized", http.StatusUnauthorized)
			return
		}
		var req RegisterRequest
		if err := json.NewDecoder(r.Body).Decode(&req); err != nil {
			http.Error(w, err.Error(), http.StatusBadRequest)
			return
		}
		_ = json.NewEncoder(w).Encode(ApplianceResponse{
			ID:         req.ID,
			TenantID:   req.TenantID,
			Name:       req.Name,
			Role:       req.Role,
			MaxCameras: req.MaxCameras,
			Status:     "online",
		})
	})

	mux.HandleFunc("/api/v1/appliances/app-1/heartbeat", func(w http.ResponseWriter, r *http.Request) {
		if got := r.Header.Get("X-API-Key"); got != apiKey {
			http.Error(w, "unauthorized", http.StatusUnauthorized)
			return
		}
		var payload HeartbeatPayload
		if err := json.NewDecoder(r.Body).Decode(&payload); err != nil {
			http.Error(w, err.Error(), http.StatusBadRequest)
			return
		}
		if payload.TenantID != "tenant-acme" || len(payload.CameraStatuses) != 1 {
			http.Error(w, "unexpected payload", http.StatusBadRequest)
			return
		}
		w.WriteHeader(http.StatusOK)
		_, _ = w.Write([]byte(`{"ok":true}`))
	})

	mux.HandleFunc("/api/v1/appliances/app-1/config", func(w http.ResponseWriter, r *http.Request) {
		if got := r.Header.Get("X-API-Key"); got != apiKey {
			http.Error(w, "unauthorized", http.StatusUnauthorized)
			return
		}
		if r.Header.Get("If-None-Match") == "rev-abc" {
			w.WriteHeader(http.StatusNotModified)
			return
		}
		w.Header().Set("ETag", "rev-abc")
		_, _ = w.Write([]byte(`{
			"revision": "rev-abc",
			"appliance_id": "app-1",
			"tenant_id": "tenant-acme",
			"cameras": [{
				"id": "cam-1",
				"name": "Lobby",
				"rtsp_url": "rtsp://localhost:8554/lobby",
				"enabled": true,
				"paused_until": "2026-12-28T12:00:00",
				"motion_threshold": 0.02,
				"keepalive_interval_sec": 60,
				"detectors": [{"key": "firearm", "threshold": 0.7}]
			}]
		}`))
	})

	mux.HandleFunc("/api/v1/appliances/app-1/reconcile", func(w http.ResponseWriter, r *http.Request) {
		if got := r.Header.Get("X-API-Key"); got != apiKey {
			http.Error(w, "unauthorized", http.StatusUnauthorized)
			return
		}
		_, _ = w.Write([]byte(`{"offline_appliances":["app-dead"],"reassigned_cameras":[{"camera_id":"cam-9","appliance_id":"app-1"}]}`))
	})

	mux.HandleFunc("/api/v1/appliances/app-1/discover-camera", func(w http.ResponseWriter, r *http.Request) {
		if got := r.Header.Get("X-API-Key"); got != apiKey {
			http.Error(w, "unauthorized", http.StatusUnauthorized)
			return
		}
		var req DiscoverCameraRequest
		if err := json.NewDecoder(r.Body).Decode(&req); err != nil {
			http.Error(w, err.Error(), http.StatusBadRequest)
			return
		}
		appID := "app-1"
		_ = json.NewEncoder(w).Encode(DiscoverCameraResponse{
			ID:          "cam-discovered",
			TenantID:    req.TenantID,
			ApplianceID: &appID,
			Name:        req.Name,
			RTSPURL:     req.RTSPURL,
			Status:      "online",
		})
	})

	c := NewConfigClient("http://config-backend.local", apiKey, newTestHTTPClient(mux))
	ctx := context.Background()

	reg, err := c.Register(ctx, RegisterRequest{
		ID:         "app-1",
		TenantID:   "tenant-acme",
		Name:       "Worker 1",
		Role:       "hybrid",
		MaxCameras: 40,
	})
	if err != nil {
		t.Fatalf("Register failed: %v", err)
	}
	if reg.ID != "app-1" {
		t.Fatalf("unexpected registered ID %q", reg.ID)
	}

	if err := c.SendHeartbeat(ctx, "app-1", HeartbeatPayload{
		TenantID: "tenant-acme",
		Role:     "hybrid",
		CameraStatuses: []CameraStatusReport{
			{CameraID: "cam-1", Status: "online", ConsecutiveFailures: 0, LastError: nil},
		},
	}); err != nil {
		t.Fatalf("SendHeartbeat failed: %v", err)
	}

	cfg, etag, modified, err := c.FetchConfig(ctx, "app-1", "")
	if err != nil {
		t.Fatalf("FetchConfig failed: %v", err)
	}
	if !modified || etag != "rev-abc" || len(cfg.Cameras) != 1 {
		t.Fatalf("unexpected FetchConfig result: modified=%v etag=%q cams=%d", modified, etag, len(cfg.Cameras))
	}
	if cfg.Cameras[0].PausedUntil == nil || cfg.Cameras[0].PausedUntil.Year() != 2026 {
		t.Fatalf("expected naive ISO paused_until to parse cleanly, got %+v", cfg.Cameras[0].PausedUntil)
	}

	cfg2, etag2, modified2, err := c.FetchConfig(ctx, "app-1", etag)
	if err != nil {
		t.Fatalf("FetchConfig 304 failed: %v", err)
	}
	if modified2 || cfg2 != nil || etag2 != "rev-abc" {
		t.Fatalf("expected 304 Not Modified, got modified=%v cfg=%v etag=%q", modified2, cfg2, etag2)
	}

	rec, err := c.Reconcile(ctx, "app-1")
	if err != nil {
		t.Fatalf("Reconcile failed: %v", err)
	}
	if len(rec.OfflineAppliances) != 1 || len(rec.ReassignedCameras) != 1 || rec.ReassignedCameras[0].CameraID != "cam-9" {
		t.Fatalf("unexpected reconcile response: %+v", rec)
	}

	disc, err := c.DiscoverCamera(ctx, "app-1", DiscoverCameraRequest{
		TenantID:     "tenant-acme",
		Name:         "Dock",
		RTSPURL:      "rtsp://localhost:8554/dock",
		DetectorKeys: []string{"firearm"},
	})
	if err != nil {
		t.Fatalf("DiscoverCamera failed: %v", err)
	}
	if disc.ID != "cam-discovered" {
		t.Fatalf("unexpected discover response: %+v", disc)
	}
}

func TestInferenceClientUploadClipAndRetry(t *testing.T) {
	const apiKey = "infer-key"
	tmpDir := t.TempDir()
	mp4Path := filepath.Join(tmpDir, "seg_00001.mp4")
	payloadBytes := []byte("fake-mp4-content-for-multipart-test")
	if err := os.WriteFile(mp4Path, payloadBytes, 0o600); err != nil {
		t.Fatal(err)
	}

	var attempts atomic.Int32
	handler := http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/api/v1/infer" || r.Method != http.MethodPost {
			http.NotFound(w, r)
			return
		}
		if r.Header.Get("X-API-Key") != apiKey {
			http.Error(w, "unauthorized", http.StatusUnauthorized)
			return
		}
		if err := r.ParseMultipartForm(10 << 20); err != nil {
			http.Error(w, err.Error(), http.StatusBadRequest)
			return
		}
		if r.FormValue("tenant_id") != "tenant-acme" ||
			r.FormValue("camera_id") != "cam-1" ||
			r.FormValue("appliance_id") != "app-1" ||
			r.FormValue("captured_at") == "" {
			http.Error(w, "missing form fields", http.StatusBadRequest)
			return
		}
		file, hdr, err := r.FormFile("file")
		if err != nil {
			http.Error(w, err.Error(), http.StatusBadRequest)
			return
		}
		defer file.Close()
		gotBytes, _ := io.ReadAll(file)
		if hdr.Filename != "seg_00001.mp4" || string(gotBytes) != string(payloadBytes) {
			http.Error(w, "file content mismatch", http.StatusBadRequest)
			return
		}

		// Simulate one transient 503 error to verify retry logic.
		if attempts.Add(1) == 1 {
			http.Error(w, "temporary overload", http.StatusServiceUnavailable)
			return
		}

		_ = json.NewEncoder(w).Encode(InferResponse{
			Status:       "pending_review",
			DetectionID:  "det-42",
			DetectorKey:  "firearm",
			Confidence:   0.93,
			AbortedEarly: true,
			FrameURL:     "/api/v1/evidence/det-42.jpg",
		})
	})

	ic := NewInferenceClient("http://inference-backend.local", apiKey, newTestHTTPClient(handler))
	res, err := ic.UploadClip(context.Background(), "tenant-acme", "cam-1", "app-1", time.Now().UTC(), mp4Path)
	if err != nil {
		t.Fatalf("UploadClip failed: %v", err)
	}
	if attempts.Load() != 2 {
		t.Fatalf("expected 2 attempts (1 transient 503 + 1 success), got %d", attempts.Load())
	}
	if res.Status != "pending_review" || res.DetectionID != "det-42" || !res.AbortedEarly {
		t.Fatalf("unexpected InferResponse: %+v", res)
	}
}

func TestInferenceClientAsync202And429Retry(t *testing.T) {
	const apiKey = "infer-key"
	tmpDir := t.TempDir()
	mp4Path := filepath.Join(tmpDir, "seg_00002.mp4")
	if err := os.WriteFile(mp4Path, []byte("async-clip-bytes"), 0o600); err != nil {
		t.Fatal(err)
	}

	var attempts atomic.Int32
	handler := http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if err := r.ParseMultipartForm(10 << 20); err != nil {
			http.Error(w, err.Error(), http.StatusBadRequest)
			return
		}
		if r.FormValue("mode") != "async" {
			http.Error(w, "expected mode=async", http.StatusBadRequest)
			return
		}
		if attempts.Add(1) == 1 {
			w.WriteHeader(http.StatusTooManyRequests)
			_, _ = w.Write([]byte(`{"detail":"queue full"}`))
			return
		}
		w.WriteHeader(http.StatusAccepted)
		_ = json.NewEncoder(w).Encode(InferResponse{
			Status:    "accepted",
			JobID:     "job-async-99",
			StatusURL: "/api/v1/infer/jobs/job-async-99",
		})
	})

	ic := NewInferenceClient("http://inference-backend.local", apiKey, newTestHTTPClient(handler))
	ic.SetInferAsync(true)

	res, err := ic.UploadClip(context.Background(), "tenant-acme", "cam-1", "app-1", time.Now().UTC(), mp4Path)
	if err != nil {
		t.Fatalf("UploadClip async failed: %v", err)
	}
	if attempts.Load() != 2 {
		t.Fatalf("expected 2 attempts (429 retry + 202), got %d", attempts.Load())
	}
	if res.Status != "accepted" || res.JobID != "job-async-99" {
		t.Fatalf("unexpected async InferResponse: %+v", res)
	}
}

func TestInferenceClientGCSSignedURLFlow(t *testing.T) {
	const apiKey = "tenant-key"
	tmpDir := t.TempDir()
	mp4Path := filepath.Join(tmpDir, "seg_gcs.mp4")
	payloadBytes := []byte("direct-to-gcs-video-bytes")
	if err := os.WriteFile(mp4Path, payloadBytes, 0o600); err != nil {
		t.Fatal(err)
	}

	var putReceived []byte
	var inferReq InferUriRequest

	mux := http.NewServeMux()
	mux.HandleFunc("/api/v1/uploads/sign", func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get("X-API-Key") != apiKey {
			http.Error(w, "unauthorized", http.StatusUnauthorized)
			return
		}
		var req SignedUploadRequest
		if err := json.NewDecoder(r.Body).Decode(&req); err != nil {
			http.Error(w, err.Error(), http.StatusBadRequest)
			return
		}
		_ = json.NewEncoder(w).Encode(SignedUploadResponse{
			UploadURL:    "http://gcs-signed.local/upload/ingest/tenant-acme/cam-1/seg_gcs.mp4",
			GCSURI:       "gs://test-bucket/ingest/tenant-acme/cam-1/seg_gcs.mp4",
			Bucket:       "test-bucket",
			BlobName:     "ingest/tenant-acme/cam-1/seg_gcs.mp4",
			Method:       "PUT",
			ContentType:  "video/mp4",
			ExpiresInSec: 300,
		})
	})
	mux.HandleFunc("/upload/ingest/tenant-acme/cam-1/seg_gcs.mp4", func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodPut {
			http.Error(w, "expected PUT", http.StatusMethodNotAllowed)
			return
		}
		if r.Header.Get("X-API-Key") != "" {
			http.Error(w, "must not send X-API-Key to GCS signed URL", http.StatusBadRequest)
			return
		}
		if r.Header.Get("Content-Type") != "video/mp4" {
			http.Error(w, "expected video/mp4", http.StatusBadRequest)
			return
		}
		putReceived, _ = io.ReadAll(r.Body)
		w.WriteHeader(http.StatusOK)
	})
	mux.HandleFunc("/api/v1/infer/uri", func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get("X-API-Key") != apiKey {
			http.Error(w, "unauthorized", http.StatusUnauthorized)
			return
		}
		if err := json.NewDecoder(r.Body).Decode(&inferReq); err != nil {
			http.Error(w, err.Error(), http.StatusBadRequest)
			return
		}
		w.WriteHeader(http.StatusAccepted)
		_ = json.NewEncoder(w).Encode(InferResponse{
			Status:     "accepted",
			JobID:      "job-gcs-77",
			StatusURL:  "/api/v1/infer/jobs/job-gcs-77",
			ClipGCSURI: inferReq.GCSURI,
		})
	})

	ic := NewInferenceClient("http://inference-backend.local", apiKey, newTestHTTPClient(mux))
	ic.SetUploadMode("gcs_signed_url")
	ic.SetInferAsync(true)

	res, err := ic.UploadClip(context.Background(), "tenant-acme", "cam-1", "app-1", time.Now().UTC(), mp4Path)
	if err != nil {
		t.Fatalf("UploadClip gcs_signed_url failed: %v", err)
	}
	if string(putReceived) != string(payloadBytes) {
		t.Fatalf("GCS PUT bytes mismatch: got %q", string(putReceived))
	}
	if inferReq.GCSURI != "gs://test-bucket/ingest/tenant-acme/cam-1/seg_gcs.mp4" || inferReq.Mode != "async" {
		t.Fatalf("unexpected InferUriRequest: %+v", inferReq)
	}
	if res.Status != "accepted" || res.JobID != "job-gcs-77" {
		t.Fatalf("unexpected InferResponse: %+v", res)
	}
}
