package camera

import (
	"context"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"video-detectors/appliance/internal/client"
	"video-detectors/appliance/internal/config"
	"video-detectors/appliance/internal/motion"
)

type stubConfigAPI struct {
	mu         sync.Mutex
	configs    []client.CameraConfig
	revision   string
	heartbeats []client.HeartbeatPayload
}

func (s *stubConfigAPI) FetchConfig(_ context.Context, _, etag string) (*client.ApplianceConfigResponse, string, bool, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if etag != "" && etag == s.revision {
		return nil, etag, false, nil
	}
	cams := make([]client.CameraConfig, len(s.configs))
	copy(cams, s.configs)
	return &client.ApplianceConfigResponse{
		Revision:    s.revision,
		ApplianceID: "app-1",
		TenantID:    "tenant-acme",
		Cameras:     cams,
	}, s.revision, true, nil
}

func (s *stubConfigAPI) SendHeartbeat(_ context.Context, _ string, payload client.HeartbeatPayload) error {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.heartbeats = append(s.heartbeats, payload)
	return nil
}

type stubInferenceAPI struct {
	mu      sync.Mutex
	uploads []string
	blockCh chan struct{}
}

func (s *stubInferenceAPI) UploadClip(ctx context.Context, _, cameraID, _ string, _ time.Time, mp4Path string) (*client.InferResponse, error) {
	if s.blockCh != nil {
		select {
		case <-s.blockCh:
		case <-ctx.Done():
			return nil, ctx.Err()
		}
	}
	s.mu.Lock()
	s.uploads = append(s.uploads, cameraID+":"+filepath.Base(mp4Path))
	s.mu.Unlock()
	return &client.InferResponse{Status: "clear"}, nil
}

type stubAnalyzer struct {
	decision motion.Decision
}

func (a *stubAnalyzer) AnalyzeFile(_ context.Context, _ string, _ float64, _ int) (motion.Decision, error) {
	return a.decision, nil
}

type fakeStreamRunner struct {
	runFn func(ctx context.Context, rtspURL, outputPattern string, segmentDuration time.Duration) error
}

func (f *fakeStreamRunner) Run(ctx context.Context, rtspURL, outputPattern string, segmentDuration time.Duration) error {
	return f.runFn(ctx, rtspURL, outputPattern, segmentDuration)
}

func waitUntil(t *testing.T, timeout time.Duration, cond func() bool, desc string) {
	t.Helper()
	deadline := time.Now().Add(timeout)
	for time.Now().Before(deadline) {
		if cond() {
			return
		}
		time.Sleep(15 * time.Millisecond)
	}
	t.Fatalf("timed out waiting for %s", desc)
}

