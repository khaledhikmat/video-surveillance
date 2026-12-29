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

// InferenceClient uploads non-stagnant 5-second MP4 clips to inference-backend.
type InferenceClient struct {
	baseURL    string
	apiKey     string
	httpClient *http.Client
	maxRetries int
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
	}
}

// UploadClip sends an MP4 clip as multipart/form-data to POST /api/v1/infer.
func (c *InferenceClient) UploadClip(
	ctx context.Context,
	tenantID, cameraID, applianceID string,
	capturedAt time.Time,
	mp4Path string,
) (*InferResponse, error) {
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

		resp, retryable, err := c.uploadOnce(ctx, tenantID, cameraID, applianceID, capturedAt, mp4Path)
		if err == nil {
			return resp, nil
		}
		lastErr = err
		if !retryable || ctx.Err() != nil {
			return nil, lastErr
		}
	}
	return nil, lastErr
}

func (c *InferenceClient) uploadOnce(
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

	if resp.StatusCode >= 500 {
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
