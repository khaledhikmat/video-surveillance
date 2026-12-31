package camera

import (
	"bytes"
	"context"
	"errors"
	"fmt"
	"log/slog"
	"os"
	"os/exec"
	"path/filepath"
	"sort"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"time"

	"video-detectors/appliance/internal/client"
	"video-detectors/appliance/internal/motion"
)

var (
	errConfigReload  = errors.New("camera config changed")
	errStreamStalled = errors.New("segment stall timeout exceeded")
)

// UploadJob represents a completed, non-stagnant MP4 clip ready to upload.
type UploadJob struct {
	TenantID    string
	CameraID    string
	ApplianceID string
	FilePath    string
	CapturedAt  time.Time
	MotionScore float64
	Reason      string
}

// ClipAnalyzer evaluates whether an MP4 clip has enough motion (or keepalive elapsed) to upload.
type ClipAnalyzer interface {
	AnalyzeFile(ctx context.Context, mp4Path string, threshold float64, keepaliveSec int) (motion.Decision, error)
}

// StreamRunner runs a continuous capture process writing segmented MP4 files matching outputPattern.
type StreamRunner interface {
	Run(ctx context.Context, rtspURL string, outputPattern string, segmentDuration time.Duration) error
}

// FFmpegStreamRunner pulls RTSP (or file:// in local dev) streams using ffmpeg with zero video re-encoding.
type FFmpegStreamRunner struct {
	FFmpegPath string
}

// NewFFmpegStreamRunner constructs an FFmpegStreamRunner.
func NewFFmpegStreamRunner(ffmpegPath string) *FFmpegStreamRunner {
	if ffmpegPath == "" {
		ffmpegPath = "ffmpeg"
	}
	return &FFmpegStreamRunner{FFmpegPath: ffmpegPath}
}

// BuildArgs builds the ffmpeg command arguments for either an RTSP URL or a local file:// input.
func (r *FFmpegStreamRunner) BuildArgs(rtspURL, outputPattern string, segmentDuration time.Duration) []string {
	segSec := int(segmentDuration.Seconds())
	if segSec <= 0 {
		segSec = 5
	}
	segStr := strconv.Itoa(segSec)

	args := []string{"-hide_banner", "-loglevel", "error"}
	if strings.HasPrefix(rtspURL, "file://") {
		localPath := strings.TrimPrefix(rtspURL, "file://")
		args = append(args, "-stream_loop", "-1", "-re", "-i", localPath)
	} else {
		args = append(args, "-rtsp_transport", "tcp", "-i", rtspURL)
	}
	args = append(args,
		"-c:v", "copy",
		"-an",
		"-f", "segment",
		"-segment_time", segStr,
		"-reset_timestamps", "1",
		"-movflags", "+faststart",
		outputPattern,
	)
	return args
}

// Run executes ffmpeg until ctx is cancelled or ffmpeg exits.
func (r *FFmpegStreamRunner) Run(ctx context.Context, rtspURL string, outputPattern string, segmentDuration time.Duration) error {
	args := r.BuildArgs(rtspURL, outputPattern, segmentDuration)
	cmd := exec.CommandContext(ctx, r.FFmpegPath, args...)
	cmd.WaitDelay = 3 * time.Second
	var stderr tailBuffer
	stderr.limit = 1024
	cmd.Stderr = &stderr

	err := cmd.Run()
	if ctx.Err() != nil {
		return ctx.Err()
	}
	if err != nil {
		msg := strings.TrimSpace(stderr.String())
		if msg != "" {
			return fmt.Errorf("ffmpeg exited (%w): %s", err, msg)
		}
		return fmt.Errorf("ffmpeg exited: %w", err)
	}
	return nil
}

// tailBuffer keeps only the last `limit` bytes written to it.
type tailBuffer struct {
	buf   bytes.Buffer
	limit int
}