func TestPoolManagerReconciliationAndZeroDetectors(t *testing.T) {
	var starts atomic.Int32
	var activeStreams atomic.Int32

	runner := &fakeStreamRunner{
		runFn: func(ctx context.Context, _, _ string, _ time.Duration) error {
			starts.Add(1)
			activeStreams.Add(1)
			defer activeStreams.Add(-1)
			<-ctx.Done()
			return ctx.Err()
		},
	}

	cfgAPI := &stubConfigAPI{
		revision: "rev-1",
		configs: []client.CameraConfig{
			{
				ID:        "cam-1",
				Name:      "Lobby",
				RTSPURL:   "rtsp://localhost:8554/lobby",
				Enabled:   true,
				Detectors: []client.DetectorConfig{{Key: "firearm", Threshold: 0.7}},
			},
			{
				ID:        "cam-nodet",
				Name:      "Hallway No Detector",
				RTSPURL:   "rtsp://localhost:8554/hall",
				Enabled:   true,
				Detectors: nil, // No detectors -> should NOT start ffmpeg capture
			},
		},
	}

	appCfg := config.Config{
		TenantID:          "tenant-acme",
		ApplianceID:       "app-1",
		Role:              config.RoleWorker,
		MaxCameras:        40,
		PollInterval:      50 * time.Millisecond,
		HeartbeatInterval: 100 * time.Millisecond,
		SegmentDuration:   5 * time.Second,
		StallTimeout:      5 * time.Second,
		UploadWorkers:     2,
		UploadQueueSize:   8,
		StorageDir:        t.TempDir(),
	}

	pm := NewPoolManager(appCfg, cfgAPI, &stubInferenceAPI{}, PoolManagerOptions{
		StreamRunnerFactory: func(string) StreamRunner { return runner },
		AnalyzerFactory:     func(string) ClipAnalyzer { return &stubAnalyzer{decision: motion.Decision{ShouldUpload: true, Reason: "motion_detected"}} },
		ScanInterval:        20 * time.Millisecond,
	})

	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	pm.workerCtx = ctx
	pm.StartUploadWorkers(ctx)
	defer pm.Shutdown()

	if err := pm.PollOnce(ctx); err != nil {
		t.Fatalf("PollOnce failed: %v", err)
	}

	waitUntil(t, 2*time.Second, func() bool {
		return activeStreams.Load() == 1 && len(pm.ActiveWorkerIDs()) == 2
	}, "cam-1 stream active and cam-nodet idle")

	// Live update cam-1 threshold without restarting stream, and remove cam-nodet.
	cfgAPI.mu.Lock()
	cfgAPI.revision = "rev-2"
	cfgAPI.configs = []client.CameraConfig{
		{
			ID:              "cam-1",
			Name:            "Lobby",
			RTSPURL:         "rtsp://localhost:8554/lobby",
			Enabled:         true,
			MotionThreshold: 0.05,
			Detectors:       []client.DetectorConfig{{Key: "firearm", Threshold: 0.8}},
		},
	}
	cfgAPI.mu.Unlock()

	if err := pm.PollOnce(ctx); err != nil {
		t.Fatalf("PollOnce rev-2 failed: %v", err)
	}
	if ids := pm.ActiveWorkerIDs(); len(ids) != 1 || ids[0] != "cam-1" {
		t.Fatalf("expected only cam-1 remaining, got %v", ids)
	}
	if starts.Load() != 1 {
		t.Fatalf("expected live config update not to restart stream, got starts=%d", starts.Load())
	}
}

func TestWorkerPauseAndAutoResume(t *testing.T) {
	var activeStreams atomic.Int32
	var totalStarts atomic.Int32

	runner := &fakeStreamRunner{
		runFn: func(ctx context.Context, _, _ string, _ time.Duration) error {
			totalStarts.Add(1)
			activeStreams.Add(1)
			defer activeStreams.Add(-1)
			<-ctx.Done()
			return ctx.Err()
		},
	}

	cam := client.CameraConfig{
		ID:        "cam-pause",
		Name:      "Lobby",
		RTSPURL:   "rtsp://localhost:8554/lobby",
		Enabled:   true,
		Detectors: []client.DetectorConfig{{Key: "fire", Threshold: 0.7}},
	}

	w := NewWorker(cam, WorkerOptions{
		TenantID:     "tenant-acme",
		ApplianceID:  "app-1",
		StorageDir:   t.TempDir(),
		StallTimeout: 5 * time.Second,
		ScanInterval: 20 * time.Millisecond,
		StreamRunner: runner,
		Analyzer:     &stubAnalyzer{},
	})

	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	w.Start(ctx)
	defer w.Stop()

	waitUntil(t, 2*time.Second, func() bool {
		return activeStreams.Load() == 1
	}, "initial stream start")

	// Pause camera for 250ms -> stream must stop immediately and status become "paused".
	pauseUntil := &client.FlexibleTime{Time: time.Now().UTC().Add(250 * time.Millisecond)}
	camPaused := cam
	camPaused.PausedUntil = pauseUntil
	w.UpdateConfig(camPaused)

	waitUntil(t, 2*time.Second, func() bool {
		return activeStreams.Load() == 0 && w.Status().Status == "paused"
	}, "stream stopped during pause")

	// Once paused_until elapses, worker must automatically restart streaming!
	waitUntil(t, 2*time.Second, func() bool {
		return activeStreams.Load() == 1 && totalStarts.Load() >= 2
	}, "stream auto-resumed after pause expired")
}

