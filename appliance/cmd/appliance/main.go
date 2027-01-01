package main

import (
	"context"
	"errors"
	"log/slog"
	"os"
	"os/signal"
	"sync"
	"syscall"
	"time"

	"video-detectors/appliance/internal/camera"
	"video-detectors/appliance/internal/client"
	"video-detectors/appliance/internal/config"
	"video-detectors/appliance/internal/supervisor"
)

func main() {
	logger := slog.New(slog.NewTextHandler(os.Stdout, &slog.HandlerOptions{Level: slog.LevelInfo}))

	cfg, err := config.Load(os.Args[1:])
	if err != nil {
		logger.Error("failed to load configuration", "error", err)
		os.Exit(1)
	}

	logger.Info("starting video-detectors appliance",
		"tenant_id", cfg.TenantID,
		"appliance_id", cfg.ApplianceID,
		"name", cfg.ApplianceName,
		"role", cfg.Role,
		"max_cameras", cfg.MaxCameras,
		"upload_mode", cfg.UploadMode,
		"infer_async", cfg.InferAsync,
		"report_upload_metrics", cfg.ReportUploadMetrics,
		"config_backend", cfg.ConfigBackendURL,
		"inference_backend", cfg.InferenceBackendURL,
	)

	ctx, stop := signal.NotifyContext(context.Background(), syscall.SIGINT, syscall.SIGTERM)
	defer stop()

	configClient := client.NewConfigClient(cfg.ConfigBackendURL, cfg.APIKey, nil)
	inferenceClient := client.NewInferenceClient(cfg.InferenceBackendURL, cfg.APIKey, nil)
	inferenceClient.SetUploadMode(cfg.UploadMode)
	inferenceClient.SetInferAsync(cfg.InferAsync)
	inferenceClient.SetReportUploadMetrics(cfg.ReportUploadMetrics)

	regResp, err := registerWithRetry(ctx, configClient, cfg, logger)
	if err != nil {
		if errors.Is(err, context.Canceled) {
			logger.Info("appliance shutdown requested before registration completed")
			return
		}
		logger.Error("appliance registration failed", "error", err)
		os.Exit(1)
	}
	if regResp != nil && regResp.ID != "" {
		cfg.ApplianceID = regResp.ID
	}
	logger.Info("registered appliance with configuration-backend",
		"appliance_id", cfg.ApplianceID,
		"tenant_id", cfg.TenantID,
		"role", cfg.Role,
	)

	var wg sync.WaitGroup

	if cfg.IsWorker() {
		poolMgr := camera.NewPoolManager(cfg, configClient, inferenceClient, camera.PoolManagerOptions{
			Logger: logger,
		})
		wg.Add(1)
		go func() {
			defer wg.Done()
			if err := poolMgr.Run(ctx); err != nil {
				logger.Error("worker pool manager exited with error", "error", err)
			}
		}()
	} else {
		// Dedicated manager appliance still sends heartbeats so control plane marks it online.
		wg.Add(1)
		go func() {
			defer wg.Done()
			runManagerHeartbeats(ctx, configClient, cfg, logger)
		}()
	}

	if cfg.IsManager() {
		sup := supervisor.NewManagerSupervisor(cfg, configClient, logger)
		wg.Add(1)
		go func() {
			defer wg.Done()
			if err := sup.Run(ctx); err != nil {
				logger.Error("manager supervisor exited with error", "error", err)
			}
		}()
	}

	<-ctx.Done()
	logger.Info("shutdown signal received; stopping appliance workers")
	wg.Wait()
	logger.Info("appliance stopped cleanly")
}

func registerWithRetry(ctx context.Context, configClient *client.ConfigClient, cfg config.Config, logger *slog.Logger) (*client.ApplianceResponse, error) {
	req := client.RegisterRequest{
		ID:         cfg.ApplianceID,
		TenantID:   cfg.TenantID,
		Name:       cfg.ApplianceName,
		Role:       cfg.Role,
		MaxCameras: cfg.MaxCameras,
	}

	backoff := time.Second
	const maxBackoff = 15 * time.Second

	for {
		resp, err := configClient.Register(ctx, req)
		if err == nil {
			return resp, nil
		}
		if ctx.Err() != nil {
			return nil, ctx.Err()
		}
		logger.Warn("configuration-backend registration failed; retrying",
			"url", cfg.ConfigBackendURL, "backoff", backoff, "error", err)

		timer := time.NewTimer(backoff)
		select {
		case <-ctx.Done():
			timer.Stop()
			return nil, ctx.Err()
		case <-timer.C:
		}
		backoff *= 2
		if backoff > maxBackoff {
			backoff = maxBackoff
		}
	}
}

func runManagerHeartbeats(ctx context.Context, configClient *client.ConfigClient, cfg config.Config, logger *slog.Logger) {
	send := func() {
		err := configClient.SendHeartbeat(ctx, cfg.ApplianceID, client.HeartbeatPayload{
			TenantID:       cfg.TenantID,
			Role:           cfg.Role,
			CameraStatuses: []client.CameraStatusReport{},
		})
		if err != nil && ctx.Err() == nil {
			logger.Warn("manager heartbeat failed", "error", err)
		}
	}

	send()
	ticker := time.NewTicker(cfg.HeartbeatInterval)
	defer ticker.Stop()

	for {
		select {
		case <-ctx.Done():
			return
		case <-ticker.C:
			send()
		}
	}
}
