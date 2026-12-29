package client

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"strings"
	"time"
)

// APIError represents a non-2xx HTTP response from an upstream service.
type APIError struct {
	StatusCode int
	Method     string
	URL        string
	Body       string
}

func (e *APIError) Error() string {
	return fmt.Sprintf("%s %s returned HTTP %d: %s", e.Method, e.URL, e.StatusCode, e.Body)
}

// ConfigClient communicates with configuration-backend over HTTP.
type ConfigClient struct {
	baseURL    string
	apiKey     string
	httpClient *http.Client
}

// NewConfigClient constructs a ConfigClient targeting baseURL with X-API-Key auth.
func NewConfigClient(baseURL, apiKey string, httpClient *http.Client) *ConfigClient {
	if httpClient == nil {
		httpClient = &http.Client{Timeout: 15 * time.Second}
	}
	return &ConfigClient{
		baseURL:    strings.TrimRight(strings.TrimSpace(baseURL), "/"),
		apiKey:     apiKey,
		httpClient: httpClient,
	}
}

// Register performs an idempotent upsert of the appliance on startup.
func (c *ConfigClient) Register(ctx context.Context, req RegisterRequest) (*ApplianceResponse, error) {
	endpoint := c.baseURL + "/api/v1/appliances/register"
	var resp ApplianceResponse
	if err := c.doJSON(ctx, http.MethodPost, endpoint, req, &resp); err != nil {
		return nil, err
	}
	return &resp, nil
}

// SendHeartbeat reports appliance liveness and all local camera health statuses.
func (c *ConfigClient) SendHeartbeat(ctx context.Context, applianceID string, payload HeartbeatPayload) error {
	endpoint := fmt.Sprintf("%s/api/v1/appliances/%s/heartbeat", c.baseURL, url.PathEscape(applianceID))
	if payload.CameraStatuses == nil {
		payload.CameraStatuses = []CameraStatusReport{}
	}
	return c.doJSON(ctx, http.MethodPost, endpoint, payload, nil)
}

// FetchConfig retrieves the desired camera assignments and detector configuration.
// If etag matches the server's revision and the server returns 304 Not Modified,
// FetchConfig returns (nil, etag, false, nil).
func (c *ConfigClient) FetchConfig(ctx context.Context, applianceID, etag string) (*ApplianceConfigResponse, string, bool, error) {
	endpoint := fmt.Sprintf("%s/api/v1/appliances/%s/config", c.baseURL, url.PathEscape(applianceID))
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, endpoint, nil)
	if err != nil {
		return nil, etag, false, err
	}
	c.setAuthHeaders(req)
	req.Header.Set("Accept", "application/json")
	if etag != "" {
		req.Header.Set("If-None-Match", etag)
	}

	resp, err := c.httpClient.Do(req)
	if err != nil {
		return nil, etag, false, err
	}
	defer resp.Body.Close()

	if resp.StatusCode == http.StatusNotModified {
		_, _ = io.Copy(io.Discard, resp.Body)
		return nil, etag, false, nil
	}

	body, err := io.ReadAll(io.LimitReader(resp.Body, 4<<20))
	if err != nil {
		return nil, etag, false, fmt.Errorf("read config response: %w", err)
	}
	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		return nil, etag, false, &APIError{
			StatusCode: resp.StatusCode,
			Method:     http.MethodGet,
			URL:        endpoint,
			Body:       strings.TrimSpace(string(body)),
		}
	}

	var cfg ApplianceConfigResponse
	if err := json.Unmarshal(body, &cfg); err != nil {
		return nil, etag, false, fmt.Errorf("decode config response: %w", err)
	}

	newETag := strings.TrimSpace(resp.Header.Get("ETag"))
	if newETag == "" {
		newETag = cfg.Revision
	}
	return &cfg, newETag, true, nil
}

// Reconcile asks configuration-backend to detect offline appliances and rebalance orphaned/unassigned cameras.
func (c *ConfigClient) Reconcile(ctx context.Context, applianceID string) (*ReconcileResponse, error) {
	endpoint := fmt.Sprintf("%s/api/v1/appliances/%s/reconcile", c.baseURL, url.PathEscape(applianceID))
	var resp ReconcileResponse
	if err := c.doJSON(ctx, http.MethodPost, endpoint, map[string]any{}, &resp); err != nil {
		return nil, err
	}
	return &resp, nil
}

// DiscoverCamera reports a newly discovered local RTSP camera for auto-pairing.
func (c *ConfigClient) DiscoverCamera(ctx context.Context, applianceID string, req DiscoverCameraRequest) (*DiscoverCameraResponse, error) {
	endpoint := fmt.Sprintf("%s/api/v1/appliances/%s/discover-camera", c.baseURL, url.PathEscape(applianceID))
	var resp DiscoverCameraResponse
	if err := c.doJSON(ctx, http.MethodPost, endpoint, req, &resp); err != nil {
		return nil, err
	}
	return &resp, nil
}

func (c *ConfigClient) setAuthHeaders(req *http.Request) {
	if c.apiKey != "" {
		req.Header.Set("X-API-Key", c.apiKey)
	}
}

func (c *ConfigClient) doJSON(ctx context.Context, method, endpoint string, payload any, out any) error {
	var bodyReader io.Reader
	if payload != nil {
		raw, err := json.Marshal(payload)
		if err != nil {
			return fmt.Errorf("marshal request: %w", err)
		}
		bodyReader = bytes.NewReader(raw)
	}

	req, err := http.NewRequestWithContext(ctx, method, endpoint, bodyReader)
	if err != nil {
		return err
	}
	c.setAuthHeaders(req)
	req.Header.Set("Accept", "application/json")
	if payload != nil {
		req.Header.Set("Content-Type", "application/json")
	}

	resp, err := c.httpClient.Do(req)
	if err != nil {
		return err
	}
	defer resp.Body.Close()

	body, err := io.ReadAll(io.LimitReader(resp.Body, 4<<20))
	if err != nil {
		return fmt.Errorf("read response: %w", err)
	}
	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		return &APIError{
			StatusCode: resp.StatusCode,
			Method:     method,
			URL:        endpoint,
			Body:       strings.TrimSpace(string(body)),
		}
	}

	if out != nil && len(bytes.TrimSpace(body)) > 0 {
		if err := json.Unmarshal(body, out); err != nil {
			return fmt.Errorf("decode response from %s: %w", endpoint, err)
		}
	}
	return nil
}
