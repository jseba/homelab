package server

import (
	"bytes"
	"context"
	"crypto/ed25519"
	"crypto/rand"
	"crypto/x509"
	"encoding/json"
	"encoding/pem"
	"io"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"sync/atomic"
	"testing"
	"time"

	"github.com/yaronf/httpsign"

	"github.com/jseba/homelab/services/woodpecker-openbao-bridge/internal/policy"
)

type fakeLayerReader struct {
	layers map[string][]policy.Bundle
}

func (f fakeLayerReader) ReadLayer(_ context.Context, prefix string) ([]policy.Bundle, error) {
	return f.layers[prefix], nil
}

func newSignedClient(t *testing.T, priv ed25519.PrivateKey, base *http.Client) *httpsign.Client {
	t.Helper()
	signer, err := httpsign.NewEd25519Signer(
		priv,
		httpsign.NewSignConfig(),
		httpsign.Headers("@request-target", "content-digest"),
	)
	if err != nil {
		t.Fatalf("NewEd25519Signer: %v", err)
	}
	cfg := httpsign.NewClientConfig().SetSignatureName(woodpeckerPubKeyID).SetSigner(signer)
	return httpsign.NewClient(*base, cfg)
}

func mustEncodePubKeyPEM(t *testing.T, pub ed25519.PublicKey) []byte {
	t.Helper()
	der, err := x509.MarshalPKIXPublicKey(pub)
	if err != nil {
		t.Fatalf("MarshalPKIXPublicKey: %v", err)
	}
	return pem.EncodeToMemory(&pem.Block{Type: "PUBLIC KEY", Bytes: der})
}

func TestHandlerEd25519AuthAndTierResolution(t *testing.T) {
	pub, priv, err := ed25519.GenerateKey(rand.Reader)
	if err != nil {
		t.Fatalf("GenerateKey: %v", err)
	}
	_, otherPriv, err := ed25519.GenerateKey(rand.Reader)
	if err != nil {
		t.Fatalf("GenerateKey other: %v", err)
	}

	resolver, err := policy.NewResolver([]string{"sebalabs"})
	if err != nil {
		t.Fatalf("NewResolver: %v", err)
	}

	reader := fakeLayerReader{
		layers: map[string][]policy.Bundle{
			"orgs/sebalabs/branches": {
				{
					Name:   "cache",
					Data:   map[string]string{"cache_key": "org-branch-val"},
					Images: []string{"git.apps.jseba.dev/sebalabs/homelab-ci:*"},
				},
			},
			"repos/sebalabs/homelab/protected": {
				{
					Name: "deploy",
					Data: map[string]string{"cache_key": "repo-protected-override", "prod_token": "super-secret"},
				},
			},
		},
	}

	h, err := NewHandler(
		resolver,
		reader,
		StaticPubKeyProvider{Key: pub},
		slog.New(slog.NewTextHandler(io.Discard, nil)),
	)
	if err != nil {
		t.Fatalf("NewHandler: %v", err)
	}
	srv := httptest.NewServer(h.Routes())
	defer srv.Close()

	// 1. /healthz works without signature.
	healthResp, err := srv.Client().Get(srv.URL + "/healthz")
	if err != nil {
		t.Fatalf("GET /healthz: %v", err)
	}
	healthResp.Body.Close()
	if healthResp.StatusCode != http.StatusOK {
		t.Fatalf("healthz status=%d, want 200", healthResp.StatusCode)
	}

	// 2. Unsigned request fails closed with 401.
	payload, _ := json.Marshal(secretRequest{
		Repo:     policy.Repo{Owner: "sebalabs", Name: "homelab", DefaultBranch: "main"},
		Pipeline: policy.Pipeline{Event: "pull_request", Branch: "main"},
	})
	unsignedResp, err := srv.Client().Post(srv.URL+"/secrets", "application/json", bytes.NewReader(payload))
	if err != nil {
		t.Fatalf("unsigned POST: %v", err)
	}
	unsignedResp.Body.Close()
	if unsignedResp.StatusCode != http.StatusUnauthorized {
		t.Fatalf("unsigned status=%d, want 401", unsignedResp.StatusCode)
	}

	// 3. Wrong Ed25519 key fails closed with 401.
	badClient := newSignedClient(t, otherPriv, srv.Client())
	reqBad, _ := http.NewRequest(http.MethodPost, srv.URL+"/secrets", bytes.NewReader(payload))
	badResp, err := badClient.Do(reqBad)
	if err != nil {
		t.Fatalf("wrong-key POST: %v", err)
	}
	badResp.Body.Close()
	if badResp.StatusCode != http.StatusUnauthorized {
		t.Fatalf("wrong-key status=%d, want 401", badResp.StatusCode)
	}

	goodClient := newSignedClient(t, priv, srv.Client())

	// 4. Signed PR request receives branches tier only (zero protected secrets).
	reqPR, _ := http.NewRequest(http.MethodPost, srv.URL+"/secrets", bytes.NewReader(payload))
	prResp, err := goodClient.Do(reqPR)
	if err != nil {
		t.Fatalf("PR POST: %v", err)
	}
	defer prResp.Body.Close()
	if prResp.StatusCode != http.StatusOK {
		t.Fatalf("PR status=%d, want 200", prResp.StatusCode)
	}
	var prOut secretResponse
	if err := json.NewDecoder(prResp.Body).Decode(&prOut); err != nil {
		t.Fatalf("decode PR resp: %v", err)
	}
	if len(prOut.Secrets) != 1 || prOut.Secrets[0].Name != "cache_key" || prOut.Secrets[0].Value != "org-branch-val" {
		t.Fatalf("unexpected PR secrets: %+v", prOut.Secrets)
	}

	// 5. Signed main push receives branches + protected with narrow-wins override.
	mainPayload, _ := json.Marshal(secretRequest{
		Repo:     policy.Repo{Owner: "sebalabs", Name: "homelab", DefaultBranch: "main"},
		Pipeline: policy.Pipeline{Event: "push", Branch: "main"},
	})
	reqMain, _ := http.NewRequest(http.MethodPost, srv.URL+"/secrets", bytes.NewReader(mainPayload))
	mainResp, err := goodClient.Do(reqMain)
	if err != nil {
		t.Fatalf("main POST: %v", err)
	}
	defer mainResp.Body.Close()
	if mainResp.StatusCode != http.StatusOK {
		t.Fatalf("main status=%d, want 200", mainResp.StatusCode)
	}
	var mainOut secretResponse
	if err := json.NewDecoder(mainResp.Body).Decode(&mainOut); err != nil {
		t.Fatalf("decode main resp: %v", err)
	}
	if len(mainOut.Secrets) != 2 || mainOut.Secrets[0].Value != "repo-protected-override" || mainOut.Secrets[1].Name != "prod_token" {
		t.Fatalf("unexpected main secrets: %+v", mainOut.Secrets)
	}

	// 6. Signed request for disallowed org fails with 403.
	badOrgPayload, _ := json.Marshal(secretRequest{
		Repo:     policy.Repo{Owner: "rogue", Name: "homelab", DefaultBranch: "main"},
		Pipeline: policy.Pipeline{Event: "push", Branch: "main"},
	})
	reqBadOrg, _ := http.NewRequest(http.MethodPost, srv.URL+"/secrets", bytes.NewReader(badOrgPayload))
	badOrgResp, err := goodClient.Do(reqBadOrg)
	if err != nil {
		t.Fatalf("disallowed org POST: %v", err)
	}
	badOrgResp.Body.Close()
	if badOrgResp.StatusCode != http.StatusForbidden {
		t.Fatalf("disallowed org status=%d, want 403", badOrgResp.StatusCode)
	}

	// 7. Signed request with zero matching secrets returns 204 No Content.
	emptyHandler, _ := NewHandler(resolver, fakeLayerReader{}, StaticPubKeyProvider{Key: pub}, slog.New(slog.NewTextHandler(io.Discard, nil)))
	emptySrv := httptest.NewServer(emptyHandler.Routes())
	defer emptySrv.Close()
	reqEmpty, _ := http.NewRequest(http.MethodPost, emptySrv.URL+"/secrets", bytes.NewReader(payload))
	emptyResp, err := goodClient.Do(reqEmpty)
	if err != nil {
		t.Fatalf("empty POST: %v", err)
	}
	emptyResp.Body.Close()
	if emptyResp.StatusCode != http.StatusNoContent {
		t.Fatalf("empty status=%d, want 204", emptyResp.StatusCode)
	}
}

