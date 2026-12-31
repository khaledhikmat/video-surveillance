package supervisor

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"os"
	"strings"
	"sync"
	"time"

	"video-detectors/appliance/internal/client"
	"video-detectors/appliance/internal/config"
)

// SupervisorAPI defines the configuration-backend endpoints used by the manager role.
type SupervisorAPI interface {
	Reconcile(ctx context.Context, applianceID string) (*client.ReconcileResponse, error)
	DiscoverCamera(ctx context.Context, applianceID string, req client.DiscoverCameraRequest) (*client.DiscoverCameraResponse, error)
}

// DiscoveredCamera represents one entry in an optional DISCOVERY_FILE manifest.
type DiscoveredCamera struct {
	Name         string   `json:"name"`
	RTSPURL      string   `json:"rtsp_url"`
	Location     string   `json:"location,omitempty"`
	DetectorKeys []string `json:"detector_keys,omitempty"`
}

// ManagerSupervisor runs periodic fleet reconciliation (offline worker detection +
// orphaned/unassigned camera rebalancing) and watches an optional local discovery file.
type ManagerSupervisor struct {
	cfg    config.Config
	api    SupervisorAPI
	logger *slog.Logger

	mu         sync.Mutex
	discovered map[string]bool
}

// NewManagerSupervisor constructs a ManagerSupervisor.
func NewManagerSupervisor(cfg config.Config, api SupervisorAPI, logger *slog.Logger) *ManagerSupervisor {
	if logger == nil {
		logger = slog.Default()
	}
	return &ManagerSupervisor{
		cfg:        cfg,
		api:        api,
		logger:     logger,
		discovered: make(map[string]bool),
	}
}

// ReconcileOnce calls POST /api/v1/appliances/{id}/reconcile and logs changes.
func (s *ManagerSupervisor) ReconcileOnce(ctx context.Context) (*client.ReconcileResponse, error) {
	if s.api == nil {
		return nil, nil
	}
	resp, err := s.api.Reconcile(ctx, s.cfg.ApplianceID)
	if err != nil {
		return nil, err
	}
	if resp != nil && (len(resp.OfflineAppliances) > 0 || len(resp.ReassignedCameras) > 0) {
		s.logger.Info("fleet reconciliation applied",
			"appliance_id", s.cfg.ApplianceID,
			"offline_appliances", len(resp.OfflineAppliances),
			"reassigned_cameras", len(resp.ReassignedCameras),
		)
	}
	return resp, nil
}

// ScanDiscoveryFileOnce reads DISCOVERY_FILE (if configured) and auto-pairs any new RTSP URLs.
func (s *ManagerSupervisor) ScanDiscoveryFileOnce(ctx context.Context) (int, error) {
	path := strings.TrimSpace(s.cfg.DiscoveryFile)
	if path == "" || s.api == nil {
		return 0, nil
	}

	raw, err := os.ReadFile(path)
	if err != nil {
		if errors.Is(err, os.ErrNotExist) {
			return 0, nil
		}
		return 0, fmt.Errorf("read discovery file %q: %w", path, err)
	}
	raw = bytes.TrimSpace(raw)
	if len(raw) == 0 {
		return 0, nil
	}

	entries, err := parseDiscoveryManifest(raw)
	if err != nil {
		return 0, fmt.Errorf("parse discovery file %q: %w", path, err)
	}

	reportedCount := 0
	var firstErr error
	for _, entry := range entries {
		rtspURL := strings.TrimSpace(entry.RTSPURL)
		if rtspURL == "" {
			continue
		}
		if s.isDiscovered(rtspURL) {
			continue
		}

		name := strings.TrimSpace(entry.Name)
		if name == "" {
			name = "Discovered Camera"
		}

		resp, err := s.api.DiscoverCamera(ctx, s.cfg.ApplianceID, client.DiscoverCameraRequest{
			TenantID:     s.cfg.TenantID,
			Name:         name,
			RTSPURL:      rtspURL,
			Location:     entry.Location,
			DetectorKeys: entry.DetectorKeys,
		})
		if err != nil {
			s.logger.Warn("auto-discovery report failed",
				"rtsp_url", rtspURL, "name", name, "error", err)
			if firstErr == nil {
				firstErr = err
			}
			continue
		}

		s.markDiscovered(rtspURL)
		reportedCount++
		assignedTo := "unassigned"
		if resp != nil && resp.ApplianceID != nil && *resp.ApplianceID != "" {
			assignedTo = *resp.ApplianceID
		}
		s.logger.Info("discovered camera registered",
			"name", name,
			"rtsp_url", rtspURL,
			"assigned_appliance_id", assignedTo,
		)
	}
	return reportedCount, firstErr
}

// Run executes the manager reconciliation and discovery watch loop until ctx is cancelled.
func (s *ManagerSupervisor) Run(ctx context.Context) error {
	s.logger.Info("starting manager supervisor",
		"appliance_id", s.cfg.ApplianceID,
		"reconcile_interval", s.cfg.ReconcileInterval,
		"discovery_file", s.cfg.DiscoveryFile,
	)

	s.tick(ctx)

	ticker := time.NewTicker(s.cfg.ReconcileInterval)
	defer ticker.Stop()

	for {
		select {
		case <-ctx.Done():
			return nil
		case <-ticker.C:
			s.tick(ctx)
		}
	}
}

func (s *ManagerSupervisor) tick(ctx context.Context) {
	if _, err := s.ScanDiscoveryFileOnce(ctx); err != nil && ctx.Err() == nil {
		s.logger.Warn("discovery file scan failed", "error", err)
	}
	if _, err := s.ReconcileOnce(ctx); err != nil && ctx.Err() == nil {
		s.logger.Warn("fleet reconcile failed", "error", err)
	}
}

func (s *ManagerSupervisor) isDiscovered(rtspURL string) bool {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.discovered[rtspURL]
}

func (s *ManagerSupervisor) markDiscovered(rtspURL string) {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.discovered[rtspURL] = true
}

func parseDiscoveryManifest(raw []byte) ([]DiscoveredCamera, error) {
	// Support either a top-level JSON array [...] or an object {"cameras": [...]}.
	if raw[0] == '[' {
		var list []DiscoveredCamera
		if err := json.Unmarshal(raw, &list); err != nil {
			return nil, err
		}
		return list, nil
	}
	var wrapper struct {
		Cameras []DiscoveredCamera `json:"cameras"`
	}
	if err := json.Unmarshal(raw, &wrapper); err != nil {
		return nil, err
	}
	return wrapper.Cameras, nil
}
