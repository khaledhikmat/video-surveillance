package client

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"mime/multipart"
	"net/http"
	"os"
	"path/filepath"
	"strings"
	"time"
)

// InferenceClient uploads non-stagnant 5-second MP4 clips to inference-backend,
// supporting both HTTP multipart (/api/v1/infer) and direct GCS signed URL
// (/api/v1/uploads/sign -> PUT GCS -> /api/v1/infer/uri) patterns in sync or async (202) mode.
type InferenceClient struct {
	baseURL             string
	apiKey              string
	httpClient          *http.Client
	maxRetries          int
	uploadMode          string
	inferAsync          bool
	reportUploadMetrics bool
}

// NewInferenceClient constructs an InferenceClient targeting baseURL with X-API-Key auth.
func NewInferenceClient(baseURL, apiKey string, httpClient *http.Client) *InferenceClient {
	if httpClient == nil {
		httpClient = &http.Client{Timeout: 60 * time.Second}
	}
	return &InferenceClient{
		baseURL:    strings.TrimRight(strings.TrimSpace(baseURL), "/"),
		apiKey:     apiKey,
		httpClient: httpClient,
		maxRetries: 2,
		uploadMode: "http",
		inferAsync: false,
	}
}

// SetUploadMode configures the upload pattern: "http" (default) or "gcs_signed_url".
func (c *InferenceClient) SetUploadMode(mode string) {
	m := strings.ToLower(strings.TrimSpace(mode))
	if m == "gcs_signed_url" {
		c.uploadMode = "gcs_signed_url"
	} else {
		c.uploadMode = "http"
	}
}

// SetInferAsync enables fire-and-forget 202 Accepted async inference requests.
func (c *InferenceClient) SetInferAsync(enabled bool) {
	c.inferAsync = enabled
}

// SetReportUploadMetrics toggles posting client-side upload timing telemetry to
// POST /api/v1/metrics/upload (zero GCP credentials required on the edge appliance).
func (c *InferenceClient) SetReportUploadMetrics(enabled bool) {
	c.reportUploadMetrics = enabled
}

func (c *InferenceClient) inferModeLabel() string {
	if c.inferAsync {
		return "async"
	}
	return "sync"
}

func durationMs(start time.Time) float64 {
	return float64(time.Since(start)) / float64(time.Millisecond)
}

func fileSizeBytes(path string) *int64 {
	if stat, err := os.Stat(path); err == nil {
		sz := stat.Size()
		return &sz
	}
	return nil
}

func (c *InferenceClient) reportUploadMetricsBestEffort(
	ctx context.Context,
	tenantID string,
	payload UploadMetricsPayload,
) {
	if !c.reportUploadMetrics || c.baseURL == "" {
		return
	}
	reportCtx, cancel := context.WithTimeout(ctx, 5*time.Second)
	defer cancel()

	rawReq, err := json.Marshal(UploadMetricsReportRequest{
		TenantID:             tenantID,
		UploadMetricsPayload: payload,
	})
	if err != nil {
		return
	}
	endpoint := c.baseURL + "/api/v1/metrics/upload"
	req, err := http.NewRequestWithContext(reportCtx, http.MethodPost, endpoint, bytes.NewReader(rawReq))
	if err != nil {
		return
	}
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("Accept", "application/json")
	if c.apiKey != "" {
		req.Header.Set("X-API-Key", c.apiKey)
	}
	resp, err := c.httpClient.Do(req)
	if err != nil {
		return
	}
	_, _ = io.Copy(io.Discard, io.LimitReader(resp.Body, 4096))
	_ = resp.Body.Close()
}

// UploadClip sends an MP4 clip using the configured upload pattern (http or gcs_signed_url).
func (c *InferenceClient) UploadClip(
	ctx context.Context,
	tenantID, cameraID, applianceID string,
	capturedAt time.Time,
	mp4Path string,
) (*InferResponse, error) {
	if c.uploadMode == "gcs_signed_url" {
		return c.uploadViaGCSSignedURL(ctx, tenantID, cameraID, applianceID, capturedAt, mp4Path)
	}
	return c.uploadViaHTTPMultipart(ctx, tenantID, cameraID, applianceID, capturedAt, mp4Path)
}