func (tb *tailBuffer) Write(p []byte) (int, error) {
	n := len(p)
	if tb.limit <= 0 {
		return n, nil
	}
	if len(p) >= tb.limit {
		tb.buf.Reset()
		tb.buf.Write(p[len(p)-tb.limit:])
		return n, nil
	}
	if tb.buf.Len()+len(p) > tb.limit {
		excess := tb.buf.Len() + len(p) - tb.limit
		tb.buf.Next(excess)
	}
	tb.buf.Write(p)
	return n, nil
}

func (tb *tailBuffer) String() string {
	return tb.buf.String()
}

// WorkerOptions configures a single camera Worker.
type WorkerOptions struct {
	TenantID         string
	ApplianceID      string
	StorageDir       string
	SegmentDuration  time.Duration
	StallTimeout     time.Duration
	ScanInterval     time.Duration
	FailureThreshold int
	BackoffBase      time.Duration
	BackoffMax       time.Duration
	StreamRunner     StreamRunner
	Analyzer         ClipAnalyzer
	OnUpload         func(UploadJob) bool
	OnStatusChange   func(status client.CameraStatusReport, urgent bool)
	Now              func() time.Time
	Logger           *slog.Logger
}

// Worker supervises one camera's RTSP capture, segment scanning, motion filtering,
// pause/disable lifecycle, and failure recovery with exponential backoff.
type Worker struct {
	opts WorkerOptions

	mu     sync.RWMutex
	cfg    client.CameraConfig
	status client.CameraStatusReport

	configUpdated chan struct{}
	cancel        context.CancelFunc
	done          chan struct{}
	stopOnce      sync.Once
	runSeq        atomic.Uint64
}

// NewWorker initializes a Worker for camera cfg (call Start to launch its goroutine).
func NewWorker(cfg client.CameraConfig, opts WorkerOptions) *Worker {
	if opts.SegmentDuration <= 0 {
		opts.SegmentDuration = 5 * time.Second
	}
	if opts.StallTimeout <= 0 {
		opts.StallTimeout = 15 * time.Second
	}
	if opts.ScanInterval <= 0 {
		opts.ScanInterval = 500 * time.Millisecond
	}
	if opts.FailureThreshold <= 0 {
		opts.FailureThreshold = 2
	}
	if opts.BackoffBase <= 0 {
		opts.BackoffBase = 2 * time.Second
	}
	if opts.BackoffMax <= 0 {
		opts.BackoffMax = 30 * time.Second
	}
	if opts.StreamRunner == nil {
		opts.StreamRunner = NewFFmpegStreamRunner("ffmpeg")
	}
	if opts.Analyzer == nil {
		opts.Analyzer = motion.NewAnalyzer(motion.NewFFmpegFrameExtractor("ffmpeg"))
	}
	if opts.Now == nil {
		opts.Now = time.Now
	}
	if opts.Logger == nil {
		opts.Logger = slog.Default()
	}

	initialStatus := "online"
	if !cfg.Enabled {
		initialStatus = "offline"
	} else if cfg.PausedUntil != nil && cfg.PausedUntil.After(opts.Now().UTC()) {
		initialStatus = "paused"
	}

	return &Worker{
		opts: opts,
		cfg:  cfg,
		status: client.CameraStatusReport{
			CameraID: cfg.ID,
			Status:   initialStatus,
		},
		configUpdated: make(chan struct{}, 1),
		done:          make(chan struct{}),
	}
}

// Start launches the supervised worker goroutine.
func (w *Worker) Start(parentCtx context.Context) {
	ctx, cancel := context.WithCancel(parentCtx)
	w.mu.Lock()
	w.cancel = cancel
	w.mu.Unlock()

	go func() {
		defer close(w.done)
		w.run(ctx)
	}()
}

// Stop cancels the worker and waits for its goroutine and child ffmpeg process to exit.
func (w *Worker) Stop() {
	w.stopOnce.Do(func() {
		w.mu.RLock()
		cancel := w.cancel
		w.mu.RUnlock()
		if cancel != nil {
			cancel()
		}
	})
	<-w.done
}