func TestWorkerFailureWatchdogAndRecovery(t *testing.T) {
	var failMode atomic.Bool
	failMode.Store(true)

	var urgentEvents atomic.Int32
	var mu sync.Mutex
	var seenStatuses []string

	runner := &fakeStreamRunner{
		runFn: func(ctx context.Context, _, outputPattern string, _ time.Duration) error {
			if failMode.Load() {
				return errors.New("connection refused")
			}
			// Produce two segment files so seg_00000.mp4 is finalized and processed.
			dir := filepath.Dir(outputPattern)
			_ = os.WriteFile(filepath.Join(dir, "seg_00000.mp4"), []byte("clip0"), 0o600)
			_ = os.WriteFile(filepath.Join(dir, "seg_00001.mp4"), []byte("clip1"), 0o600)
			<-ctx.Done()
			return ctx.Err()
		},
	}

	var uploaded atomic.Int32
	w := NewWorker(client.CameraConfig{
		ID:        "cam-flaky",
		Name:      "Dock",
		RTSPURL:   "rtsp://localhost:8554/dock",
		Enabled:   true,
		Detectors: []client.DetectorConfig{{Key: "firearm", Threshold: 0.7}},
	}, WorkerOptions{
		TenantID:         "tenant-acme",
		ApplianceID:      "app-1",
		StorageDir:       t.TempDir(),
		StallTimeout:     5 * time.Second,
		ScanInterval:     20 * time.Millisecond,
		FailureThreshold: 2,
		BackoffBase:      20 * time.Millisecond,
		BackoffMax:       60 * time.Millisecond,
		StreamRunner:     runner,
		Analyzer:         &stubAnalyzer{decision: motion.Decision{ShouldUpload: true, MotionScore: 0.2, Reason: "motion_detected"}},
		OnUpload: func(job UploadJob) bool {
			uploaded.Add(1)
			_ = os.Remove(job.FilePath)
			return true
		},
		OnStatusChange: func(status client.CameraStatusReport, urgent bool) {
			mu.Lock()
			seenStatuses = append(seenStatuses, status.Status)
			mu.Unlock()
			if urgent {
				urgentEvents.Add(1)
			}
		},
	})

	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	w.Start(ctx)
	defer w.Stop()

	// Expect transition to failing after 2 consecutive failures + urgent heartbeat callback.
	waitUntil(t, 2*time.Second, func() bool {
		st := w.Status()
		return st.Status == "failing" && st.ConsecutiveFailures >= 2 && st.LastError != nil && urgentEvents.Load() >= 1
	}, "camera failing transition")

	// Restore camera stream -> expect segment upload & recovery back to online.
	failMode.Store(false)
	waitUntil(t, 2*time.Second, func() bool {
		st := w.Status()
		return st.Status == "online" && st.ConsecutiveFailures == 0 && uploaded.Load() >= 1
	}, "camera recovery to online")
}

