package openbao

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"os"
	"strings"
	"sync"
	"time"

	"github.com/jseba/homelab/services/woodpecker-openbao-bridge/internal/policy"
)

// Config configures the OpenBao KV v2 Kubernetes-auth client.
type Config struct {
	Addr             string
	Mount            string
	KubernetesMount  string
	Role             string
	JWTPath          string
	HTTPClient       *http.Client
	TokenRefreshSkew time.Duration
	Now              func() time.Time
}

// Client authenticates to OpenBao via Kubernetes ServiceAccount JWT and reads
// KV v2 secret bundles and custom_metadata from a single mount (e.g. `ci`).
type Client struct {
	addr       string
	mount      string
	k8sMount   string
	role       string
	jwtPath    string
	httpClient *http.Client
	skew       time.Duration
	now        func() time.Time

	mu      sync.Mutex
	token   string
	expires time.Time
}

// NewClient constructs a validated OpenBao KV v2 client.
func NewClient(cfg Config) (*Client, error) {
	addr := strings.TrimRight(strings.TrimSpace(cfg.Addr), "/")
	if addr == "" {
		return nil, errors.New("openbao addr is required")
	}
	if _, err := url.ParseRequestURI(addr); err != nil {
		return nil, fmt.Errorf("invalid openbao addr: %w", err)
	}
	mount := strings.Trim(strings.TrimSpace(cfg.Mount), "/")
	if mount == "" {
		mount = "ci"
	}
	k8sMount := strings.Trim(strings.TrimSpace(cfg.KubernetesMount), "/")
	if k8sMount == "" {
		k8sMount = "kubernetes"
	}
	role := strings.TrimSpace(cfg.Role)
	if role == "" {
		return nil, errors.New("openbao kubernetes auth role is required")
	}
	jwtPath := strings.TrimSpace(cfg.JWTPath)
	if jwtPath == "" {
		return nil, errors.New("openbao jwt path is required")
	}

	httpClient := cfg.HTTPClient
	if httpClient == nil {
		httpClient = &http.Client{Timeout: 10 * time.Second}
	}
	skew := cfg.TokenRefreshSkew
	if skew <= 0 {
		skew = 60 * time.Second
	}
	nowFn := cfg.Now
	if nowFn == nil {
		nowFn = time.Now
	}

	return &Client{
		addr:       addr,
		mount:      mount,
		k8sMount:   k8sMount,
		role:       role,
		jwtPath:    jwtPath,
		httpClient: httpClient,
		skew:       skew,
		now:        nowFn,
	}, nil
}

// ReadLayer lists all non-placeholder KV v2 secret bundles directly under prefix
// and fetches their data and custom_metadata (`images`, `events`).
// If the prefix does not exist yet (HTTP 404), ReadLayer returns an empty slice and nil error.
func (c *Client) ReadLayer(ctx context.Context, prefix string) ([]policy.Bundle, error) {
	cleanPrefix := strings.Trim(prefix, "/")
	keys, err := c.listKeys(ctx, cleanPrefix)
	if err != nil {
		return nil, err
	}
	if len(keys) == 0 {
		return nil, nil
	}

	bundles := make([]policy.Bundle, 0, len(keys))
	for _, key := range keys {
		// Skip subdirectories (trailing '/') and sentinel entries like `_placeholder`.
		if key == "" || strings.HasSuffix(key, "/") || strings.HasPrefix(key, "_") {
			continue
		}
		bundle, found, err := c.readBundle(ctx, cleanPrefix+"/"+key, key)
		if err != nil {
			return nil, err
		}
		if !found {
			continue
		}
		bundles = append(bundles, bundle)
	}
	return bundles, nil
}

func (c *Client) getToken(ctx context.Context, forceRefresh bool) (string, error) {
	c.mu.Lock()
	defer c.mu.Unlock()

	if !forceRefresh && c.token != "" && c.now().Add(c.skew).Before(c.expires) {
		return c.token, nil
	}

	jwtBytes, err := os.ReadFile(c.jwtPath)
	if err != nil {
		return "", fmt.Errorf("read projected openbao jwt: %w", err)
	}
	jwt := strings.TrimSpace(string(jwtBytes))
	if jwt == "" {
		return "", errors.New("projected openbao jwt is empty")
	}

	loginPayload, err := json.Marshal(struct { //nolint:gosec // Intentional K8s JWT login payload for OpenBao auth/kubernetes/login.
		Role string `json:"role"`
		JWT  string `json:"jwt"`
	}{
		Role: c.role,
		JWT:  jwt,
	})
	if err != nil {
		return "", err
	}

	loginURL := fmt.Sprintf("%s/v1/auth/%s/login", c.addr, c.k8sMount)
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, loginURL, bytes.NewReader(loginPayload))
	if err != nil {
		return "", err
	}
	req.Header.Set("Content-Type", "application/json")

	resp, err := c.httpClient.Do(req)
	if err != nil {
		return "", fmt.Errorf("openbao kubernetes login request failed: %w", err)
	}
	defer func() { _ = resp.Body.Close() }()

	body, err := io.ReadAll(io.LimitReader(resp.Body, 1<<20))
	if err != nil {
		return "", fmt.Errorf("read openbao login response: %w", err)
	}
	if resp.StatusCode != http.StatusOK {
		return "", fmt.Errorf("openbao kubernetes login failed with status %d", resp.StatusCode)
	}

	var parsed struct {
		Auth struct {
			ClientToken   string `json:"client_token"`
			LeaseDuration int    `json:"lease_duration"`
		} `json:"auth"`
	}
	if err := json.Unmarshal(body, &parsed); err != nil {
		return "", fmt.Errorf("decode openbao login response: %w", err)
	}
	if parsed.Auth.ClientToken == "" {
		return "", errors.New("openbao login response missing client_token")
	}

	ttl := time.Duration(parsed.Auth.LeaseDuration) * time.Second
	if ttl <= 0 {
		ttl = 5 * time.Minute
	}
	c.token = parsed.Auth.ClientToken
	c.expires = c.now().Add(ttl)
	return c.token, nil
}

