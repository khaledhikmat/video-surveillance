package supervisor

import (
	"context"
	"encoding/json"
	"os"
	"path/filepath"
	"sync"
	"testing"
	"time"

	"video-detectors/appliance/internal/client"
	"video-detectors/appliance/internal/config"
)

type stubSupervisorAPI struct {
	mu             sync.Mutex
	reconcileCalls int
	discovered     []client.DiscoverCameraRequest
}

func (s *stubSupervisorAPI) Reconcile(_ context.Context, _ string) (*client.ReconcileResponse, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.reconcileCalls++
	return &client.ReconcileResponse{
		OfflineAppliances: []json.RawMessage{json.RawMessage(`"app-worker-old"`)},
		ReassignedCameras: []client.ReassignedCamera{{CameraID: "cam-7", ApplianceID: "app-worker-2"}},
	}, nil
}

func (s *stubSupervisorAPI) DiscoverCamera(_ context.Context, applianceID string, req client.DiscoverCameraRequest) (*client.DiscoverCameraResponse, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.discovered = append(s.discovered, req)
	return &client.DiscoverCameraResponse{
		ID:          "cam-new",
		TenantID:    req.TenantID,
		ApplianceID: &applianceID,
		Name:        req.Name,
		RTSPURL:     req.RTSPURL,
		Status:      "online",
	}, nil
}

func TestManagerSupervisorReconcileAndDiscoveryFile(t *testing.T) {
	tmpDir := t.TempDir()
	discFile := filepath.Join(tmpDir, "discovered.json")

	api := &stubSupervisorAPI{}
	cfg := config.Config{
		TenantID:          "tenant-acme",
		ApplianceID:       "app-mgr-1",
		Role:              config.RoleManager,
		ReconcileInterval: 50 * time.Millisecond,
		DiscoveryFile:     discFile,
	}

	sup := NewManagerSupervisor(cfg, api, nil)
	ctx := context.Background()

	// Missing discovery file should not error.
	count, err := sup.ScanDiscoveryFileOnce(ctx)
	if err != nil || count != 0 {
		t.Fatalf("expected 0 discoveries for missing file, got count=%d err=%v", count, err)
	}

	// Write discovery file with 2 cameras (object format).
	manifest := `{
		"cameras": [
			{"name": "Gate North", "rtsp_url": "rtsp://localhost:8554/gate", "location": "North", "detector_keys": ["firearm"]},
			{"name": "Boiler Room", "rtsp_url": "rtsp://localhost:8554/boiler", "detector_keys": ["fire"]}
		]
	}`
	if err := os.WriteFile(discFile, []byte(manifest), 0o600); err != nil {
		t.Fatal(err)
	}

	count, err = sup.ScanDiscoveryFileOnce(ctx)
	if err != nil || count != 2 {
		t.Fatalf("expected 2 discovered cameras, got count=%d err=%v", count, err)
	}

	// Re-scanning the same file should be idempotent (0 new discoveries).
	count, err = sup.ScanDiscoveryFileOnce(ctx)
	if err != nil || count != 0 {
		t.Fatalf("expected idempotent rescan (0 new), got count=%d err=%v", count, err)
	}

	// Appending a 3rd camera in array format should report only the new URL.
	manifest2 := `[
		{"name": "Gate North", "rtsp_url": "rtsp://localhost:8554/gate"},
		{"name": "Lobby South", "rtsp_url": "rtsp://localhost:8554/lobby-s", "detector_keys": ["crowd"]}
	]`
	if err := os.WriteFile(discFile, []byte(manifest2), 0o600); err != nil {
		t.Fatal(err)
	}

	count, err = sup.ScanDiscoveryFileOnce(ctx)
	if err != nil || count != 1 {
		t.Fatalf("expected 1 new camera on second manifest, got count=%d err=%v", count, err)
	}

	rec, err := sup.ReconcileOnce(ctx)
	if err != nil {
		t.Fatalf("ReconcileOnce failed: %v", err)
	}
	if len(rec.ReassignedCameras) != 1 || rec.ReassignedCameras[0].CameraID != "cam-7" {
		t.Fatalf("unexpected reconcile response: %+v", rec)
	}

	api.mu.Lock()
	defer api.mu.Unlock()
	if api.reconcileCalls != 1 || len(api.discovered) != 3 {
		t.Fatalf("expected 1 reconcile and 3 total discoveries, got reconcile=%d discovered=%d", api.reconcileCalls, len(api.discovered))
	}
}
