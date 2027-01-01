package config

import (
	"errors"
	"flag"
	"fmt"
	"os"
	"strconv"
	"strings"
	"time"
)

const (
	RoleWorker  = "worker"
	RoleManager = "manager"
	RoleHybrid  = "hybrid"

	UploadModeHTTP         = "http"
	UploadModeGCSSignedURL = "gcs_signed_url"
)

// Config holds runtime settings for the edge appliance pod.
type Config struct {
	TenantID            string
	ApplianceID         string
	ApplianceName       string
	Role                string
	MaxCameras          int
	ConfigBackendURL    string
	InferenceBackendURL string
	APIKey              string
	UploadMode          string
	InferAsync          bool
	ReportUploadMetrics bool
	PollInterval        time.Duration
	HeartbeatInterval   time.Duration
	ReconcileInterval   time.Duration
	SegmentDuration     time.Duration
	StallTimeout        time.Duration
	UploadWorkers       int
	UploadQueueSize     int
	StorageDir          string
	DiscoveryFile       string
	FFmpegPath          string
}

// IsWorker returns true if this appliance should pull RTSP camera streams.
func (c Config) IsWorker() bool {
	return c.Role == RoleWorker || c.Role == RoleHybrid
}

// IsManager returns true if this appliance should reconcile fleet health and discover cameras.
func (c Config) IsManager() bool {
	return c.Role == RoleManager || c.Role == RoleHybrid
}

// Validate checks that configuration values are within valid bounds.
func (c Config) Validate() error {
	if strings.TrimSpace(c.TenantID) == "" {
		return errors.New("TENANT_ID must not be empty")
	}
	if strings.TrimSpace(c.ApplianceID) == "" {
		return errors.New("APPLIANCE_ID must not be empty")
	}
	switch c.Role {
	case RoleWorker, RoleManager, RoleHybrid:
	default:
		return fmt.Errorf("invalid APPLIANCE_ROLE %q: must be worker, manager, or hybrid", c.Role)
	}
	if c.MaxCameras <= 0 {
		return fmt.Errorf("MAX_CAMERAS must be > 0, got %d", c.MaxCameras)
	}
	if strings.TrimSpace(c.ConfigBackendURL) == "" {
		return errors.New("CONFIG_BACKEND_URL must not be empty")
	}
	if c.IsWorker() && strings.TrimSpace(c.InferenceBackendURL) == "" {
		return errors.New("INFERENCE_BACKEND_URL must not be empty for worker/hybrid roles")
	}
	switch c.UploadMode {
	case UploadModeHTTP, UploadModeGCSSignedURL:
	default:
		return fmt.Errorf("invalid UPLOAD_MODE %q: must be http or gcs_signed_url", c.UploadMode)
	}
	if c.PollInterval <= 0 {
		return fmt.Errorf("POLL_INTERVAL must be > 0, got %s", c.PollInterval)
	}
	if c.HeartbeatInterval <= 0 {
		return fmt.Errorf("HEARTBEAT_INTERVAL must be > 0, got %s", c.HeartbeatInterval)
	}
	if c.ReconcileInterval <= 0 {
		return fmt.Errorf("RECONCILE_INTERVAL must be > 0, got %s", c.ReconcileInterval)
	}
	if c.SegmentDuration <= 0 {
		return fmt.Errorf("SEGMENT_DURATION must be > 0, got %s", c.SegmentDuration)
	}
	if c.StallTimeout <= 0 {
		return fmt.Errorf("STALL_TIMEOUT must be > 0, got %s", c.StallTimeout)
	}
	if c.UploadWorkers <= 0 {
		return fmt.Errorf("UPLOAD_WORKERS must be > 0, got %d", c.UploadWorkers)
	}
	if c.UploadQueueSize <= 0 {
		return fmt.Errorf("UPLOAD_QUEUE_SIZE must be > 0, got %d", c.UploadQueueSize)
	}
	if strings.TrimSpace(c.StorageDir) == "" {
		return errors.New("STORAGE_DIR must not be empty")
	}
	return nil
}

// Load parses configuration from environment variables with CLI flag overrides.
func Load(args []string) (Config, error) {
	return LoadWithEnv(args, os.Getenv)
}

