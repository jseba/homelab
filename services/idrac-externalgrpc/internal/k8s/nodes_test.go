package k8s

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"testing"
)

type handlerRoundTripper struct {
	handler http.Handler
}

func (rt handlerRoundTripper) RoundTrip(req *http.Request) (*http.Response, error) {
	rec := httptest.NewRecorder()
	rt.handler.ServeHTTP(rec, req)
	return rec.Result(), nil
}

func TestVerifyCordonedAndDrainedAndDeleteNode(t *testing.T) {
	tokenFile := filepath.Join(t.TempDir(), "token")
	if err := os.WriteFile(tokenFile, []byte("test-jwt-token"), 0o600); err != nil {
		t.Fatal(err)
	}

	unschedulable := false
	includeWorkloadPod := true
	deleted := false

	handler := http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get("Authorization") != "Bearer test-jwt-token" {
			http.Error(w, "unauthorized", http.StatusUnauthorized)
			return
		}
		switch {
		case r.Method == http.MethodGet && r.URL.Path == "/api/v1/nodes/kew01":
			if deleted {
				http.NotFound(w, r)
				return
			}
			_ = json.NewEncoder(w).Encode(map[string]any{
				"metadata": map[string]any{"name": "kew01"},
				"spec": map[string]any{
					"providerID":    "idrac://kew01",
					"unschedulable": unschedulable,
				},
				"status": map[string]any{
					"conditions": []map[string]any{
						{"type": "Ready", "status": "True"},
					},
				},
			})
		case r.Method == http.MethodDelete && r.URL.Path == "/api/v1/nodes/kew01":
			deleted = true
			w.WriteHeader(http.StatusOK)
		case r.Method == http.MethodGet && r.URL.Path == "/api/v1/pods":
			items := []map[string]any{
				{
					"metadata": map[string]any{
						"name":            "cilium-abc",
						"namespace":       "kube-system",
						"ownerReferences": []map[string]any{{"kind": "DaemonSet"}},
					},
					"status": map[string]any{"phase": "Running"},
				},
				{
					"metadata": map[string]any{
						"name":        "static-pod",
						"namespace":   "kube-system",
						"annotations": map[string]string{"kubernetes.io/config.mirror": "1234"},
					},
					"status": map[string]any{"phase": "Running"},
				},
				{
					"metadata": map[string]any{
						"name":      "done-job-1",
						"namespace": "batch",
					},
					"status": map[string]any{"phase": "Succeeded"},
				},
			}
			if includeWorkloadPod {
				items = append(items, map[string]any{
					"metadata": map[string]any{
						"name":            "worker-pod-1",
						"namespace":       "default",
						"ownerReferences": []map[string]any{{"kind": "ReplicaSet"}},
					},
					"status": map[string]any{"phase": "Running"},
				})
			}
			_ = json.NewEncoder(w).Encode(map[string]any{"items": items})
		default:
			http.NotFound(w, r)
		}
	})

	client := &InClusterClient{
		APIServer:  "https://kubernetes.default.svc",
		TokenPath:  tokenFile,
		HTTPClient: &http.Client{Transport: handlerRoundTripper{handler: handler}},
	}
	ctx := context.Background()

	// Uncordoned node is rejected.
	if err := client.VerifyCordonedAndDrained(ctx, "kew01"); !errors.Is(err, ErrNodeNotDrained) {
		t.Fatalf("expected ErrNodeNotDrained when uncordoned, got %v", err)
	}

	// Cordoned node with active non-DaemonSet workload pod is still rejected.
	unschedulable = true
	if err := client.VerifyCordonedAndDrained(ctx, "kew01"); !errors.Is(err, ErrNodeNotDrained) {
		t.Fatalf("expected ErrNodeNotDrained when workload pod remains, got %v", err)
	}

	// Cordoned node with only DaemonSet, mirror, and Succeeded pods passes.
	includeWorkloadPod = false
	if err := client.VerifyCordonedAndDrained(ctx, "kew01"); err != nil {
		t.Fatalf("expected cordoned & drained node to pass, got %v", err)
	}

	// DeleteNode removes the Node object cleanly and is idempotent on 404.
	if err := client.DeleteNode(ctx, "kew01"); err != nil {
		t.Fatalf("DeleteNode: %v", err)
	}
	if !deleted {
		t.Fatal("expected DELETE /api/v1/nodes/kew01 to be invoked")
	}
	if err := client.DeleteNode(ctx, "kew01"); err != nil {
		t.Fatalf("idempotent DeleteNode on 404: %v", err)
	}
}
