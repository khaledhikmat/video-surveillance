package main

import (
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func TestBuildFFmpegArgsModes(t *testing.T) {
	rtspArgs, err := buildFFmpegArgs("moving", "", "rtsp://localhost:8554/lobby", "", "640x360", 10, 5*time.Second, 0)
	if err != nil {
		t.Fatalf("moving RTSP args failed: %v", err)
	}
	joined := strings.Join(rtspArgs, " ")
	if !strings.Contains(joined, "testsrc2=s=640x360:r=10") || !strings.Contains(joined, "-f rtsp -rtsp_transport tcp rtsp://localhost:8554/lobby") {
		t.Fatalf("unexpected moving RTSP args: %s", joined)
	}

	staticSegArgs, err := buildFFmpegArgs("static", "", "", "/tmp/sim-out", "320x180", 10, 5*time.Second, 15*time.Second)
	if err != nil {
		t.Fatalf("static output-dir args failed: %v", err)
	}
	joinedStatic := strings.Join(staticSegArgs, " ")
	if !strings.Contains(joinedStatic, "color=c=gray:s=320x180:r=10") || !strings.Contains(joinedStatic, "-f segment -segment_time 5") {
		t.Fatalf("unexpected static segmented args: %s", joinedStatic)
	}

	if _, err := buildFFmpegArgs("unknown", "", "rtsp://localhost:8554/x", "", "320x180", 10, 5*time.Second, 0); err == nil {
		t.Fatal("expected error for unknown mode")
	}
}

func TestUpsertDiscoveryEntry(t *testing.T) {
	path := filepath.Join(t.TempDir(), "discovered.json")
	if err := upsertDiscoveryEntry(path, discoveryEntry{
		Name:         "Lobby",
		RTSPURL:      "rtsp://localhost:8554/lobby",
		Location:     "Floor 1",
		DetectorKeys: []string{"firearm", "fire"},
	}); err != nil {
		t.Fatalf("upsertDiscoveryEntry failed: %v", err)
	}
	// Upsert same RTSP URL with updated name -> should replace in place.
	if err := upsertDiscoveryEntry(path, discoveryEntry{
		Name:         "Lobby Updated",
		RTSPURL:      "rtsp://localhost:8554/lobby",
		Location:     "Floor 1",
		DetectorKeys: []string{"firearm"},
	}); err != nil {
		t.Fatalf("second upsertDiscoveryEntry failed: %v", err)
	}

	raw, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	var entries []discoveryEntry
	if err := json.Unmarshal(raw, &entries); err != nil {
		t.Fatal(err)
	}
	if len(entries) != 1 || entries[0].Name != "Lobby Updated" {
		t.Fatalf("unexpected discovery entries: %+v", entries)
	}
}