// LoadWithEnv parses configuration using the supplied environment lookup function and CLI flags.
func LoadWithEnv(args []string, getenv func(string) string) (Config, error) {
	roleDefault := strings.ToLower(strings.TrimSpace(envString(getenv, "APPLIANCE_ROLE", RoleHybrid)))
	defaultID := defaultApplianceID(roleDefault)
	applianceIDDefault := envString(getenv, "APPLIANCE_ID", defaultID)
	applianceNameDefault := envString(getenv, "APPLIANCE_NAME", "Appliance "+applianceIDDefault)

	maxCamerasDefault, err := envInt(getenv, "MAX_CAMERAS", 40)
	if err != nil {
		return Config{}, err
	}
	pollDefault, err := envDuration(getenv, "POLL_INTERVAL", 5*time.Second)
	if err != nil {
		return Config{}, err
	}
	heartbeatDefault, err := envDuration(getenv, "HEARTBEAT_INTERVAL", 10*time.Second)
	if err != nil {
		return Config{}, err
	}
	reconcileDefault, err := envDuration(getenv, "RECONCILE_INTERVAL", 10*time.Second)
	if err != nil {
		return Config{}, err
	}
	segmentDefault, err := envDuration(getenv, "SEGMENT_DURATION", 5*time.Second)
	if err != nil {
		return Config{}, err
	}
	stallDefault, err := envDuration(getenv, "STALL_TIMEOUT", 15*time.Second)
	if err != nil {
		return Config{}, err
	}
	uploadWorkersDefault, err := envInt(getenv, "UPLOAD_WORKERS", 8)
	if err != nil {
		return Config{}, err
	}
	uploadQueueDefault, err := envInt(getenv, "UPLOAD_QUEUE_SIZE", 64)
	if err != nil {
		return Config{}, err
	}

	uploadModeDefault := strings.ToLower(strings.TrimSpace(envString(getenv, "UPLOAD_MODE", UploadModeHTTP)))
	inferAsyncDefault, err := envBool(getenv, "INFER_ASYNC", true)
	if err != nil {
		return Config{}, err
	}
	reportUploadMetricsDefault, err := envBool(getenv, "REPORT_UPLOAD_METRICS", true)
	if err != nil {
		return Config{}, err
	}

	cfg := Config{
		TenantID:            envString(getenv, "TENANT_ID", "tenant-acme"),
		ApplianceID:         applianceIDDefault,
		ApplianceName:       applianceNameDefault,
		Role:                roleDefault,
		MaxCameras:          maxCamerasDefault,
		ConfigBackendURL:    strings.TrimRight(envString(getenv, "CONFIG_BACKEND_URL", "http://localhost:8001"), "/"),
		InferenceBackendURL: strings.TrimRight(envString(getenv, "INFERENCE_BACKEND_URL", "http://localhost:8000"), "/"),
		APIKey:              envString(getenv, "API_KEY", "acme-dev-api-key"),
		UploadMode:          uploadModeDefault,
		InferAsync:          inferAsyncDefault,
		ReportUploadMetrics: reportUploadMetricsDefault,
		PollInterval:        pollDefault,
		HeartbeatInterval:   heartbeatDefault,
		ReconcileInterval:   reconcileDefault,
		SegmentDuration:     segmentDefault,
		StallTimeout:        stallDefault,
		UploadWorkers:       uploadWorkersDefault,
		UploadQueueSize:     uploadQueueDefault,
		StorageDir:          envString(getenv, "STORAGE_DIR", "/tmp/video-detectors-appliance"),
		DiscoveryFile:       envString(getenv, "DISCOVERY_FILE", ""),
		FFmpegPath:          envString(getenv, "FFMPEG_PATH", "ffmpeg"),
	}

	fs := flag.NewFlagSet("appliance", flag.ContinueOnError)
	fs.StringVar(&cfg.TenantID, "tenant-id", cfg.TenantID, "Tenant ID (env: TENANT_ID)")
	fs.StringVar(&cfg.ApplianceID, "appliance-id", cfg.ApplianceID, "Appliance ID (env: APPLIANCE_ID)")
	fs.StringVar(&cfg.ApplianceName, "appliance-name", cfg.ApplianceName, "Appliance display name (env: APPLIANCE_NAME)")
	fs.StringVar(&cfg.Role, "role", cfg.Role, "Appliance role: worker|manager|hybrid (env: APPLIANCE_ROLE)")
	fs.IntVar(&cfg.MaxCameras, "max-cameras", cfg.MaxCameras, "Maximum concurrent cameras (env: MAX_CAMERAS)")
	fs.StringVar(&cfg.ConfigBackendURL, "config-backend-url", cfg.ConfigBackendURL, "Configuration backend URL (env: CONFIG_BACKEND_URL)")
	fs.StringVar(&cfg.InferenceBackendURL, "inference-backend-url", cfg.InferenceBackendURL, "Inference backend URL (env: INFERENCE_BACKEND_URL)")
	fs.StringVar(&cfg.APIKey, "api-key", cfg.APIKey, "API key sent via X-API-Key (env: API_KEY)")
	fs.StringVar(&cfg.UploadMode, "upload-mode", cfg.UploadMode, "Clip upload mode: http | gcs_signed_url (env: UPLOAD_MODE)")
	fs.BoolVar(&cfg.InferAsync, "infer-async", cfg.InferAsync, "Use fire-and-forget 202 Accepted async inference (env: INFER_ASYNC)")
	fs.BoolVar(&cfg.ReportUploadMetrics, "report-upload-metrics", cfg.ReportUploadMetrics, "Report client-side upload latency telemetry to inference-backend (env: REPORT_UPLOAD_METRICS)")
	fs.DurationVar(&cfg.PollInterval, "poll-interval", cfg.PollInterval, "Config poll interval (env: POLL_INTERVAL)")
	fs.DurationVar(&cfg.HeartbeatInterval, "heartbeat-interval", cfg.HeartbeatInterval, "Heartbeat interval (env: HEARTBEAT_INTERVAL)")
	fs.DurationVar(&cfg.ReconcileInterval, "reconcile-interval", cfg.ReconcileInterval, "Manager reconcile interval (env: RECONCILE_INTERVAL)")
	fs.DurationVar(&cfg.SegmentDuration, "segment-duration", cfg.SegmentDuration, "MP4 clip segment duration (env: SEGMENT_DURATION)")
	fs.DurationVar(&cfg.StallTimeout, "stall-timeout", cfg.StallTimeout, "Stream stall timeout (env: STALL_TIMEOUT)")
	fs.IntVar(&cfg.UploadWorkers, "upload-workers", cfg.UploadWorkers, "Concurrent upload worker count (env: UPLOAD_WORKERS)")
	fs.IntVar(&cfg.UploadQueueSize, "upload-queue-size", cfg.UploadQueueSize, "Bounded upload queue capacity (env: UPLOAD_QUEUE_SIZE)")
	fs.StringVar(&cfg.StorageDir, "storage-dir", cfg.StorageDir, "Local temp clip storage directory (env: STORAGE_DIR)")
	fs.StringVar(&cfg.DiscoveryFile, "discovery-file", cfg.DiscoveryFile, "Optional JSON file listing discovered RTSP cameras (env: DISCOVERY_FILE)")
	fs.StringVar(&cfg.FFmpegPath, "ffmpeg-path", cfg.FFmpegPath, "Path to ffmpeg binary (env: FFMPEG_PATH)")

	if err := fs.Parse(args); err != nil {
		return Config{}, err
	}

	cfg.Role = strings.ToLower(strings.TrimSpace(cfg.Role))
	cfg.UploadMode = strings.ToLower(strings.TrimSpace(cfg.UploadMode))
	cfg.ConfigBackendURL = strings.TrimRight(strings.TrimSpace(cfg.ConfigBackendURL), "/")
	cfg.InferenceBackendURL = strings.TrimRight(strings.TrimSpace(cfg.InferenceBackendURL), "/")
	if strings.TrimSpace(cfg.ApplianceName) == "" {
		cfg.ApplianceName = "Appliance " + cfg.ApplianceID
	}

	if err := cfg.Validate(); err != nil {
		return Config{}, err
	}
	return cfg, nil
}

