package camera

import (
	"context"
	"log/slog"
	"os"
	"sort"
	"sync"
	"sync/atomic"
	"time"

	"video-detectors/appliance/internal/client"
	"video-detectors/appliance/internal/config"
	"video-detectors/appliance/internal/motion"
)

// ConfigAPI defines the configuration-backend operations required by PoolManager.
type ConfigAPI interface {
	FetchConfig(ctx context.Context, applianceID, etag string) (*client.ApplianceConfigResponse, string, bool, error)
	SendHeartbeat(ctx context.Context, applianceID string, payload client.HeartbeatPayload) error
}

// InferenceAPI defines the inference-backend upload operation required by PoolManager.
type InferenceAPI interface {
	UploadClip(ctx context.Context, tenantID, cameraID, applianceID string, capturedAt time.Time, mp4Path string) (*client.InferResponse, error)
}

// PoolManagerOptions allows injecting test doubles and timing overrides into PoolManager.
type PoolManagerOptions struct {
	StreamRunnerFactory func(cameraID string) StreamRunner
	AnalyzerFactory     func(cameraID string) ClipAnalyzer
	ScanInterval        time.Duration
	FailureThreshold    int
	BackoffBase         time.Duration
	BackoffMax          time.Duration
	Now                 func() time.Time
	Logger              *slog.Logger
}

// PoolManager reconciles assigned camera workers, manages the bounded upload worker pool
// with drop-oldest backpressure, and sends periodic/urgent heartbeats.
type PoolManager struct {
	cfg             config.Config
	configClient    ConfigAPI
	inferenceClient InferenceAPI
	opts            PoolManagerOptions

	mu          sync.Mutex
	workers     map[string]*Worker
	lastETag    string
	workerCtx   context.Context

	uploadMu       sync.Mutex
	uploadCh       chan UploadJob
	uploadClosed   bool
	uploadWG       sync.WaitGroup
	droppedUploads atomic.Uint64
	uploadedClips  atomic.Uint64

	urgentHeartbeatCh chan struct{}
}

// NewPoolManager creates a PoolManager ready to run camera workers and upload workers.
func NewPoolManager(cfg config.Config, configClient ConfigAPI, inferenceClient InferenceAPI, opts PoolManagerOptions) *PoolManager {
	if opts.Logger == nil {
		opts.Logger = slog.Default()
	}
	if opts.Now == nil {
		opts.Now = time.Now
	}
	if opts.StreamRunnerFactory == nil {
		opts.StreamRunnerFactory = func(string) StreamRunner {
			return NewFFmpegStreamRunner(cfg.FFmpegPath)
		}
	}
	if opts.AnalyzerFactory == nil {
		opts.AnalyzerFactory = func(string) ClipAnalyzer {
			return motion.NewAnalyzer(motion.NewFFmpegFrameExtractor(cfg.FFmpegPath))
		}
	}

	queueSize := cfg.UploadQueueSize
	if queueSize <= 0 {
		queueSize = 64
	}

	return &PoolManager{
		cfg:               cfg,
		configClient:      configClient,
		inferenceClient:   inferenceClient,
		opts:              opts,
		workers:           make(map[string]*Worker),
		uploadCh:          make(chan UploadJob, queueSize),
		urgentHeartbeatCh: make(chan struct{}, 1),
	}
}

// DroppedUploads returns the number of queued clips dropped due to backpressure.
func (m *PoolManager) DroppedUploads() uint64 {
	return m.droppedUploads.Load()
}

// UploadedClips returns the number of clips successfully uploaded to inference-backend.
func (m *PoolManager) UploadedClips() uint64 {
	return m.uploadedClips.Load()
}

// ActiveWorkerIDs returns a sorted slice of currently supervised camera IDs.
func (m *PoolManager) ActiveWorkerIDs() []string {
	m.mu.Lock()
	defer m.mu.Unlock()
	ids := make([]string, 0, len(m.workers))
	for id := range m.workers {
		ids = append(ids, id)
	}
	sort.Strings(ids)
	return ids
}

// SnapshotStatuses collects health reports from all active camera workers.
func (m *PoolManager) SnapshotStatuses() []client.CameraStatusReport {
	m.mu.Lock()
	workers := make([]*Worker, 0, len(m.workers))
	for _, w := range m.workers {
		workers = append(workers, w)
	}
	m.mu.Unlock()

	statuses := make([]client.CameraStatusReport, 0, len(workers))
	for _, w := range workers {
		statuses = append(statuses, w.Status())
	}
	sort.Slice(statuses, func(i, j int) bool {
		return statuses[i].CameraID < statuses[j].CameraID
	})
	return statuses
}

