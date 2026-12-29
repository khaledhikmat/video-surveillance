package motion

import (
	"context"
	"os/exec"
	"path/filepath"
	"testing"
	"time"
)

func solidFrame(val byte) []byte {
	buf := make([]byte, DefaultFrameSize)
	for i := range buf {
		buf[i] = val
	}
	return buf
}

func boxFrame(bg, fg byte, x0, y0, x1, y1 int) []byte {
	buf := solidFrame(bg)
	for y := y0; y < y1 && y < DefaultFrameHeight; y++ {
		for x := x0; x < x1 && x < DefaultFrameWidth; x++ {
			buf[y*DefaultFrameWidth+x] = fg
		}
	}
	return buf
}

func TestFrameMADAndChangedPixelRatio(t *testing.T) {
	a := solidFrame(100)
	b := solidFrame(100)
	mad, err := FrameMAD(a, b)
	if err != nil {
		t.Fatalf("FrameMAD failed: %v", err)
	}
	if mad != 0 {
		t.Fatalf("expected 0 MAD for identical frames, got %f", mad)
	}

	c := solidFrame(255)
	d := solidFrame(0)
	mad, err = FrameMAD(c, d)
	if err != nil {
		t.Fatalf("FrameMAD failed: %v", err)
	}
	if mad < 0.9999 {
		t.Fatalf("expected ~1.0 MAD for black vs white, got %f", mad)
	}

	ratio, err := ChangedPixelRatio(a, boxFrame(100, 220, 0, 0, 80, 45), 20)
	if err != nil {
		t.Fatalf("ChangedPixelRatio failed: %v", err)
	}
	// 80*45 / (160*90) = 0.25
	if ratio < 0.249 || ratio > 0.251 {
		t.Fatalf("expected 0.25 changed pixel ratio, got %f", ratio)
	}
}

func TestAnalyzerStaticMovingInterClipAndKeepalive(t *testing.T) {
	now := time.Date(2026, 12, 28, 10, 0, 0, 0, time.UTC)
	analyzer := NewAnalyzer(nil)
	analyzer.SetClock(func() time.Time { return now })

	// 1. Static clip should be rejected as stagnant.
	staticFrames := [][]byte{
		solidFrame(80),
		solidFrame(80),
		solidFrame(80),
		solidFrame(80),
		solidFrame(80),
	}
	d1 := analyzer.EvaluateFrames(staticFrames, 0.02, 60)
	if d1.ShouldUpload || d1.Reason != "stagnant" {
		t.Fatalf("expected static clip to be stagnant, got %+v", d1)
	}

	// 2. Slow cross-segment drift (each clip internally static, but scene grew brighter by +20 gray levels).
	now = now.Add(5 * time.Second)
	slowDriftFrames := [][]byte{
		solidFrame(100),
		solidFrame(100),
		solidFrame(100),
		solidFrame(100),
		solidFrame(100),
	}
	d2 := analyzer.EvaluateFrames(slowDriftFrames, 0.02, 60)
	if !d2.ShouldUpload || d2.Reason != "inter_clip_change" {
		t.Fatalf("expected inter-clip change detection, got %+v", d2)
	}

	// 3. Static clip at new brightness after 10s -> stagnant again.
	now = now.Add(10 * time.Second)
	d3 := analyzer.EvaluateFrames(slowDriftFrames, 0.02, 60)
	if d3.ShouldUpload || d3.Reason != "stagnant" {
		t.Fatalf("expected stagnant after baseline updated, got %+v", d3)
	}

	// 4. Intra-clip moving box -> detected as motion_detected.
	now = now.Add(5 * time.Second)
	movingFrames := [][]byte{
		boxFrame(100, 240, 10, 10, 50, 50),
		boxFrame(100, 240, 40, 10, 80, 50),
		boxFrame(100, 240, 70, 20, 110, 60),
		boxFrame(100, 240, 100, 30, 140, 70),
	}
	d4 := analyzer.EvaluateFrames(movingFrames, 0.02, 60)
	if !d4.ShouldUpload || d4.Reason != "motion_detected" {
		t.Fatalf("expected motion_detected, got %+v", d4)
	}

	// 5. After 65s of stillness (> keepalive 60s), static clip should upload via keepalive.
	now = now.Add(65 * time.Second)
	stillFrames := [][]byte{
		boxFrame(100, 240, 70, 20, 110, 60),
		boxFrame(100, 240, 70, 20, 110, 60),
		boxFrame(100, 240, 70, 20, 110, 60),
	}
	d5 := analyzer.EvaluateFrames(stillFrames, 0.02, 60)
	if !d5.ShouldUpload || d5.Reason != "keepalive" {
		t.Fatalf("expected keepalive trigger after 65s, got %+v", d5)
	}
}

func TestAnalyzerFFmpegIntegrationStaticVsMovingMP4(t *testing.T) {
	if _, err := exec.LookPath("ffmpeg"); err != nil {
		t.Skip("ffmpeg not available in PATH")
	}

	tmpDir := t.TempDir()
	staticMP4 := filepath.Join(tmpDir, "static.mp4")
	movingMP4 := filepath.Join(tmpDir, "moving.mp4")

	ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
	defer cancel()

	// Generate a 5-second completely static synthetic MP4.
	cmdStatic := exec.CommandContext(
		ctx,
		"ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
		"-f", "lavfi", "-i", "color=c=gray:s=320x180:r=10:d=5",
		"-c:v", "libx264", "-pix_fmt", "yuv420p", "-movflags", "+faststart",
		staticMP4,
	)
	if out, err := cmdStatic.CombinedOutput(); err != nil {
		t.Fatalf("failed to generate static MP4: %v: %s", err, string(out))
	}

	// Generate a 5-second moving synthetic MP4 (testsrc2 has rapidly moving patterns & clock).
	cmdMoving := exec.CommandContext(
		ctx,
		"ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
		"-f", "lavfi", "-i", "testsrc2=s=320x180:r=10:d=5",
		"-c:v", "libx264", "-pix_fmt", "yuv420p", "-movflags", "+faststart",
		movingMP4,
	)
	if out, err := cmdMoving.CombinedOutput(); err != nil {
		t.Fatalf("failed to generate moving MP4: %v: %s", err, string(out))
	}

	staticAnalyzer := NewAnalyzer(NewFFmpegFrameExtractor("ffmpeg"))
	staticDecision, err := staticAnalyzer.AnalyzeFile(ctx, staticMP4, 0.02, 60)
	if err != nil {
		t.Fatalf("AnalyzeFile(static) failed: %v", err)
	}
	if staticDecision.ShouldUpload || staticDecision.Reason != "stagnant" {
		t.Fatalf("expected static MP4 to be rejected as stagnant, got %+v", staticDecision)
	}
	if staticDecision.FrameCount < 3 {
		t.Fatalf("expected >=3 extracted frames from 5s MP4, got %d", staticDecision.FrameCount)
	}

	movingAnalyzer := NewAnalyzer(NewFFmpegFrameExtractor("ffmpeg"))
	movingDecision, err := movingAnalyzer.AnalyzeFile(ctx, movingMP4, 0.02, 60)
	if err != nil {
		t.Fatalf("AnalyzeFile(moving) failed: %v", err)
	}
	if !movingDecision.ShouldUpload || movingDecision.Reason != "motion_detected" {
		t.Fatalf("expected moving MP4 to pass motion detection, got %+v", movingDecision)
	}
	if movingDecision.MotionScore < 0.02 {
		t.Fatalf("expected moving MP4 motion score >= 0.02, got %f", movingDecision.MotionScore)
	}
}