// UpdateConfig updates the camera configuration live and wakes the control loop.
func (w *Worker) UpdateConfig(cfg client.CameraConfig) {
	w.mu.Lock()
	w.cfg = cfg
	w.mu.Unlock()
	select {
	case w.configUpdated <- struct{}{}:
	default:
	}
}

// Status returns a snapshot of the camera's current health status.
func (w *Worker) Status() client.CameraStatusReport {
	w.mu.RLock()
	defer w.mu.RUnlock()
	cp := w.status
	if cp.LastError != nil {
		errCopy := *cp.LastError
		cp.LastError = &errCopy
	}
	return cp
}

func (w *Worker) currentConfig() client.CameraConfig {
	w.mu.RLock()
	defer w.mu.RUnlock()
	cp := w.cfg
	if w.cfg.PausedUntil != nil {
		t := *w.cfg.PausedUntil
		cp.PausedUntil = &t
	}
	if len(w.cfg.Detectors) > 0 {
		cp.Detectors = make([]client.DetectorConfig, len(w.cfg.Detectors))
		copy(cp.Detectors, w.cfg.Detectors)
	}
	return cp
}

func (w *Worker) shouldCapture(cfg client.CameraConfig, now time.Time) (active bool, idleStatus string, pauseRemaining time.Duration) {
	if !cfg.Enabled {
		return false, "offline", 0
	}
	if cfg.PausedUntil != nil && !cfg.PausedUntil.IsZero() && cfg.PausedUntil.After(now) {
		return false, "paused", cfg.PausedUntil.Sub(now)
	}
	if len(cfg.Detectors) == 0 {
		return false, "online", 0
	}
	return true, "online", 0
}

func (w *Worker) setStatus(status string, consecutiveFailures int, lastErr *string, urgent bool) {
	w.mu.Lock()
	changed := w.status.Status != status || w.status.ConsecutiveFailures != consecutiveFailures
	w.status.Status = status
	w.status.ConsecutiveFailures = consecutiveFailures
	w.status.LastError = lastErr
	snapshot := w.status
	if snapshot.LastError != nil {
		errCopy := *snapshot.LastError
		snapshot.LastError = &errCopy
	}
	w.mu.Unlock()

	if (changed || urgent) && w.opts.OnStatusChange != nil {
		w.opts.OnStatusChange(snapshot, urgent)
	}
}

func (w *Worker) run(ctx context.Context) {
	for {
		if ctx.Err() != nil {
			return
		}

		cfg := w.currentConfig()
		now := w.opts.Now().UTC()
		active, idleStatus, pauseRemaining := w.shouldCapture(cfg, now)

		if !active {
			w.setStatus(idleStatus, 0, nil, false)
			if pauseRemaining > 0 {
				w.opts.Logger.Info("camera paused; waiting for resume",
					"camera_id", cfg.ID, "resume_in", pauseRemaining.Round(time.Millisecond))
				timer := time.NewTimer(pauseRemaining)
				select {
				case <-ctx.Done():
					timer.Stop()
					return
				case <-w.configUpdated:
					timer.Stop()
				case <-timer.C:
				}
			} else {
				select {
				case <-ctx.Done():
					return
				case <-w.configUpdated:
				}
			}
			continue
		}

		err := w.captureSession(ctx, cfg.ID, cfg.RTSPURL)
		if ctx.Err() != nil {
			return
		}
		if errors.Is(err, errConfigReload) {
			continue
		}

		// Stream exited unexpectedly or stalled: update failure state & wait with exponential backoff.
		backoff := w.recordFailure(cfg.ID, err)
		w.opts.Logger.Warn("camera stream failed; scheduling reconnect",
			"camera_id", cfg.ID, "backoff", backoff, "error", err)

		timer := time.NewTimer(backoff)
		select {
		case <-ctx.Done():
			timer.Stop()
			return
		case <-w.configUpdated:
			timer.Stop()
		case <-timer.C:
		}
	}
}

