package motion

import (
	"bytes"
	"context"
	"errors"
	"fmt"
	"os/exec"
	"sync"
	"time"
)

const (
	DefaultFrameWidth      = 160
	DefaultFrameHeight     = 90
	DefaultFrameSize       = DefaultFrameWidth * DefaultFrameHeight
	DefaultMotionThreshold = 0.02
)

// Decision is the result of evaluating a 5-second video clip for camera activity.
type Decision struct {
	ShouldUpload bool
	MotionScore  float64
	IntraScore   float64
	InterScore   float64
	FrameCount   int
	Reason       string
}

// FrameExtractor extracts low-resolution grayscale raw frames from an MP4 file.
type FrameExtractor interface {
	ExtractFrames(ctx context.Context, mp4Path string) ([][]byte, error)
}

// FFmpegFrameExtractor extracts 1 fps 160x90 8-bit grayscale frames using ffmpeg.
type FFmpegFrameExtractor struct {
	FFmpegPath string
	Width      int
	Height     int
}

// NewFFmpegFrameExtractor returns an extractor using the given ffmpeg binary path.
func NewFFmpegFrameExtractor(ffmpegPath string) *FFmpegFrameExtractor {
	if ffmpegPath == "" {
		ffmpegPath = "ffmpeg"
	}
	return &FFmpegFrameExtractor{
		FFmpegPath: ffmpegPath,
		Width:      DefaultFrameWidth,
		Height:     DefaultFrameHeight,
	}
}

// ExtractFrames invokes ffmpeg to decode 1 fps grayscale frames from mp4Path.
func (e *FFmpegFrameExtractor) ExtractFrames(ctx context.Context, mp4Path string) ([][]byte, error) {
	w := e.Width
	h := e.Height
	if w <= 0 {
		w = DefaultFrameWidth
	}
	if h <= 0 {
		h = DefaultFrameHeight
	}
	vf := fmt.Sprintf("fps=1,scale=%d:%d,format=gray", w, h)
	cmd := exec.CommandContext(
		ctx,
		e.FFmpegPath,
		"-hide_banner",
		"-v", "error",
		"-i", mp4Path,
		"-vf", vf,
		"-f", "rawvideo",
		"-",
	)
	var stdout, stderr bytes.Buffer
	cmd.Stdout = &stdout
	cmd.Stderr = &stderr
	if err := cmd.Run(); err != nil {
		return nil, fmt.Errorf("ffmpeg frame extraction failed (%w): %s", err, bytes.TrimSpace(stderr.Bytes()))
	}
	return SplitGrayFrames(stdout.Bytes(), w, h)
}

// SplitGrayFrames slices raw concatenated grayscale bytes into individual width*height frames.
func SplitGrayFrames(raw []byte, width, height int) ([][]byte, error) {
	if width <= 0 || height <= 0 {
		return nil, fmt.Errorf("invalid frame dimensions %dx%d", width, height)
	}
	frameSize := width * height
	count := len(raw) / frameSize
	if count == 0 {
		return nil, nil
	}
	frames := make([][]byte, count)
	for i := 0; i < count; i++ {
		start := i * frameSize
		frame := make([]byte, frameSize)
		copy(frame, raw[start:start+frameSize])
		frames[i] = frame
	}
	return frames, nil
}

// FrameMAD computes the normalized Mean Absolute Difference in [0.0, 1.0]
// between two equally sized 8-bit grayscale frames.
func FrameMAD(a, b []byte) (float64, error) {
	if len(a) != len(b) {
		return 0, fmt.Errorf("frame length mismatch: %d vs %d", len(a), len(b))
	}
	if len(a) == 0 {
		return 0, errors.New("empty frame")
	}
	var sum uint64
	for i := range a {
		if a[i] >= b[i] {
			sum += uint64(a[i] - b[i])
		} else {
			sum += uint64(b[i] - a[i])
		}
	}
	return float64(sum) / (float64(len(a)) * 255.0), nil
}

// ChangedPixelRatio computes the fraction [0.0, 1.0] of pixels whose absolute
// intensity difference strictly exceeds pixelDiffThreshold.
func ChangedPixelRatio(a, b []byte, pixelDiffThreshold uint8) (float64, error) {
	if len(a) != len(b) {
		return 0, fmt.Errorf("frame length mismatch: %d vs %d", len(a), len(b))
	}
	if len(a) == 0 {
		return 0, errors.New("empty frame")
	}
	var changed int
	for i := range a {
		var diff uint8
		if a[i] >= b[i] {
			diff = a[i] - b[i]
		} else {
			diff = b[i] - a[i]
		}
		if diff > pixelDiffThreshold {
			changed++
		}
	}
	return float64(changed) / float64(len(a)), nil
}

