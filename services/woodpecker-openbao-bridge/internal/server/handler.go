package server

import (
	"bytes"
	"context"
	"crypto/ed25519"
	"crypto/x509"
	"encoding/json"
	"encoding/pem"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"net/http"
	"sync"
	"time"

	"github.com/yaronf/httpsign"

	"github.com/jseba/homelab/services/woodpecker-openbao-bridge/internal/policy"
)

const woodpeckerPubKeyID = "woodpecker-ci-extensions"

// LayerReader fetches OpenBao bundles for a given layer prefix (e.g. "orgs/sebalabs/branches").
type LayerReader interface {
	ReadLayer(ctx context.Context, prefix string) ([]policy.Bundle, error)
}

// PubKeyProvider returns Woodpecker's Ed25519 public key used to verify extension signatures.
type PubKeyProvider interface {
	PublicKey(ctx context.Context, forceRefresh bool) (ed25519.PublicKey, error)
}

// StaticPubKeyProvider serves a fixed Ed25519 public key (used in tests or static-key mode).
type StaticPubKeyProvider struct {
	Key ed25519.PublicKey
}

func (s StaticPubKeyProvider) PublicKey(_ context.Context, _ bool) (ed25519.PublicKey, error) {
	if len(s.Key) != ed25519.PublicKeySize {
		return nil, errors.New("invalid ed25519 public key")
	}
	return s.Key, nil
}

// HTTPPubKeyProvider fetches and caches Woodpecker's PEM public key from /api/signature/public-key.
type HTTPPubKeyProvider struct {
	URL           string
	HTTPClient    *http.Client
	RefreshMinGap time.Duration
	Now           func() time.Time

	mu          sync.Mutex
	key         ed25519.PublicKey
	lastFetched time.Time
}

func (p *HTTPPubKeyProvider) PublicKey(ctx context.Context, forceRefresh bool) (ed25519.PublicKey, error) {
	p.mu.Lock()
	defer p.mu.Unlock()

	nowFn := p.Now
	if nowFn == nil {
		nowFn = time.Now
	}
	gap := p.RefreshMinGap
	if gap <= 0 {
		gap = 30 * time.Second
	}

	if p.key != nil {
		if !forceRefresh || nowFn().Sub(p.lastFetched) < gap {
			return p.key, nil
		}
	}

	client := p.HTTPClient
	if client == nil {
		client = &http.Client{Timeout: 5 * time.Second}
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, p.URL, nil) //nolint:gosec // Operator-configured Woodpecker public-key URL.
	if err != nil {
		return nil, err
	}
	resp, err := client.Do(req) //nolint:gosec // Operator-configured Woodpecker public-key URL.
	if err != nil {
		return nil, fmt.Errorf("fetch woodpecker public key: %w", err)
	}
	defer func() { _ = resp.Body.Close() }()

	body, err := io.ReadAll(io.LimitReader(resp.Body, 64<<10))
	if err != nil {
		return nil, fmt.Errorf("read woodpecker public key: %w", err)
	}
	if resp.StatusCode != http.StatusOK {
		return nil, fmt.Errorf("fetch woodpecker public key returned status %d", resp.StatusCode)
	}

	key, err := ParseEd25519PublicKeyPEM(body)
	if err != nil {
		return nil, err
	}
	p.key = key
	p.lastFetched = nowFn()
	return key, nil
}

// ParseEd25519PublicKeyPEM parses a PKIX PEM-encoded Ed25519 public key.
func ParseEd25519PublicKeyPEM(pemBytes []byte) (ed25519.PublicKey, error) {
	block, _ := pem.Decode(pemBytes)
	if block == nil {
		return nil, errors.New("public key is not valid PEM")
	}
	parsed, err := x509.ParsePKIXPublicKey(block.Bytes)
	if err != nil {
		return nil, fmt.Errorf("parse PKIX public key: %w", err)
	}
	edKey, ok := parsed.(ed25519.PublicKey)
	if !ok {
		return nil, errors.New("public key is not Ed25519")
	}
	return edKey, nil
}

type secretRequest struct {
	Repo     policy.Repo     `json:"repo"`
	Pipeline policy.Pipeline `json:"pipeline"`
}

type secretResponse struct {
	Secrets []policy.Secret `json:"secrets"`
}

// Handler serves the Woodpecker secret extension API (`POST /secrets`) and `/healthz`.
type Handler struct {
	resolver *policy.Resolver
	reader   LayerReader
	pubKeys  PubKeyProvider
	logger   *slog.Logger
}