func (c *InferenceClient) uploadViaHTTPMultipart(
	ctx context.Context,
	tenantID, cameraID, applianceID string,
	capturedAt time.Time,
	mp4Path string,
) (*InferResponse, error) {
	clipBytes := fileSizeBytes(mp4Path)
	totalStart := time.Now()

	var lastErr error
	for attempt := 0; attempt <= c.maxRetries; attempt++ {
		if attempt > 0 {
			backoff := time.Duration(attempt) * 500 * time.Millisecond
			select {
			case <-ctx.Done():
				return nil, ctx.Err()
			case <-time.After(backoff):
			}
		}

		resp, retryable, err := c.uploadOnceMultipart(ctx, tenantID, cameraID, applianceID, capturedAt, mp4Path)
		if err == nil {
			totalMs := durationMs(totalStart)
			c.reportUploadMetricsBestEffort(ctx, tenantID, UploadMetricsPayload{
				UploadMode:         "http",
				InferMode:          c.inferModeLabel(),
				Status:             "ok",
				TransferDurationMs: &totalMs,
				TotalDurationMs:    &totalMs,
				ClipBytes:          clipBytes,
			})
			return resp, nil
		}
		lastErr = err
		if !retryable || ctx.Err() != nil {
			totalMs := durationMs(totalStart)
			c.reportUploadMetricsBestEffort(ctx, tenantID, UploadMetricsPayload{
				UploadMode:         "http",
				InferMode:          c.inferModeLabel(),
				Status:             "error",
				TransferDurationMs: &totalMs,
				TotalDurationMs:    &totalMs,
				ClipBytes:          clipBytes,
			})
			return nil, lastErr
		}
	}
	totalMs := durationMs(totalStart)
	c.reportUploadMetricsBestEffort(ctx, tenantID, UploadMetricsPayload{
		UploadMode:         "http",
		InferMode:          c.inferModeLabel(),
		Status:             "error",
		TransferDurationMs: &totalMs,
		TotalDurationMs:    &totalMs,
		ClipBytes:          clipBytes,
	})
	return nil, lastErr
}

func (c *InferenceClient) uploadOnceMultipart(
	ctx context.Context,
	tenantID, cameraID, applianceID string,
	capturedAt time.Time,
	mp4Path string,
) (*InferResponse, bool, error) {
	f, err := os.Open(mp4Path)
	if err != nil {
		return nil, false, fmt.Errorf("open clip %q: %w", mp4Path, err)
	}
	defer f.Close()

	pr, pw := io.Pipe()
	mw := multipart.NewWriter(pw)
	contentType := mw.FormDataContentType()

	// Stream the multipart payload in a goroutine to keep memory flat across concurrent uploaders.
	writeErrCh := make(chan error, 1)
	go func() {
		defer close(writeErrCh)
		fields := []struct {
			key string
			val string
		}{
			{"tenant_id", tenantID},
			{"camera_id", cameraID},
			{"appliance_id", applianceID},
			{"captured_at", capturedAt.UTC().Format(time.RFC3339)},
		}
		if c.inferAsync {
			fields = append(fields, struct{ key, val string }{"mode", "async"})
		}
		for _, field := range fields {
			if err := mw.WriteField(field.key, field.val); err != nil {
				_ = pw.CloseWithError(err)
				writeErrCh <- err
				return
			}
		}

		part, err := mw.CreateFormFile("file", filepath.Base(mp4Path))
		if err != nil {
			_ = pw.CloseWithError(err)
			writeErrCh <- err
			return
		}
		if _, err := io.Copy(part, f); err != nil {
			_ = pw.CloseWithError(err)
			writeErrCh <- err
			return
		}
		if err := mw.Close(); err != nil {
			_ = pw.CloseWithError(err)
			writeErrCh <- err
			return
		}
		_ = pw.Close()
		writeErrCh <- nil
	}()

	endpoint := c.baseURL + "/api/v1/infer"
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, endpoint, pr)
	if err != nil {
		_ = pr.Close()
		<-writeErrCh
		return nil, false, err
	}
	req.Header.Set("Content-Type", contentType)
	req.Header.Set("Accept", "application/json")
	if c.apiKey != "" {
		req.Header.Set("X-API-Key", c.apiKey)
	}

	resp, err := c.httpClient.Do(req)
	_ = pr.Close()
	writeErr := <-writeErrCh
	if err != nil {
		return nil, true, fmt.Errorf("upload clip request failed: %w", err)
	}
	defer resp.Body.Close()

	body, readErr := io.ReadAll(io.LimitReader(resp.Body, 4<<20))
	if readErr != nil {
		return nil, true, fmt.Errorf("read infer response: %w", readErr)
	}
	if writeErr != nil {
		return nil, false, fmt.Errorf("multipart write error: %w", writeErr)
	}

	if resp.StatusCode == http.StatusTooManyRequests || resp.StatusCode >= 500 {
		return nil, true, &APIError{
			StatusCode: resp.StatusCode,
			Method:     http.MethodPost,
			URL:        endpoint,
			Body:       strings.TrimSpace(string(body)),
		}
	}
	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		return nil, false, &APIError{
			StatusCode: resp.StatusCode,
			Method:     http.MethodPost,
			URL:        endpoint,
			Body:       strings.TrimSpace(string(body)),
		}
	}

	var out InferResponse
	if len(bytes.TrimSpace(body)) > 0 {
		if err := json.Unmarshal(body, &out); err != nil {
			return nil, false, fmt.Errorf("decode infer response: %w", err)
		}
	}
	return &out, false, nil
}