func defaultApplianceID(role string) string {
	host, err := os.Hostname()
	if err != nil || strings.TrimSpace(host) == "" {
		host = "local"
	}
	host = sanitizeID(host)
	if role == "" {
		role = RoleHybrid
	}
	return fmt.Sprintf("app-%s-%s", role, host)
}

func sanitizeID(s string) string {
	var b strings.Builder
	for _, r := range strings.ToLower(s) {
		if (r >= 'a' && r <= 'z') || (r >= '0' && r <= '9') || r == '-' || r == '_' {
			b.WriteRune(r)
		} else if r == '.' || r == ' ' {
			b.WriteByte('-')
		}
	}
	res := strings.Trim(b.String(), "-")
	if res == "" {
		return "local"
	}
	return res
}

func envString(getenv func(string) string, key, fallback string) string {
	if v := strings.TrimSpace(getenv(key)); v != "" {
		return v
	}
	return fallback
}

func envInt(getenv func(string) string, key string, fallback int) (int, error) {
	raw := strings.TrimSpace(getenv(key))
	if raw == "" {
		return fallback, nil
	}
	v, err := strconv.Atoi(raw)
	if err != nil {
		return 0, fmt.Errorf("invalid %s=%q: %w", key, raw, err)
	}
	return v, nil
}

func envBool(getenv func(string) string, key string, fallback bool) (bool, error) {
	raw := strings.TrimSpace(strings.ToLower(getenv(key)))
	if raw == "" {
		return fallback, nil
	}
	switch raw {
	case "1", "true", "yes", "on":
		return true, nil
	case "0", "false", "no", "off":
		return false, nil
	default:
		return false, fmt.Errorf("invalid %s=%q: expected boolean", key, raw)
	}
}

func envDuration(getenv func(string) string, key string, fallback time.Duration) (time.Duration, error) {
	raw := strings.TrimSpace(getenv(key))
	if raw == "" {
		return fallback, nil
	}
	d, err := time.ParseDuration(raw)
	if err != nil {
		return 0, fmt.Errorf("invalid %s=%q: %w", key, raw, err)
	}
	return d, nil
}