func (w *Worker) recordFailure(cameraID string, err error) time.Duration {
	errMsg := "stream failed"
	if err != nil {
		errMsg = err.Error()
	}

	w.mu.Lock()
	w.status.ConsecutiveFailures++
	failures := w.status.ConsecutiveFailures
	w.status.LastError = &errMsg
	urgent := false
	if failures >= w.opts.FailureThreshold {
		if w.status.Status != "failing" {
			urgent = true
		}
		w.status.Status = "failing"
	}
	snapshot := w.status
	errCopy := errMsg
	snapshot.LastError = &errCopy
	w.mu.Unlock()

	if w.opts.OnStatusChange != nil {
		w.opts.OnStatusChange(snapshot, urgent)
	}

	return computeBackoff(failures, w.opts.BackoffBase, w.opts.BackoffMax)
}

func computeBackoff(failures int, base, max time.Duration) time.Duration {
	if failures <= 1 {
		if base > max {
			return max
		}
		return base
	}
	d := base
	for i := 1; i < failures; i++ {
		if d >= max/2 {
			return max
		}
		d *= 2
	}
	if d > max {
		return max
	}
	return d
}

func (w *Worker) captureSession(ctx context.Context, cameraID, rtspURL string) error {
	seq := w.runSeq.Add(1)
	camDir := filepath.Join(w.opts.StorageDir, sanitizePathPart(cameraID), fmt.Sprintf("run_%d", seq))
	if err := os.MkdirAll(camDir, 0o755); err != nil {
		return fmt.Errorf("create camera segment dir: %w", err)
	}

	outputPattern := filepath.Join(camDir, "seg_%05d.mp4")
	runCtx, runCancel := context.WithCancel(ctx)
	defer runCancel()

	streamErrCh := make(chan error, 1)
	go func() {
		streamErrCh <- w.opts.StreamRunner.Run(runCtx, rtspURL, outputPattern, w.opts.SegmentDuration)
	}()

	processed := make(map[string]bool)
	fileSizes := make(map[string]int64)
	lastProgressAt := w.opts.Now().UTC()

	// Ensure any unqueued files in this run directory are cleaned up once the session ends.
	cleanupDir := func() {
		entries, err := os.ReadDir(camDir)
		if err != nil {
			return
		}
		for _, e := range entries {
			if !processed[e.Name()] {
				_ = os.Remove(filepath.Join(camDir, e.Name()))
			}
		}
		// Remove the run directory if empty (if uploaded files are still pending in queue, ignore).
		_ = os.Remove(camDir)
	}

	ticker := time.NewTicker(w.opts.ScanInterval)
	defer ticker.Stop()

	for {
		select {
		case <-ctx.Done():
			runCancel()
			<-streamErrCh
			cleanupDir()
			return ctx.Err()

		case <-w.configUpdated:
			cfg := w.currentConfig()
			active, _, _ := w.shouldCapture(cfg, w.opts.Now().UTC())
			if !active || cfg.RTSPURL != rtspURL {
				runCancel()
				<-streamErrCh
				cleanupDir()
				return errConfigReload
			}

		case streamErr := <-streamErrCh:
			// Process any finalized segments left on disk before reporting exit.
			w.scanDirectory(ctx, camDir, processed, fileSizes, &lastProgressAt, false)
			cleanupDir()
			if ctx.Err() != nil {
				return ctx.Err()
			}
			if streamErr != nil {
				return streamErr
			}
			return errors.New("stream process exited unexpectedly")

		case <-ticker.C:
			// Also check if pause window started or camera was disabled even without a new signal.
			cfg := w.currentConfig()
			active, _, _ := w.shouldCapture(cfg, w.opts.Now().UTC())
			if !active || cfg.RTSPURL != rtspURL {
				runCancel()
				<-streamErrCh
				cleanupDir()
				return errConfigReload
			}

			w.scanDirectory(ctx, camDir, processed, fileSizes, &lastProgressAt, false)

			if w.opts.Now().UTC().Sub(lastProgressAt) >= w.opts.StallTimeout {
				runCancel()
				<-streamErrCh
				cleanupDir()
				return errStreamStalled
			}
		}
	}
}