// EnqueueUpload places a non-stagnant clip onto the bounded upload channel using
// drop-oldest backpressure. The PoolManager assumes ownership of deleting the file.
func (m *PoolManager) EnqueueUpload(job UploadJob) bool {
	m.uploadMu.Lock()
	defer m.uploadMu.Unlock()

	if m.uploadClosed {
		_ = os.Remove(job.FilePath)
		return false
	}

	select {
	case m.uploadCh <- job:
		return true
	default:
		// Queue is full: evict oldest clip and clean up its temp MP4 file.
		select {
		case oldest := <-m.uploadCh:
			_ = os.Remove(oldest.FilePath)
			m.droppedUploads.Add(1)
			m.opts.Logger.Warn("upload queue full; dropped oldest clip",
				"dropped_camera_id", oldest.CameraID,
				"dropped_file", oldest.FilePath,
				"incoming_camera_id", job.CameraID,
			)
		default:
		}

		select {
		case m.uploadCh <- job:
			return true
		default:
			_ = os.Remove(job.FilePath)
			m.droppedUploads.Add(1)
			return false
		}
	}
}

// TriggerUrgentHeartbeat requests an immediate out-of-band heartbeat.
func (m *PoolManager) TriggerUrgentHeartbeat() {
	select {
	case m.urgentHeartbeatCh <- struct{}{}:
	default:
	}
}

// ReconcileCameras starts newly assigned workers, updates existing ones live,
// and stops workers for removed cameras.
func (m *PoolManager) ReconcileCameras(parentCtx context.Context, cameras []client.CameraConfig) {
	desired := make(map[string]client.CameraConfig, len(cameras))
	for _, cam := range cameras {
		desired[cam.ID] = cam
	}

	var toStop []*Worker

	m.mu.Lock()
	for id, w := range m.workers {
		if _, ok := desired[id]; !ok {
			toStop = append(toStop, w)
			delete(m.workers, id)
		}
	}

	for id, cam := range desired {
		if existing, ok := m.workers[id]; ok {
			existing.UpdateConfig(cam)
			continue
		}
		if len(m.workers) >= m.cfg.MaxCameras {
			m.opts.Logger.Warn("max camera capacity reached; skipping camera",
				"camera_id", id, "max_cameras", m.cfg.MaxCameras)
			continue
		}

		w := NewWorker(cam, WorkerOptions{
			TenantID:         m.cfg.TenantID,
			ApplianceID:      m.cfg.ApplianceID,
			StorageDir:       m.cfg.StorageDir,
			SegmentDuration:  m.cfg.SegmentDuration,
			StallTimeout:     m.cfg.StallTimeout,
			ScanInterval:     m.opts.ScanInterval,
			FailureThreshold: m.opts.FailureThreshold,
			BackoffBase:      m.opts.BackoffBase,
			BackoffMax:       m.opts.BackoffMax,
			StreamRunner:     m.opts.StreamRunnerFactory(id),
			Analyzer:         m.opts.AnalyzerFactory(id),
			OnUpload:         m.EnqueueUpload,
			OnStatusChange: func(status client.CameraStatusReport, urgent bool) {
				if urgent {
					m.TriggerUrgentHeartbeat()
				}
			},
			Now:    m.opts.Now,
			Logger: m.opts.Logger,
		})
		m.workers[id] = w
		w.Start(parentCtx)
		m.opts.Logger.Info("started camera worker", "camera_id", id, "name", cam.Name)
	}
	m.mu.Unlock()

	for _, w := range toStop {
		w.Stop()
		m.opts.Logger.Info("stopped removed camera worker", "camera_id", w.Status().CameraID)
	}
}

// PollOnce fetches desired camera configuration and reconciles workers when modified.
func (m *PoolManager) PollOnce(ctx context.Context) error {
	if m.configClient == nil {
		return nil
	}
	m.mu.Lock()
	etag := m.lastETag
	workerCtx := m.workerCtx
	m.mu.Unlock()
	if workerCtx == nil {
		workerCtx = ctx
	}

	resp, newETag, modified, err := m.configClient.FetchConfig(ctx, m.cfg.ApplianceID, etag)
	if err != nil {
		return err
	}
	if !modified || resp == nil {
		return nil
	}

	m.mu.Lock()
	m.lastETag = newETag
	m.mu.Unlock()

	m.ReconcileCameras(workerCtx, resp.Cameras)
	return nil
}

