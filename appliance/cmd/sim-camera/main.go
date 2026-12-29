package main

import (
	"context"
	"encoding/json"
	"flag"
	"fmt"
	"log/slog"
	"os"
	"os/exec"
	"os/signal"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
	"time"
)

type discoveryEntry struct {
	Name         string   `json:"name"`
	RTSPURL      string   `json:"rtsp_url"`
	Location     string   `json:"location,omitempty"`
	DetectorKeys []string `json:"detector_keys,omitempty"`
}

func main() {
	logger := slog.New(slog.NewTextHandler(os.Stdout, &slog.HandlerOptions{Level: slog.LevelInfo}))

	var (
		mode               = flag.String("mode", "moving", "Stream generator mode: static | moving | alternating | file")
		inputFile          = flag.String("input", "", "Input MP4 file path (required when -mode=file)")
		rtspURL            = flag.String("rtsp-url", "", "Target RTSP server publish URL (e.g. rtsp://localhost:8554/lobby)")
		outputDir          = flag.String("output-dir", "", "Local segmented output directory (watch mode without an RTSP server)")
		segmentDuration    = flag.Duration("segment-duration", 5*time.Second, "Segment length in local output-dir mode")
		duration           = flag.Duration("duration", 0, "Optional total run duration (0 = run until SIGINT/SIGTERM)")
		resolution         = flag.String("resolution", "640x360", "Synthetic video resolution WxH")
		fps                = flag.Int("fps", 10, "Synthetic frame rate")
		ffmpegPath         = flag.String("ffmpeg-path", "ffmpeg", "Path to ffmpeg binary")
		writeDiscoveryFile = flag.String("write-discovery-file", "", "Optional JSON file path to append/write this camera for manager auto-discovery")
		cameraName         = flag.String("camera-name", "Simulated Camera", "Camera name for -write-discovery-file")
		location           = flag.String("location", "Lab", "Camera location for -write-discovery-file")
		detectorsCSV       = flag.String("detectors", "firearm,fire,crowd", "Comma-separated detector keys for -write-discovery-file")
	)
	flag.Parse()

	if *rtspURL == "" && *outputDir == "" {
		*rtspURL = "rtsp://localhost:8554/sim-cam"
	}

	if *mode == "file" && strings.TrimSpace(*inputFile) == "" {
		logger.Error("-input is required when -mode=file")
		os.Exit(1)
	}

	if *outputDir != "" {
		if err := os.MkdirAll(*outputDir, 0o755); err != nil {
			logger.Error("failed to create output directory", "dir", *outputDir, "error", err)
			os.Exit(1)
		}
	}

	if *writeDiscoveryFile != "" && *rtspURL != "" {
		if err := upsertDiscoveryEntry(*writeDiscoveryFile, discoveryEntry{
			Name:         *cameraName,
			RTSPURL:      *rtspURL,
			Location:     *location,
			DetectorKeys: splitCSV(*detectorsCSV),
		}); err != nil {
			logger.Error("failed to update discovery file", "path", *writeDiscoveryFile, "error", err)
			os.Exit(1)
		}
		logger.Info("updated discovery manifest", "path", *writeDiscoveryFile, "rtsp_url", *rtspURL)
	}

	args, err := buildFFmpegArgs(*mode, *inputFile, *rtspURL, *outputDir, *resolution, *fps, *segmentDuration, *duration)
	if err != nil {
		logger.Error("invalid sim-camera arguments", "error", err)
		os.Exit(1)
	}

	ctx, stop := signal.NotifyContext(context.Background(), syscall.SIGINT, syscall.SIGTERM)
	defer stop()

	logger.Info("starting simulated camera",
		"mode", *mode,
		"rtsp_url", *rtspURL,
		"output_dir", *outputDir,
		"resolution", *resolution,
		"fps", *fps,
	)

	cmd := exec.CommandContext(ctx, *ffmpegPath, args...)
	cmd.Stdout = os.Stdout
	cmd.Stderr = os.Stderr
	cmd.WaitDelay = 3 * time.Second

	if err := cmd.Run(); err != nil {
		if ctx.Err() != nil {
			logger.Info("simulated camera stopped")
			return
		}
		logger.Error("simulated camera ffmpeg exited with error", "error", err)
		os.Exit(1)
	}
	logger.Info("simulated camera finished")
}