func (c *Client) doAuthedGET(ctx context.Context, rawURL string) (int, []byte, error) {
	for attempt := 0; attempt < 2; attempt++ {
		tok, err := c.getToken(ctx, attempt == 1)
		if err != nil {
			return 0, nil, err
		}

		req, err := http.NewRequestWithContext(ctx, http.MethodGet, rawURL, nil)
		if err != nil {
			return 0, nil, err
		}
		req.Header.Set("X-Vault-Token", tok)

		resp, err := c.httpClient.Do(req)
		if err != nil {
			return 0, nil, fmt.Errorf("openbao request failed: %w", err)
		}
		body, readErr := io.ReadAll(io.LimitReader(resp.Body, 4<<20))
		_ = resp.Body.Close()
		if readErr != nil {
			return resp.StatusCode, nil, fmt.Errorf("read openbao response: %w", readErr)
		}

		// Retry once on 403 in case the cached token was revoked or expired early.
		if resp.StatusCode == http.StatusForbidden && attempt == 0 {
			continue
		}
		return resp.StatusCode, body, nil
	}
	return http.StatusForbidden, nil, errors.New("openbao authentication failed after token refresh")
}

func (c *Client) listKeys(ctx context.Context, prefix string) ([]string, error) {
	listURL := fmt.Sprintf("%s/v1/%s/metadata/%s?list=true", c.addr, c.mount, prefix)
	status, body, err := c.doAuthedGET(ctx, listURL)
	if err != nil {
		return nil, err
	}
	if status == http.StatusNotFound {
		return nil, nil
	}
	if status != http.StatusOK {
		return nil, fmt.Errorf("openbao list %s failed with status %d", prefix, status)
	}

	var parsed struct {
		Data struct {
			Keys []string `json:"keys"`
		} `json:"data"`
	}
	if err := json.Unmarshal(body, &parsed); err != nil {
		return nil, fmt.Errorf("decode openbao list %s: %w", prefix, err)
	}
	return parsed.Data.Keys, nil
}

func (c *Client) readBundle(ctx context.Context, path, bundleName string) (policy.Bundle, bool, error) {
	dataURL := fmt.Sprintf("%s/v1/%s/data/%s", c.addr, c.mount, path)
	status, body, err := c.doAuthedGET(ctx, dataURL)
	if err != nil {
		return policy.Bundle{}, false, err
	}
	if status == http.StatusNotFound {
		return policy.Bundle{}, false, nil
	}
	if status != http.StatusOK {
		return policy.Bundle{}, false, fmt.Errorf("openbao read %s failed with status %d", path, status)
	}

	var parsed struct {
		Data struct {
			Data     map[string]any `json:"data"`
			Metadata struct {
				Destroyed      bool              `json:"destroyed"`
				DeletionTime   string            `json:"deletion_time"`
				CustomMetadata map[string]string `json:"custom_metadata"`
			} `json:"metadata"`
		} `json:"data"`
	}
	if err := json.Unmarshal(body, &parsed); err != nil {
		return policy.Bundle{}, false, fmt.Errorf("decode openbao secret %s: %w", path, err)
	}
	if parsed.Data.Metadata.Destroyed || parsed.Data.Metadata.DeletionTime != "" || len(parsed.Data.Data) == 0 {
		return policy.Bundle{}, false, nil
	}

	kv := make(map[string]string, len(parsed.Data.Data))
	for k, v := range parsed.Data.Data {
		if v == nil {
			continue
		}
		switch val := v.(type) {
		case string:
			kv[k] = val
		default:
			// Coerce scalar JSON numbers/booleans cleanly while avoiding raw object dumps.
			b, err := json.Marshal(val)
			if err != nil {
				return policy.Bundle{}, false, fmt.Errorf("marshal non-string secret value at %s.%s: %w", path, k, err)
			}
			kv[k] = string(b)
		}
	}

	return policy.Bundle{
		Name:   bundleName,
		Data:   kv,
		Images: parseCSV(parsed.Data.Metadata.CustomMetadata["images"]),
		Events: parseCSV(parsed.Data.Metadata.CustomMetadata["events"]),
	}, true, nil
}

func parseCSV(raw string) []string {
	if strings.TrimSpace(raw) == "" {
		return nil
	}
	parts := strings.Split(raw, ",")
	out := make([]string, 0, len(parts))
	for _, p := range parts {
		if s := strings.TrimSpace(p); s != "" {
			out = append(out, s)
		}
	}
	return out
}
