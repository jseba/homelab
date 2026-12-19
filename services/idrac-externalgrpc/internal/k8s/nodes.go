package k8s

import (
	"context"
	"crypto/tls"
	"crypto/x509"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"os"
	"strings"
	"time"
)

var (
	ErrNodeNotFound   = errors.New("kubernetes node not found")
	ErrNodeNotDrained = errors.New("kubernetes node is not cordoned and drained")
)

// NodeStatus captures the minimal Kubernetes Node state needed for autoscaler decisions.
type NodeStatus struct {
	Name          string
	ProviderID    string
	Unschedulable bool
	Ready         bool
}

// NodeClient interacts with kube-apiserver to inspect readiness/drain status and delete powered-off nodes.
type NodeClient interface {
	GetNode(ctx context.Context, name string) (*NodeStatus, error)
	VerifyCordonedAndDrained(ctx context.Context, name string) error
	DeleteNode(ctx context.Context, name string) error
}

// InClusterClient calls kube-apiserver directly using the pod's mounted ServiceAccount token and CA.
type InClusterClient struct {
	APIServer  string
	TokenPath  string
	HTTPClient *http.Client
}

func NewInClusterClient() (*InClusterClient, error) {
	host := os.Getenv("KUBERNETES_SERVICE_HOST")
	port := os.Getenv("KUBERNETES_SERVICE_PORT")
	if host == "" || port == "" {
		return nil, errors.New("KUBERNETES_SERVICE_HOST/PORT not set")
	}
	caBytes, err := os.ReadFile("/var/run/secrets/kubernetes.io/serviceaccount/ca.crt")
	if err != nil {
		return nil, fmt.Errorf("read serviceaccount ca.crt: %w", err)
	}
	pool := x509.NewCertPool()
	if !pool.AppendCertsFromPEM(caBytes) {
		return nil, errors.New("failed to parse serviceaccount ca.crt")
	}
	return &InClusterClient{
		APIServer: fmt.Sprintf("https://%s:%s", host, port),
		TokenPath: "/var/run/secrets/kubernetes.io/serviceaccount/token",
		HTTPClient: &http.Client{
			Timeout: 10 * time.Second,
			Transport: &http.Transport{
				TLSClientConfig: &tls.Config{
					MinVersion: tls.VersionTLS12,
					RootCAs:    pool,
				},
			},
		},
	}, nil
}

func (c *InClusterClient) do(ctx context.Context, method, path string, out any) (int, error) {
	tokenBytes, err := os.ReadFile(c.TokenPath)
	if err != nil {
		return 0, fmt.Errorf("read serviceaccount token: %w", err)
	}
	req, err := http.NewRequestWithContext(ctx, method, strings.TrimRight(c.APIServer, "/")+path, nil)
	if err != nil {
		return 0, err
	}
	req.Header.Set("Authorization", "Bearer "+strings.TrimSpace(string(tokenBytes)))
	req.Header.Set("Accept", "application/json")

	resp, err := c.HTTPClient.Do(req)
	if err != nil {
		return 0, err
	}
	defer resp.Body.Close()

	body, err := io.ReadAll(io.LimitReader(resp.Body, 4<<20))
	if err != nil {
		return resp.StatusCode, err
	}
	if resp.StatusCode == http.StatusNotFound {
		return resp.StatusCode, ErrNodeNotFound
	}
	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		return resp.StatusCode, fmt.Errorf("kube-apiserver %s %s returned HTTP %d: %s", method, path, resp.StatusCode, strings.TrimSpace(string(body)))
	}
	if out != nil && len(body) > 0 {
		if err := json.Unmarshal(body, out); err != nil {
			return resp.StatusCode, err
		}
	}
	return resp.StatusCode, nil
}

type rawNode struct {
	Metadata struct {
		Name string `json:"name"`
	} `json:"metadata"`
	Spec struct {
		ProviderID    string `json:"providerID"`
		Unschedulable bool   `json:"unschedulable"`
	} `json:"spec"`
	Status struct {
		Conditions []struct {
			Type   string `json:"type"`
			Status string `json:"status"`
		} `json:"conditions"`
	} `json:"status"`
}

type rawPodList struct {
	Items []struct {
		Metadata struct {
			Name            string            `json:"name"`
			Namespace       string            `json:"namespace"`
			Annotations     map[string]string `json:"annotations"`
			OwnerReferences []struct {
				Kind string `json:"kind"`
			} `json:"ownerReferences"`
		} `json:"metadata"`
		Status struct {
			Phase string `json:"phase"`
		} `json:"status"`
	} `json:"items"`
}

func (c *InClusterClient) GetNode(ctx context.Context, name string) (*NodeStatus, error) {
	var n rawNode
	_, err := c.do(ctx, http.MethodGet, "/api/v1/nodes/"+url.PathEscape(name), &n)
	if err != nil {
		return nil, err
	}
	ready := false
	for _, cond := range n.Status.Conditions {
		if cond.Type == "Ready" && cond.Status == "True" {
			ready = true
			break
		}
	}
	return &NodeStatus{
		Name:          n.Metadata.Name,
		ProviderID:    n.Spec.ProviderID,
		Unschedulable: n.Spec.Unschedulable,
		Ready:         ready,
	}, nil
}

// VerifyCordonedAndDrained refuses scale-down unless the node is marked Unschedulable
// and has zero active non-DaemonSet, non-mirror pods scheduled on it.
func (c *InClusterClient) VerifyCordonedAndDrained(ctx context.Context, name string) error {
	node, err := c.GetNode(ctx, name)
	if err != nil {
		if errors.Is(err, ErrNodeNotFound) {
			return nil
		}
		return err
	}
	if !node.Unschedulable {
		return fmt.Errorf("%w: node %s spec.unschedulable is false", ErrNodeNotDrained, name)
	}
	var pods rawPodList
	q := url.QueryEscape("spec.nodeName=" + name)
	if _, err := c.do(ctx, http.MethodGet, "/api/v1/pods?fieldSelector="+q, &pods); err != nil {
		return err
	}
	var blocking []string
	for _, pod := range pods.Items {
		if pod.Status.Phase == "Succeeded" || pod.Status.Phase == "Failed" {
			continue
		}
		if _, isMirror := pod.Metadata.Annotations["kubernetes.io/config.mirror"]; isMirror {
			continue
		}
		isDaemonSet := false
		for _, ref := range pod.Metadata.OwnerReferences {
			if ref.Kind == "DaemonSet" {
				isDaemonSet = true
				break
			}
		}
		if !isDaemonSet {
			blocking = append(blocking, pod.Metadata.Namespace+"/"+pod.Metadata.Name)
		}
	}
	if len(blocking) > 0 {
		return fmt.Errorf("%w: node %s still runs workload pod(s): %s", ErrNodeNotDrained, name, strings.Join(blocking, ", "))
	}
	return nil
}

func (c *InClusterClient) DeleteNode(ctx context.Context, name string) error {
	_, err := c.do(ctx, http.MethodDelete, "/api/v1/nodes/"+url.PathEscape(name), nil)
	if errors.Is(err, ErrNodeNotFound) {
		return nil
	}
	return err
}