// SendHeartbeatOnce sends a heartbeat containing all current camera statuses.
func (m *PoolManager) SendHeartbeatOnce(ctx context.Context) error {
	if m.configClient == nil {
		return nil
	}
	payload := client.HeartbeatPayload{
		TenantID:       m.cfg.TenantID,
		Role:           m.cfg.Role,
		CameraStatuses: m.SnapshotStatuses(),
	}
	return m.configClient.SendHeartbeat(ctx, m.cfg.ApplianceID, payload)
}

// StartUploadWorkers starts the bounded upload worker goroutine pool.
func (m *PoolManager) StartUploadWorkers(ctx context.Context) {
	count := m.cfg.UploadWorkers
	if count <= 0 {
		count = 8
	}
	for i := 0; i < count; i++ {
		m.uploadWG.Add(1)
		go m.uploadWorkerLoop(ctx, i)
	}
}

func (m *PoolManager) uploadWorkerLoop(ctx context.Context, workerIdx int) {
	defer m.uploadWG.Done()
	for job := range m.uploadCh {
		func(j UploadJob) {
			defer os.Remove(j.FilePath)
			if ctx.Err() != nil || m.inferenceClient == nil {
				return
			}
			res, err := m.inferenceClient.UploadClip(
				ctx,
				j.TenantID,
				j.CameraID,
				j.ApplianceID,
				j.CapturedAt,
				j.FilePath,
			)
			if err != nil {
				m.opts.Logger.Warn("clip upload failed",
					"worker", workerIdx,
					"camera_id", j.CameraID,
					"error", err,
				)
				return
			}
			m.uploadedClips.Add(1)
			m.opts.Logger.Info("clip uploaded for inference",
				"camera_id", j.CameraID,
				"reason", j.Reason,
				"motion_score", j.MotionScore,
				"status", res.Status,
				"detection_id", res.DetectionID,
				"detector_key", res.DetectorKey,
			)
		}(job)
	}
}

// Shutdown stops all camera workers, closes the upload queue, and drains pending clip files.
func (m *PoolManager) Shutdown() {
	m.mu.Lock()
	workers := make([]*Worker, 0, len(m.workers))
	for id, w := range m.workers {
		workers = append(workers, w)
		delete(m.workers, id)
	}
	m.mu.Unlock()

	for _, w := range workers {
		w.Stop()
	}

	m.uploadMu.Lock()
	if !m.uploadClosed {
		m.uploadClosed = true
		close(m.uploadCh)
	}
	m.uploadMu.Unlock()

	m.uploadWG.Wait()
}

// Run runs the config polling loop, heartbeat loop, camera workers, and upload worker pool
// until ctx is cancelled, then performs a clean shutdown.
func (m *PoolManager) Run(ctx context.Context) error {
	m.mu.Lock()
	m.workerCtx = ctx
	m.mu.Unlock()

	if err := os.MkdirAll(m.cfg.StorageDir, 0o755); err != nil {
		return err
	}

	m.StartUploadWorkers(ctx)
	defer m.Shutdown()

	if err := m.PollOnce(ctx); err != nil {
		m.opts.Logger.Warn("initial config poll failed", "error", err)
	}
	if err := m.SendHeartbeatOnce(ctx); err != nil {
		m.opts.Logger.Warn("initial heartbeat failed", "error", err)
	}

	pollTicker := time.NewTicker(m.cfg.PollInterval)
	defer pollTicker.Stop()

	hbTicker := time.NewTicker(m.cfg.HeartbeatInterval)
	defer hbTicker.Stop()

	for {
		select {
		case <-ctx.Done():
			return nil
		case <-pollTicker.C:
			if err := m.PollOnce(ctx); err != nil && ctx.Err() == nil {
				m.opts.Logger.Warn("config poll failed", "error", err)
			}
		case <-hbTicker.C:
			if err := m.SendHeartbeatOnce(ctx); err != nil && ctx.Err() == nil {
				m.opts.Logger.Warn("heartbeat failed", "error", err)
			}
		case <-m.urgentHeartbeatCh:
			if err := m.SendHeartbeatOnce(ctx); err != nil && ctx.Err() == nil {
				m.opts.Logger.Warn("urgent heartbeat failed", "error", err)
			}
		}
	}
}