func (c *InferenceClient) uploadViaGCSSignedURL(
	ctx context.Context,
	tenantID, cameraID, applianceID string,
	capturedAt time.Time,
	mp4Path string,
) (*InferResponse, error) {
	mode := c.inferModeLabel()
	clipBytes := fileSizeBytes(mp4Path)
	totalStart := time.Now()

	// Step 1: Request a short-lived GCS V4 signed PUT URL
	signStart := time.Now()
	signed, err := c.requestSignedURL(ctx, SignedUploadRequest{
		TenantID:    tenantID,
		CameraID:    cameraID,
		ApplianceID: applianceID,
		Filename:    filepath.Base(mp4Path),
		ContentType: "video/mp4",
	})
	signMs := durationMs(signStart)
	if err != nil {
		totalMs := durationMs(totalStart)
		c.reportUploadMetricsBestEffort(ctx, tenantID, UploadMetricsPayload{
			UploadMode:      "gcs_signed_url",
			InferMode:       mode,
			Status:          "error",
			SignDurationMs:  &signMs,
			TotalDurationMs: &totalMs,
			ClipBytes:       clipBytes,
		})
		return nil, err
	}

	// Step 2: Stream MP4 directly to GCS via HTTP PUT (bypasses Cloud Run HTTP ingress)
	contentType := signed.ContentType
	if contentType == "" {
		contentType = "video/mp4"
	}
	transferStart := time.Now()
	if err := c.putFileToSignedURL(ctx, signed.UploadURL, contentType, mp4Path); err != nil {
		transferMs := durationMs(transferStart)
		totalMs := durationMs(totalStart)
		c.reportUploadMetricsBestEffort(ctx, tenantID, UploadMetricsPayload{
			UploadMode:         "gcs_signed_url",
			InferMode:          mode,
			Status:             "error",
			SignDurationMs:     &signMs,
			TransferDurationMs: &transferMs,
			TotalDurationMs:    &totalMs,
			ClipBytes:          clipBytes,
		})
		return nil, err
	}
	transferMs := durationMs(transferStart)

	// Step 3: Notify inference-backend with lightweight JSON pointing at gs:// URI
	// Piggyback sign + GCS transfer durations and clip size inline (zero extra round-trip).
	triggerStart := time.Now()
	resp, err := c.triggerInferByURI(ctx, InferUriRequest{
		TenantID:    tenantID,
		CameraID:    cameraID,
		ApplianceID: applianceID,
		GCSURI:      signed.GCSURI,
		CapturedAt:  capturedAt.UTC().Format(time.RFC3339),
		Mode:        mode,
		UploadMetrics: &UploadMetricsPayload{
			UploadMode:         "gcs_signed_url",
			InferMode:          mode,
			Status:             "ok",
			SignDurationMs:     &signMs,
			TransferDurationMs: &transferMs,
			ClipBytes:          clipBytes,
		},
	})
	triggerMs := durationMs(triggerStart)
	totalMs := durationMs(totalStart)
	if err != nil {
		c.reportUploadMetricsBestEffort(ctx, tenantID, UploadMetricsPayload{
			UploadMode:        "gcs_signed_url",
			InferMode:         mode,
			Status:            "error",
			TriggerDurationMs: &triggerMs,
			TotalDurationMs:   &totalMs,
		})
		return nil, err
	}
	// Report trigger + end-to-end total only (sign, transfer, bytes were already recorded inline).
	c.reportUploadMetricsBestEffort(ctx, tenantID, UploadMetricsPayload{
		UploadMode:        "gcs_signed_url",
		InferMode:         mode,
		Status:            "ok",
		TriggerDurationMs: &triggerMs,
		TotalDurationMs:   &totalMs,
	})
	return resp, nil
}

func (c *InferenceClient) requestSignedURL(
	ctx context.Context,
	payload SignedUploadRequest,
) (*SignedUploadResponse, error) {
	endpoint := c.baseURL + "/api/v1/uploads/sign"
	var out SignedUploadResponse
	if err := c.postJSONWithRetry(ctx, endpoint, payload, &out); err != nil {
		return nil, fmt.Errorf("request GCS signed URL: %w", err)
	}
	if strings.TrimSpace(out.UploadURL) == "" || strings.TrimSpace(out.GCSURI) == "" {
		return nil, fmt.Errorf("signed URL response missing upload_url or gcs_uri")
	}
	return &out, nil
}