func TestUploadQueueDropOldestBackpressureAndCleanup(t *testing.T) {
	tmpDir := t.TempDir()
	appCfg := config.Config{
		TenantID:        "tenant-acme",
		ApplianceID:     "app-1",
		Role:            config.RoleWorker,
		MaxCameras:      40,
		UploadWorkers:   1,
		UploadQueueSize: 2,
		StorageDir:      tmpDir,
	}

	infer := &stubInferenceAPI{blockCh: make(chan struct{})}
	pm := NewPoolManager(appCfg, nil, infer, PoolManagerOptions{})

	makeFile := func(name string) string {
		p := filepath.Join(tmpDir, name)
		if err := os.WriteFile(p, []byte("mp4-bytes-"+name), 0o600); err != nil {
			t.Fatal(err)
		}
		return p
	}

	// Enqueue 4 jobs into a queue of capacity 2 before upload workers start:
	// seg_0 and seg_1 should be dropped (and deleted from disk); seg_2 and seg_3 remain.
	files := make([]string, 4)
	for i := 0; i < 4; i++ {
		files[i] = makeFile(fmt.Sprintf("seg_%05d.mp4", i))
		pm.EnqueueUpload(UploadJob{
			TenantID:    "tenant-acme",
			CameraID:    "cam-1",
			ApplianceID: "app-1",
			FilePath:    files[i],
			CapturedAt:  time.Now().UTC(),
		})
	}

	if got := pm.DroppedUploads(); got != 2 {
		t.Fatalf("expected 2 dropped uploads, got %d", got)
	}
	for i := 0; i < 2; i++ {
		if _, err := os.Stat(files[i]); !os.IsNotExist(err) {
			t.Fatalf("expected dropped file %s to be deleted", files[i])
		}
	}
	for i := 2; i < 4; i++ {
		if _, err := os.Stat(files[i]); err != nil {
			t.Fatalf("expected queued file %s to still exist, got err=%v", files[i], err)
		}
	}

	// Start upload worker, unblock inference, and verify seg_2 & seg_3 upload and get cleaned up.
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	pm.StartUploadWorkers(ctx)
	close(infer.blockCh)

	waitUntil(t, 2*time.Second, func() bool {
		return pm.UploadedClips() == 2
	}, "remaining 2 clips uploaded")

	pm.Shutdown()

	for i := 2; i < 4; i++ {
		if _, err := os.Stat(files[i]); !os.IsNotExist(err) {
			t.Fatalf("expected uploaded file %s to be cleaned up", files[i])
		}
	}
}

func TestWorkerStallWatchdog(t *testing.T) {
	// Stream runner blocks forever without producing any segment files -> must trip stall watchdog.
	runner := &fakeStreamRunner{
		runFn: func(ctx context.Context, _, _ string, _ time.Duration) error {
			<-ctx.Done()
			return ctx.Err()
		},
	}

	w := NewWorker(client.CameraConfig{
		ID:        "cam-stalled",
		Name:      "Stalled Cam",
		RTSPURL:   "rtsp://localhost:8554/stalled",
		Enabled:   true,
		Detectors: []client.DetectorConfig{{Key: "fire", Threshold: 0.7}},
	}, WorkerOptions{
		TenantID:         "tenant-acme",
		ApplianceID:      "app-1",
		StorageDir:       t.TempDir(),
		StallTimeout:     60 * time.Millisecond,
		ScanInterval:     15 * time.Millisecond,
		FailureThreshold: 1,
		BackoffBase:      20 * time.Millisecond,
		BackoffMax:       40 * time.Millisecond,
		StreamRunner:     runner,
		Analyzer:         &stubAnalyzer{},
	})

	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	w.Start(ctx)
	defer w.Stop()

	waitUntil(t, 2*time.Second, func() bool {
		st := w.Status()
		return st.Status == "failing" && st.ConsecutiveFailures >= 1 && st.LastError != nil
	}, "stall watchdog triggers failing state")
}

func TestFFmpegStreamRunnerBuildArgs(t *testing.T) {
	r := NewFFmpegStreamRunner("ffmpeg")
	rtspArgs := r.BuildArgs("rtsp://localhost:8554/lobby", "/tmp/seg_%05d.mp4", 5*time.Second)
	foundTCP := false
	for i := 0; i < len(rtspArgs)-1; i++ {
		if rtspArgs[i] == "-rtsp_transport" && rtspArgs[i+1] == "tcp" {
			foundTCP = true
		}
	}
	if !foundTCP {
		t.Fatalf("expected -rtsp_transport tcp in RTSP args: %v", rtspArgs)
	}

	fileArgs := r.BuildArgs("file:///tmp/sample.mp4", "/tmp/seg_%05d.mp4", 5*time.Second)
	foundLoop := false
	for i := 0; i < len(fileArgs)-1; i++ {
		if fileArgs[i] == "-stream_loop" && fileArgs[i+1] == "-1" {
			foundLoop = true
		}
	}
	if !foundLoop {
		t.Fatalf("expected -stream_loop -1 in file:// args: %v", fileArgs)
	}
}