func TestHTTPPubKeyProviderRotationRefresh(t *testing.T) {
	pub1, _, _ := ed25519.GenerateKey(rand.Reader)
	pub2, priv2, _ := ed25519.GenerateKey(rand.Reader)

	var useSecond atomic.Bool
	keySrv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		if useSecond.Load() {
			_, _ = w.Write(mustEncodePubKeyPEM(t, pub2))
			return
		}
		_, _ = w.Write(mustEncodePubKeyPEM(t, pub1))
	}))
	defer keySrv.Close()

	now := time.Date(2026, 12, 29, 12, 0, 0, 0, time.UTC)
	provider := &HTTPPubKeyProvider{
		URL:           keySrv.URL,
		HTTPClient:    keySrv.Client(),
		RefreshMinGap: 10 * time.Second,
		Now:           func() time.Time { return now },
	}

	// Prime cache with pub1.
	if _, err := provider.PublicKey(context.Background(), false); err != nil {
		t.Fatalf("prime pubkey: %v", err)
	}

	// Rotate server to pub2 and advance clock past RefreshMinGap.
	useSecond.Store(true)
	now = now.Add(30 * time.Second)

	resolver, _ := policy.NewResolver([]string{"sebalabs"})
	h, _ := NewHandler(resolver, fakeLayerReader{}, provider, slog.New(slog.NewTextHandler(io.Discard, nil)))
	srv := httptest.NewServer(h.Routes())
	defer srv.Close()

	client2 := newSignedClient(t, priv2, srv.Client())
	payload, _ := json.Marshal(secretRequest{
		Repo:     policy.Repo{Owner: "sebalabs", Name: "homelab", DefaultBranch: "main"},
		Pipeline: policy.Pipeline{Event: "pull_request", Branch: "main"},
	})
	req, _ := http.NewRequest(http.MethodPost, srv.URL+"/secrets", bytes.NewReader(payload))
	resp, err := client2.Do(req)
	if err != nil {
		t.Fatalf("rotated key POST: %v", err)
	}
	resp.Body.Close()
	if resp.StatusCode != http.StatusNoContent {
		t.Fatalf("rotated key status=%d, want 204", resp.StatusCode)
	}
}
