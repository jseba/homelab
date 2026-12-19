package main

import (
	"context"
	"flag"
	"log/slog"
	"net"
	"net/http"
	"os"
	"os/signal"
	"syscall"
	"time"

	"google.golang.org/grpc"

	"github.com/jseba/homelab/services/idrac-externalgrpc/internal/k8s"
	"github.com/jseba/homelab/services/idrac-externalgrpc/internal/provider"
	"github.com/jseba/homelab/services/idrac-externalgrpc/internal/redfish"
	"github.com/jseba/homelab/services/idrac-externalgrpc/pkg/protos"
)

func main() {
	configPath := flag.String("config", "/etc/idrac-externalgrpc/config.yaml", "Path to elastic node group config YAML")
	flag.Parse()

	logger := slog.New(slog.NewJSONHandler(os.Stdout, &slog.HandlerOptions{Level: slog.LevelInfo}))

	cfg, err := provider.LoadConfig(*configPath)
	if err != nil {
		logger.Error("failed to load configuration", "path", *configPath, "err", err)
		os.Exit(1)
	}

	k8sClient, err := k8s.NewInClusterClient()
	if err != nil {
		logger.Error("failed to initialize in-cluster Kubernetes client", "err", err)
		os.Exit(1)
	}

	srv, err := provider.NewServer(
		cfg,
		redfish.NewClient(),
		k8sClient,
		provider.FileCredentialProvider{Dir: cfg.CredentialsDir},
		logger,
	)
	if err != nil {
		logger.Error("failed to construct gRPC CloudProvider server", "err", err)
		os.Exit(1)
	}

	lis, err := net.Listen("tcp", cfg.ListenAddr)
	if err != nil {
		logger.Error("failed to bind gRPC listener", "addr", cfg.ListenAddr, "err", err)
		os.Exit(1)
	}

	grpcServer := grpc.NewServer()
	protos.RegisterCloudProviderServer(grpcServer, srv)

	httpServer := &http.Server{
		Addr:              cfg.MetricsAddr,
		Handler:           srv.MetricsHandler(),
		ReadHeaderTimeout: 5 * time.Second,
	}

	go func() {
		logger.Info("serving metrics and healthz", "addr", cfg.MetricsAddr)
		if err := httpServer.ListenAndServe(); err != nil && err != http.ErrServerClosed {
			logger.Error("metrics server error", "err", err)
		}
	}()

	go func() {
		logger.Info("serving externalgrpc CloudProvider", "addr", cfg.ListenAddr, "node_groups", len(cfg.Nodes))
		if err := grpcServer.Serve(lis); err != nil {
			logger.Error("gRPC server error", "err", err)
		}
	}()

	sigCh := make(chan os.Signal, 1)
	signal.Notify(sigCh, syscall.SIGINT, syscall.SIGTERM)
	<-sigCh
	logger.Info("shutting down gracefully")

	grpcServer.GracefulStop()
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	_ = httpServer.Shutdown(ctx)
}
