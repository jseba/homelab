package openbao

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"reflect"
	"sync/atomic"
	"testing"
	"time"

	"github.com/jseba/homelab/services/woodpecker-openbao-bridge/internal/policy"
)

func TestClientReadLayerAuthCacheAndRefresh(t *testing.T) {
	tmp := t.TempDir()
	jwtPath := filepath.Join(tmp, "token")
	if err := os.WriteFile(jwtPath, []byte("fake-k8s-jwt\n"), 0o600); err != nil {
		t.Fatalf("write jwt: %v", err)
	}

	var loginCalls atomic.Int32
	var forceExpired atomic.Bool

	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch {
		case r.Method == http.MethodPost && r.URL.Path == "/v1/auth/kubernetes/login":
			n := loginCalls.Add(1)
			var req struct {
				Role string `json:"role"`
				JWT  string `json:"jwt"`
			}
			if err := json.NewDecoder(r.Body).Decode(&req); err != nil {
				http.Error(w, err.Error(), http.StatusBadRequest)
				return
			}
			if req.Role != "woodpecker-openbao-bridge" || req.JWT != "fake-k8s-jwt" {
				http.Error(w, "bad login", http.StatusForbidden)
				return
			}
			tok := "tok-1"
			if n > 1 {
				tok = "tok-2"
			}
			_ = json.NewEncoder(w).Encode(map[string]any{
				"auth": map[string]any{
					"client_token":   tok,
					"lease_duration": 900,
				},
			})

		case r.Method == http.MethodGet && r.URL.Path == "/v1/ci/metadata/orgs/sebalabs/branches" && r.URL.Query().Get("list") == "true":
			if forceExpired.Load() && r.Header.Get("X-Vault-Token") == "tok-1" {
				http.Error(w, "token revoked", http.StatusForbidden)
				return
			}
			_ = json.NewEncoder(w).Encode(map[string]any{
				"data": map[string]any{
					"keys": []string{"_placeholder", "nested/", "woodpecker-cache"},
				},
			})

		case r.Method == http.MethodGet && r.URL.Path == "/v1/ci/data/orgs/sebalabs/branches/woodpecker-cache":
			_ = json.NewEncoder(w).Encode(map[string]any{
				"data": map[string]any{
					"data": map[string]any{
						"woodpecker_cache_access_key": "ak-123",
						"woodpecker_cache_secret_key": "sk-456",
					},
					"metadata": map[string]any{
						"destroyed":     false,
						"deletion_time": "",
						"custom_metadata": map[string]string{
							"images": "git.apps.jseba.dev/sebalabs/homelab-ci:*, ghcr.io/ko-build/ko:*",
							"events": "push, pull_request",
						},
					},
				},
			})

		case r.Method == http.MethodGet && r.URL.Path == "/v1/ci/metadata/shared/branches":
			http.NotFound(w, r)

		default:
			http.Error(w, "unexpected path: "+r.URL.String(), http.StatusBadRequest)
		}
	}))
	defer srv.Close()

	now := time.Date(2026, 12, 29, 12, 0, 0, 0, time.UTC)
	client, err := NewClient(Config{
		Addr:       srv.URL,
		Mount:      "ci",
		Role:       "woodpecker-openbao-bridge",
		JWTPath:    jwtPath,
		HTTPClient: srv.Client(),
		Now:        func() time.Time { return now },
	})
	if err != nil {
		t.Fatalf("NewClient: %v", err)
	}

	// 1. Missing tier returns nil without error.
	empty, err := client.ReadLayer(context.Background(), "shared/branches")
	if err != nil {
		t.Fatalf("ReadLayer 404: %v", err)
	}
	if len(empty) != 0 {
		t.Fatalf("expected empty slice, got %+v", empty)
	}

	// 2. Populated tier skips _placeholder and nested/ dir, parses custom_metadata.
	bundles, err := client.ReadLayer(context.Background(), "orgs/sebalabs/branches")
	if err != nil {
		t.Fatalf("ReadLayer: %v", err)
	}
	want := []policy.Bundle{
		{
			Name: "woodpecker-cache",
			Data: map[string]string{
				"woodpecker_cache_access_key": "ak-123",
				"woodpecker_cache_secret_key": "sk-456",
			},
			Images: []string{"git.apps.jseba.dev/sebalabs/homelab-ci:*", "ghcr.io/ko-build/ko:*"},
			Events: []string{"push", "pull_request"},
		},
	}
	if !reflect.DeepEqual(bundles, want) {
		t.Fatalf("bundles mismatch:\ngot:  %+v\nwant: %+v", bundles, want)
	}
	if got := loginCalls.Load(); got != 1 {
		t.Fatalf("expected 1 login call with cached token, got %d", got)
	}

	// 3. Simulated early revocation (403) triggers transparent re-login.
	forceExpired.Store(true)
	bundles, err = client.ReadLayer(context.Background(), "orgs/sebalabs/branches")
	if err != nil {
		t.Fatalf("ReadLayer after 403 refresh: %v", err)
	}
	if len(bundles) != 1 || loginCalls.Load() != 2 {
		t.Fatalf("expected re-login (calls=%d, bundles=%d)", loginCalls.Load(), len(bundles))
	}
}