func (w *Worker) scanDirectory(
	ctx context.Context,
	camDir string,
	processed map[string]bool,
	fileSizes map[string]int64,
	lastProgressAt *time.Time,
	finalizeLatest bool,
) {
	entries, err := os.ReadDir(camDir)
	if err != nil {
		return
	}

	var segs []string
	for _, e := range entries {
		if e.IsDir() {
			continue
		}
		name := e.Name()
		if strings.HasPrefix(name, "seg_") && strings.HasSuffix(name, ".mp4") {
			segs = append(segs, name)
			if info, statErr := e.Info(); statErr == nil {
				prevSize, seen := fileSizes[name]
				if !seen || info.Size() > prevSize {
					fileSizes[name] = info.Size()
					*lastProgressAt = w.opts.Now().UTC()
				}
			}
		}
	}
	sort.Strings(segs)

	if len(segs) == 0 {
		return
	}

	// Any segment before the latest segment is guaranteed closed by ffmpeg's segment muxer.
	limit := len(segs) - 1
	if finalizeLatest {
		limit = len(segs)
	}
	for i := 0; i < limit; i++ {
		name := segs[i]
		if processed[name] {
			continue
		}
		processed[name] = true
		fullPath := filepath.Join(camDir, name)
		w.processSegment(ctx, fullPath)
	}
}

func (w *Worker) processSegment(ctx context.Context, segPath string) {
	// Mark camera healthy upon receiving a completed segment.
	w.mu.RLock()
	wasFailing := w.status.Status == "failing" || w.status.ConsecutiveFailures > 0
	w.mu.RUnlock()
	if wasFailing {
		w.setStatus("online", 0, nil, true)
	} else {
		w.setStatus("online", 0, nil, false)
	}

	cfg := w.currentConfig()
	active, _, _ := w.shouldCapture(cfg, w.opts.Now().UTC())
	if !active {
		_ = os.Remove(segPath)
		return
	}

	decision, err := w.opts.Analyzer.AnalyzeFile(ctx, segPath, cfg.MotionThreshold, cfg.KeepaliveIntervalSec)
	if err != nil {
		w.opts.Logger.Warn("motion analysis failed; dropping segment",
			"camera_id", cfg.ID, "file", segPath, "error", err)
		_ = os.Remove(segPath)
		return
	}

	if !decision.ShouldUpload {
		w.opts.Logger.Debug("stagnant clip dropped",
			"camera_id", cfg.ID,
			"score", decision.MotionScore,
			"reason", decision.Reason,
		)
		_ = os.Remove(segPath)
		return
	}

	job := UploadJob{
		TenantID:    w.opts.TenantID,
		CameraID:    cfg.ID,
		ApplianceID: w.opts.ApplianceID,
		FilePath:    segPath,
		CapturedAt:  w.opts.Now().UTC(),
		MotionScore: decision.MotionScore,
		Reason:      decision.Reason,
	}

	if w.opts.OnUpload == nil || !w.opts.OnUpload(job) {
		_ = os.Remove(segPath)
	}
}

func sanitizePathPart(s string) string {
	var b strings.Builder
	for _, r := range s {
		if (r >= 'a' && r <= 'z') || (r >= 'A' && r <= 'Z') || (r >= '0' && r <= '9') || r == '-' || r == '_' {
			b.WriteRune(r)
		} else {
			b.WriteByte('_')
		}
	}
	if b.Len() == 0 {
		return "camera"
	}
	return b.String()
}