func buildFFmpegArgs(mode, inputFile, rtspURL, outputDir, resolution string, fps int, segmentDuration, duration time.Duration) ([]string, error) {
	if fps <= 0 {
		fps = 10
	}
	args := []string{"-hide_banner", "-loglevel", "warning"}

	switch strings.ToLower(strings.TrimSpace(mode)) {
	case "static":
		args = append(args, "-re", "-f", "lavfi", "-i", fmt.Sprintf("color=c=gray:s=%s:r=%d", resolution, fps))
	case "moving":
		args = append(args, "-re", "-f", "lavfi", "-i", fmt.Sprintf("testsrc2=s=%s:r=%d", resolution, fps))
	case "alternating":
		// Alternates 10s completely static background and 10s moving white box across the frame.
		args = append(args,
			"-re", "-f", "lavfi", "-i", fmt.Sprintf("color=c=0x404040:s=%s:r=%d", resolution, fps),
			"-vf", "drawbox=x='mod(t*120,iw-120)':y=60:w=120:h=120:color=white@1.0:t=fill:enable='gte(mod(t,20),10)'",
		)
	case "file":
		args = append(args, "-stream_loop", "-1", "-re", "-i", inputFile)
	default:
		return nil, fmt.Errorf("unsupported -mode %q (expected static, moving, alternating, or file)", mode)
	}

	if duration > 0 {
		args = append(args, "-t", strconv.FormatFloat(duration.Seconds(), 'f', 2, 64))
	}

	// Encode lightweight H.264 stream with 1s GOP so 5s segmentation cuts cleanly on keyframes.
	if mode == "file" {
		args = append(args, "-c:v", "copy", "-an")
	} else {
		args = append(args,
			"-c:v", "libx264",
			"-preset", "ultrafast",
			"-tune", "zerolatency",
			"-pix_fmt", "yuv420p",
			"-g", strconv.Itoa(fps),
			"-an",
		)
	}

	if outputDir != "" {
		segSec := int(segmentDuration.Seconds())
		if segSec <= 0 {
			segSec = 5
		}
		pattern := filepath.Join(outputDir, "seg_%05d.mp4")
		args = append(args,
			"-f", "segment",
			"-segment_time", strconv.Itoa(segSec),
			"-reset_timestamps", "1",
			"-movflags", "+faststart",
			pattern,
		)
		return args, nil
	}

	args = append(args, "-f", "rtsp", "-rtsp_transport", "tcp", rtspURL)
	return args, nil
}

func upsertDiscoveryEntry(path string, entry discoveryEntry) error {
	var entries []discoveryEntry
	if raw, err := os.ReadFile(path); err == nil && len(strings.TrimSpace(string(raw))) > 0 {
		_ = json.Unmarshal(raw, &entries)
	}
	updated := false
	for i := range entries {
		if entries[i].RTSPURL == entry.RTSPURL {
			entries[i] = entry
			updated = true
			break
		}
	}
	if !updated {
		entries = append(entries, entry)
	}
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		return err
	}
	data, err := json.MarshalIndent(entries, "", "  ")
	if err != nil {
		return err
	}
	return os.WriteFile(path, data, 0o644)
}

func splitCSV(s string) []string {
	parts := strings.Split(s, ",")
	out := make([]string, 0, len(parts))
	for _, p := range parts {
		if trimmed := strings.TrimSpace(p); trimmed != "" {
			out = append(out, trimmed)
		}
	}
	return out
}