// NewHandler constructs a fail-closed secret extension HTTP handler.
func NewHandler(resolver *policy.Resolver, reader LayerReader, pubKeys PubKeyProvider, logger *slog.Logger) (*Handler, error) {
	if resolver == nil || reader == nil || pubKeys == nil {
		return nil, errors.New("resolver, reader, and pubKeys are required")
	}
	if logger == nil {
		logger = slog.Default()
	}
	return &Handler{
		resolver: resolver,
		reader:   reader,
		pubKeys:  pubKeys,
		logger:   logger,
	}, nil
}

// Routes returns an http.Handler with `/healthz` and `/secrets`.
func (h *Handler) Routes() http.Handler {
	mux := http.NewServeMux()
	mux.HandleFunc("GET /healthz", h.handleHealthz)
	mux.HandleFunc("POST /secrets", h.handleSecrets)
	return mux
}

func (h *Handler) handleHealthz(w http.ResponseWriter, _ *http.Request) {
	w.Header().Set("Content-Type", "text/plain; charset=utf-8")
	w.WriteHeader(http.StatusOK)
	_, _ = w.Write([]byte("ok\n"))
}

func (h *Handler) handleSecrets(w http.ResponseWriter, r *http.Request) {
	bodyBytes, err := io.ReadAll(io.LimitReader(r.Body, 1<<20))
	if err != nil {
		http.Error(w, "failed to read request body", http.StatusBadRequest)
		return
	}

	if err := h.verifySignature(r, bodyBytes); err != nil {
		h.logger.Warn("rejected unsigned or invalid woodpecker request", "error", err.Error())
		http.Error(w, "invalid signature", http.StatusUnauthorized)
		return
	}

	var req secretRequest
	if err := json.Unmarshal(bodyBytes, &req); err != nil {
		http.Error(w, "invalid request payload", http.StatusBadRequest)
		return
	}

	paths, tier, err := h.resolver.LayerPaths(req.Repo, req.Pipeline)
	if err != nil {
		status := http.StatusBadRequest
		if errors.Is(err, policy.ErrOrgNotAllowed) {
			status = http.StatusForbidden
		}
		h.logger.Warn("denied secret request",
			"owner", req.Repo.Owner,
			"repo", req.Repo.Name,
			"event", req.Pipeline.Event,
			"error", err.Error(),
		)
		http.Error(w, "request not authorized", status)
		return
	}

	layers := make([][]policy.Bundle, 0, len(paths))
	for _, p := range paths {
		bundles, err := h.reader.ReadLayer(r.Context(), p)
		if err != nil {
			h.logger.Error("failed reading openbao layer",
				"layer", p,
				"owner", req.Repo.Owner,
				"repo", req.Repo.Name,
				"error", err.Error(),
			)
			http.Error(w, "secret store unavailable", http.StatusBadGateway)
			return
		}
		layers = append(layers, bundles)
	}

	secrets := policy.MergeLayers(layers)
	h.logger.Info("resolved pipeline secrets",
		"owner", req.Repo.Owner,
		"repo", req.Repo.Name,
		"event", req.Pipeline.Event,
		"branch", req.Pipeline.Branch,
		"tier", string(tier),
		"layer_count", len(paths),
		"secret_count", len(secrets),
	)

	if len(secrets) == 0 {
		w.WriteHeader(http.StatusNoContent)
		return
	}

	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(http.StatusOK)
	_ = json.NewEncoder(w).Encode(secretResponse{Secrets: secrets})
}

func (h *Handler) verifySignature(r *http.Request, bodyBytes []byte) error {
	for attempt := 0; attempt < 2; attempt++ {
		pubKey, err := h.pubKeys.PublicKey(r.Context(), attempt == 1)
		if err != nil {
			return err
		}

		// Reset body so httpsign can compute Content-Digest accurately on each attempt.
		r.Body = io.NopCloser(bytes.NewReader(bodyBytes))

		verifier, err := httpsign.NewEd25519Verifier(
			pubKey,
			httpsign.NewVerifyConfig(),
			httpsign.Headers("@request-target", "content-digest"),
		)
		if err != nil {
			return err
		}
		if err := httpsign.VerifyRequest(woodpeckerPubKeyID, *verifier, r); err == nil {
			return nil
		} else if attempt == 1 {
			return err
		}
	}
	return errors.New("signature verification failed")
}