func (c *InferenceClient) putFileToSignedURL(
	ctx context.Context,
	uploadURL, contentType, mp4Path string,
) error {
	var lastErr error
	for attempt := 0; attempt <= c.maxRetries; attempt++ {
		if attempt > 0 {
			backoff := time.Duration(attempt) * 500 * time.Millisecond
			select {
			case <-ctx.Done():
				return ctx.Err()
			case <-time.After(backoff):
			}
		}

		retryable, err := c.putFileOnce(ctx, uploadURL, contentType, mp4Path)
		if err == nil {
			return nil
		}
		lastErr = err
		if !retryable || ctx.Err() != nil {
			return lastErr
		}
	}
	return lastErr
}

func (c *InferenceClient) putFileOnce(
	ctx context.Context,
	uploadURL, contentType, mp4Path string,
) (bool, error) {
	f, err := os.Open(mp4Path)
	if err != nil {
		return false, fmt.Errorf("open clip %q: %w", mp4Path, err)
	}
	defer f.Close()

	stat, err := f.Stat()
	if err != nil {
		return false, fmt.Errorf("stat clip %q: %w", mp4Path, err)
	}

	req, err := http.NewRequestWithContext(ctx, http.MethodPut, uploadURL, f)
	if err != nil {
		return false, err
	}
	req.ContentLength = stat.Size()
	req.Header.Set("Content-Type", contentType)

	resp, err := c.httpClient.Do(req)
	if err != nil {
		return true, fmt.Errorf("GCS PUT request failed: %w", err)
	}
	defer resp.Body.Close()

	body, _ := io.ReadAll(io.LimitReader(resp.Body, 1<<20))
	if resp.StatusCode == http.StatusTooManyRequests || resp.StatusCode >= 500 {
		return true, &APIError{
			StatusCode: resp.StatusCode,
			Method:     http.MethodPut,
			URL:        uploadURL,
			Body:       strings.TrimSpace(string(body)),
		}
	}
	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		return false, &APIError{
			StatusCode: resp.StatusCode,
			Method:     http.MethodPut,
			URL:        uploadURL,
			Body:       strings.TrimSpace(string(body)),
		}
	}
	return false, nil
}

func (c *InferenceClient) triggerInferByURI(
	ctx context.Context,
	payload InferUriRequest,
) (*InferResponse, error) {
	endpoint := c.baseURL + "/api/v1/infer/uri"
	var out InferResponse
	if err := c.postJSONWithRetry(ctx, endpoint, payload, &out); err != nil {
		return nil, fmt.Errorf("trigger URI inference: %w", err)
	}
	return &out, nil
}

func (c *InferenceClient) postJSONWithRetry(
	ctx context.Context,
	endpoint string,
	payload any,
	out any,
) error {
	rawReq, err := json.Marshal(payload)
	if err != nil {
		return err
	}

	var lastErr error
	for attempt := 0; attempt <= c.maxRetries; attempt++ {
		if attempt > 0 {
			backoff := time.Duration(attempt) * 500 * time.Millisecond
			select {
			case <-ctx.Done():
				return ctx.Err()
			case <-time.After(backoff):
			}
		}

		req, err := http.NewRequestWithContext(ctx, http.MethodPost, endpoint, bytes.NewReader(rawReq))
		if err != nil {
			return err
		}
		req.Header.Set("Content-Type", "application/json")
		req.Header.Set("Accept", "application/json")
		if c.apiKey != "" {
			req.Header.Set("X-API-Key", c.apiKey)
		}

		resp, err := c.httpClient.Do(req)
		if err != nil {
			lastErr = err
			continue
		}
		body, readErr := io.ReadAll(io.LimitReader(resp.Body, 4<<20))
		resp.Body.Close()
		if readErr != nil {
			lastErr = readErr
			continue
		}

		if resp.StatusCode == http.StatusTooManyRequests || resp.StatusCode >= 500 {
			lastErr = &APIError{
				StatusCode: resp.StatusCode,
				Method:     http.MethodPost,
				URL:        endpoint,
				Body:       strings.TrimSpace(string(body)),
			}
			continue
		}
		if resp.StatusCode < 200 || resp.StatusCode >= 300 {
			return &APIError{
				StatusCode: resp.StatusCode,
				Method:     http.MethodPost,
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
	return lastErr
}
