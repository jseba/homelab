package main

import (
	"context"
	"errors"
	"fmt"
	"log/slog"
	"net/http"
	"os"
	"os/signal"
	"path/filepath"
	"strings"
	"syscall"
	"time"

	"github.com/jseba/homelab/services/woodpecker-openbao-bridge/internal/openbao"
	"github.com/jseba/homelab/services/woodpecker-openbao-bridge/internal/policy"
	"github.com/jseba/homelab/services/woodpecker-openbao-bridge/internal/server"
)

func main() {
	logger := slog.New(slog.NewJSONHandler(os.Stdout, &slog.HandlerOptions{
		Level: slog.LevelInfo,
	}))
	if err := run(logger); err != nil {
		logger.Error("woodpecker-openbao-bridge exited with error", "error", err.Error())
		os.Exit(1)
	}
}

func run(logger *slog.Logger) error {
	listenAddr := envOrDefault("BRIDGE_LISTEN_ADDR", ":8080")
	allowedOrgs := splitCSV(envOrDefault("BRIDGE_ALLOWED_ORGS", "sebalabs"))

	resolver, err := policy.NewResolver(allowedOrgs)
	if err != nil {
		return fmt.Errorf("invalid resolver config: %w", err)
	}

	baoClient, err := openbao.NewClient(openbao.Config{
		Addr:            envOrDefault("OPENBAO_ADDR", "https://openbao.apps.jseba.dev"),
		Mount:           envOrDefault("OPENBAO_CI_MOUNT", "ci"),
		KubernetesMount: envOrDefault("OPENBAO_K8S_AUTH_MOUNT", "kubernetes"),
		Role:            envOrDefault("OPENBAO_ROLE", "woodpecker-openbao-bridge"),
		JWTPath:         envOrDefault("OPENBAO_JWT_PATH", "/projected/openbao/token"),
	})
	if err != nil {
		return fmt.Errorf("invalid openbao client config: %w", err)
	}

	pubKeys, err := buildPubKeyProvider()
	if err != nil {
		return fmt.Errorf("invalid woodpecker public key config: %w", err)
	}

	handler, err := server.NewHandler(resolver, baoClient, pubKeys, logger)
	if err != nil {
		return fmt.Errorf("failed initializing handler: %w", err)
	}

	httpServer := &http.Server{
		Addr:              listenAddr,
		Handler:           handler.Routes(),
		ReadHeaderTimeout: 5 * time.Second,
		ReadTimeout:       15 * time.Second,
		WriteTimeout:      15 * time.Second,
		IdleTimeout:       60 * time.Second,
	}

	ctx, stop := signal.NotifyContext(context.Background(), syscall.SIGINT, syscall.SIGTERM)
	defer stop()

	errCh := make(chan error, 1)
	go func() {
		logger.Info("starting woodpecker-openbao-bridge",
			"listen_addr", listenAddr,
			"allowed_orgs", allowedOrgs,
			"openbao_addr", envOrDefault("OPENBAO_ADDR", "https://openbao.apps.jseba.dev"),
			"openbao_mount", envOrDefault("OPENBAO_CI_MOUNT", "ci"),
		)
		if err := httpServer.ListenAndServe(); err != nil && !errors.Is(err, http.ErrServerClosed) {
			errCh <- err
		}
		close(errCh)
	}()

	select {
	case err := <-errCh:
		if err != nil {
			return fmt.Errorf("http server error: %w", err)
		}
		return nil
	case <-ctx.Done():
	}

	logger.Info("shutting down woodpecker-openbao-bridge")
	shutdownCtx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	if err := httpServer.Shutdown(shutdownCtx); err != nil {
		return fmt.Errorf("graceful shutdown failed: %w", err)
	}
	return nil
}

func buildPubKeyProvider() (server.PubKeyProvider, error) {
	if pemFile := strings.TrimSpace(os.Getenv("WOODPECKER_PUBLIC_KEY_FILE")); pemFile != "" {
		cleanPath := filepath.Clean(pemFile)
		raw, err := os.ReadFile(cleanPath) //nolint:gosec // Operator-configured static public key path.
		if err != nil {
			return nil, err
		}
		key, err := server.ParseEd25519PublicKeyPEM(raw)
		if err != nil {
			return nil, err
		}
		return server.StaticPubKeyProvider{Key: key}, nil
	}

	pubKeyURL := envOrDefault(
		"WOODPECKER_PUBLIC_KEY_URL",
		"http://woodpecker-server.woodpecker.svc.cluster.local:8000/api/signature/public-key",
	)
	return &server.HTTPPubKeyProvider{URL: pubKeyURL}, nil
}

func envOrDefault(key, fallback string) string {
	if v := strings.TrimSpace(os.Getenv(key)); v != "" {
		return v
	}
	return fallback
}

func splitCSV(raw string) []string {
	parts := strings.Split(raw, ",")
	out := make([]string, 0, len(parts))
	for _, p := range parts {
		if s := strings.TrimSpace(p); s != "" {
			out = append(out, s)
		}
	}
	return out
}
