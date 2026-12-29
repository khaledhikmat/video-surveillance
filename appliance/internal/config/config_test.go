package config

import (
	"testing"
	"time"
)

func TestLoadDefaults(t *testing.T) {
	cfg, err := LoadWithEnv(nil, func(string) string { return "" })
	if err != nil {
		t.Fatalf("LoadWithEnv defaults failed: %v", err)
	}
	if cfg.TenantID != "tenant-acme" {
		t.Errorf("expected TenantID tenant-acme, got %q", cfg.TenantID)
	}
	if cfg.Role != RoleHybrid || !cfg.IsWorker() || !cfg.IsManager() {
		t.Errorf("expected hybrid role with both worker and manager enabled, got %q", cfg.Role)
	}
	if cfg.MaxCameras != 40 {
		t.Errorf("expected MaxCameras 40, got %d", cfg.MaxCameras)
	}
	if cfg.ConfigBackendURL != "http://localhost:8001" {
		t.Errorf("expected ConfigBackendURL http://localhost:8001, got %q", cfg.ConfigBackendURL)
	}
	if cfg.InferenceBackendURL != "http://localhost:8000" {
		t.Errorf("expected InferenceBackendURL http://localhost:8000, got %q", cfg.InferenceBackendURL)
	}
	if cfg.APIKey != "acme-dev-api-key" {
		t.Errorf("expected default APIKey, got %q", cfg.APIKey)
	}
	if cfg.PollInterval != 5*time.Second || cfg.HeartbeatInterval != 10*time.Second || cfg.ReconcileInterval != 10*time.Second {
		t.Errorf("unexpected default intervals: poll=%s hb=%s reconcile=%s", cfg.PollInterval, cfg.HeartbeatInterval, cfg.ReconcileInterval)
	}
	if cfg.SegmentDuration != 5*time.Second || cfg.StallTimeout != 15*time.Second {
		t.Errorf("unexpected segment/stall defaults: seg=%s stall=%s", cfg.SegmentDuration, cfg.StallTimeout)
	}
	if cfg.UploadWorkers != 8 || cfg.UploadQueueSize != 64 {
		t.Errorf("unexpected upload defaults: workers=%d queue=%d", cfg.UploadWorkers, cfg.UploadQueueSize)
	}
}

func TestLoadEnvAndFlagOverrides(t *testing.T) {
	env := map[string]string{
		"TENANT_ID":          "tenant-beta",
		"APPLIANCE_ID":       "app-worker-1",
		"APPLIANCE_ROLE":     "worker",
		"MAX_CAMERAS":        "50",
		"CONFIG_BACKEND_URL": "http://cfg:9001/",
		"POLL_INTERVAL":      "2s",
		"DISCOVERY_FILE":     "/tmp/cameras.json",
	}
	cfg, err := LoadWithEnv(
		[]string{"-role", "manager", "-max-cameras", "60", "-api-key", "custom-key"},
		func(k string) string { return env[k] },
	)
	if err != nil {
		t.Fatalf("LoadWithEnv failed: %v", err)
	}
	if cfg.TenantID != "tenant-beta" {
		t.Errorf("expected tenant-beta, got %q", cfg.TenantID)
	}
	if cfg.Role != RoleManager || cfg.IsWorker() || !cfg.IsManager() {
		t.Errorf("expected manager role override, got %q", cfg.Role)
	}
	if cfg.MaxCameras != 60 {
		t.Errorf("expected MaxCameras=60 from flag, got %d", cfg.MaxCameras)
	}
	if cfg.ConfigBackendURL != "http://cfg:9001" {
		t.Errorf("expected trimmed ConfigBackendURL, got %q", cfg.ConfigBackendURL)
	}
	if cfg.APIKey != "custom-key" {
		t.Errorf("expected APIKey custom-key, got %q", cfg.APIKey)
	}
	if cfg.PollInterval != 2*time.Second {
		t.Errorf("expected PollInterval 2s, got %s", cfg.PollInterval)
	}
	if cfg.DiscoveryFile != "/tmp/cameras.json" {
		t.Errorf("expected DiscoveryFile /tmp/cameras.json, got %q", cfg.DiscoveryFile)
	}
}

func TestLoadInvalidRole(t *testing.T) {
	_, err := LoadWithEnv([]string{"-role", "invalid"}, func(string) string { return "" })
	if err == nil {
		t.Fatal("expected error for invalid role")
	}
}