// ScoreFrames computes:
//   - intraMAD: max frame-to-frame MAD across consecutive frames inside a clip
//   - interMAD: MAD between this clip's middle frame and prevRef (if provided with matching length)
//   - maxScore: max(intraMAD, interMAD)
//   - nextRef: a defensive copy of the clip's representative reference frame
func ScoreFrames(frames [][]byte, prevRef []byte) (intraMAD, interMAD, maxScore float64, nextRef []byte) {
	if len(frames) == 0 {
		return 0, 0, 0, prevRef
	}

	for i := 1; i < len(frames); i++ {
		score, err := FrameMAD(frames[i-1], frames[i])
		if err == nil && score > intraMAD {
			intraMAD = score
		}
	}

	midFrame := frames[len(frames)/2]
	if len(prevRef) > 0 && len(prevRef) == len(midFrame) {
		if score, err := FrameMAD(prevRef, midFrame); err == nil {
			interMAD = score
		}
	}

	maxScore = intraMAD
	if interMAD > maxScore {
		maxScore = interMAD
	}

	nextRef = make([]byte, len(midFrame))
	copy(nextRef, midFrame)
	return intraMAD, interMAD, maxScore, nextRef
}

// Analyzer maintains per-camera state (reference frame and last upload timestamp)
// to filter out stagnant clips while still catching slow cross-segment scene changes
// and honoring periodic keepalive intervals.
type Analyzer struct {
	mu           sync.Mutex
	extractor    FrameExtractor
	now          func() time.Time
	prevRef      []byte
	lastUploadAt time.Time
}

// NewAnalyzer creates a stateful per-camera motion Analyzer.
func NewAnalyzer(extractor FrameExtractor) *Analyzer {
	if extractor == nil {
		extractor = NewFFmpegFrameExtractor("ffmpeg")
	}
	return &Analyzer{
		extractor: extractor,
		now:       time.Now,
	}
}

// SetClock overrides the clock used for keepalive evaluation (primarily for tests).
func (a *Analyzer) SetClock(now func() time.Time) {
	a.mu.Lock()
	defer a.mu.Unlock()
	if now != nil {
		a.now = now
	}
}

// Reset clears the previous reference frame and keepalive timer.
func (a *Analyzer) Reset() {
	a.mu.Lock()
	defer a.mu.Unlock()
	a.prevRef = nil
	a.lastUploadAt = time.Time{}
}

// AnalyzeFile extracts grayscale frames from mp4Path and evaluates motion/keepalive rules.
func (a *Analyzer) AnalyzeFile(ctx context.Context, mp4Path string, threshold float64, keepaliveSec int) (Decision, error) {
	frames, err := a.extractor.ExtractFrames(ctx, mp4Path)
	if err != nil {
		return Decision{}, err
	}
	return a.EvaluateFrames(frames, threshold, keepaliveSec), nil
}

// EvaluateFrames evaluates pre-extracted grayscale frames against threshold and keepaliveSec.
func (a *Analyzer) EvaluateFrames(frames [][]byte, threshold float64, keepaliveSec int) Decision {
	a.mu.Lock()
	defer a.mu.Unlock()

	if threshold <= 0 {
		threshold = DefaultMotionThreshold
	}
	now := a.now().UTC()
	if a.lastUploadAt.IsZero() {
		// Anchor keepalive window at first evaluated clip so an idle camera's first static clip
		// is dropped as stagnant rather than falsely uploaded immediately.
		a.lastUploadAt = now
	}

	if len(frames) == 0 {
		return Decision{
			ShouldUpload: false,
			FrameCount:   0,
			Reason:       "no_frames",
		}
	}

	intra, inter, maxScore, nextRef := ScoreFrames(frames, a.prevRef)

	decision := Decision{
		MotionScore: maxScore,
		IntraScore:  intra,
		InterScore:  inter,
		FrameCount:  len(frames),
	}

	if maxScore >= threshold {
		decision.ShouldUpload = true
		if inter > intra {
			decision.Reason = "inter_clip_change"
		} else {
			decision.Reason = "motion_detected"
		}
		a.prevRef = nextRef
		a.lastUploadAt = now
		return decision
	}

	if keepaliveSec > 0 && now.Sub(a.lastUploadAt) >= time.Duration(keepaliveSec)*time.Second {
		decision.ShouldUpload = true
		decision.Reason = "keepalive"
		a.prevRef = nextRef
		a.lastUploadAt = now
		return decision
	}

	// Keep the baseline reference frame fixed on stagnant clips until either motion
	// or keepalive triggers, so very slow drift across multiple 5s clips accumulates
	// against the last sent scene instead of being washed out each segment.
	if a.prevRef == nil {
		a.prevRef = nextRef
	}
	decision.ShouldUpload = false
	decision.Reason = "stagnant"
	return decision
}
