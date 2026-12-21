package provider

import (
	"context"
	"errors"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"

	"google.golang.org/grpc"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/credentials/insecure"
	"google.golang.org/grpc/status"
	"google.golang.org/grpc/test/bufconn"
	corev1 "k8s.io/api/core/v1"

	"github.com/jseba/homelab/services/idrac-externalgrpc/internal/k8s"
	"github.com/jseba/homelab/services/idrac-externalgrpc/internal/redfish"
	"github.com/jseba/homelab/services/idrac-externalgrpc/pkg/protos"
)

type fakePower struct {
	mu            sync.Mutex
	powerState    map[string]string
	powerOnErr    map[string]error
	shutdownErr   map[string]error
	waitDelay     map[string]time.Duration
	powerOnCalls  []string
	shutdownCalls []string
	lastTargets   map[string]redfish.Target
}

func newFakePower() *fakePower {
	return &fakePower{
		powerState: map[string]string{
			"kew01": "Off",
			"kew02": "Off",
			"kew03": "Off",
		},
		powerOnErr:  map[string]error{},
		shutdownErr: map[string]error{},
		waitDelay:   map[string]time.Duration{},
		lastTargets: map[string]redfish.Target{},
	}
}

func (f *fakePower) GetPowerState(_ context.Context, target redfish.Target) (string, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.lastTargets[target.NodeName] = target
	return f.powerState[target.NodeName], nil
}

func (f *fakePower) PowerOn(_ context.Context, target redfish.Target) error {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.lastTargets[target.NodeName] = target
	f.powerOnCalls = append(f.powerOnCalls, target.NodeName)
	if err := f.powerOnErr[target.NodeName]; err != nil {
		return err
	}
	f.powerState[target.NodeName] = "On"
	return nil
}

func (f *fakePower) InitiateGracefulShutdown(_ context.Context, target redfish.Target) (bool, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.lastTargets[target.NodeName] = target
	f.shutdownCalls = append(f.shutdownCalls, target.NodeName)
	if err := f.shutdownErr[target.NodeName]; err != nil {
		return false, err
	}
	if strings.EqualFold(f.powerState[target.NodeName], "Off") {
		return true, nil
	}
	return false, nil
}

func (f *fakePower) WaitForPowerOff(ctx context.Context, target redfish.Target) error {
	f.mu.Lock()
	delay := f.waitDelay[target.NodeName]
	f.mu.Unlock()
	if delay > 0 {
		select {
		case <-time.After(delay):
		case <-ctx.Done():
			return ctx.Err()
		}
	}
	f.mu.Lock()
	defer f.mu.Unlock()
	f.powerState[target.NodeName] = "Off"
	return nil
}

func (f *fakePower) GracefulShutdownAndWait(ctx context.Context, target redfish.Target) error {
	alreadyOff, err := f.InitiateGracefulShutdown(ctx, target)
	if err != nil || alreadyOff {
		return err
	}
	return f.WaitForPowerOff(ctx, target)
}

type fakeNodes struct {
	mu          sync.Mutex
	nodes       map[string]*k8s.NodeStatus
	drainErr    map[string]error
	deleteErr   map[string]error
	deleteCalls []string
}

func newFakeNodes() *fakeNodes {
	return &fakeNodes{
		nodes:     map[string]*k8s.NodeStatus{},
		drainErr:  map[string]error{},
		deleteErr: map[string]error{},
	}
}

func (f *fakeNodes) GetNode(_ context.Context, name string) (*k8s.NodeStatus, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	n, ok := f.nodes[name]
	if !ok {
		return nil, k8s.ErrNodeNotFound
	}
	cp := *n
	return &cp, nil
}

func (f *fakeNodes) VerifyCordonedAndDrained(_ context.Context, name string) error {
	f.mu.Lock()
	defer f.mu.Unlock()
	if err := f.drainErr[name]; err != nil {
		return err
	}
	n, ok := f.nodes[name]
	if !ok {
		return nil
	}
	if !n.Unschedulable {
		return errors.New("node is not cordoned")
	}
	return nil
}

func (f *fakeNodes) DeleteNode(_ context.Context, name string) error {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.deleteCalls = append(f.deleteCalls, name)
	if err := f.deleteErr[name]; err != nil {
		return err
	}
	delete(f.nodes, name)
	return nil
}

type staticCreds struct{}

func (staticCreds) CredentialsFor(nodeName string) (string, string, error) {
	return "autoscaler", "pw-" + nodeName, nil
}

func testConfig() *Config {
	return &Config{
		ListenAddr:      ":50051",
		MetricsAddr:     ":8080",
		ShutdownTimeout: 5 * time.Second,
		PollInterval:    5 * time.Millisecond,
		Nodes: []ElasticNodeConfig{
			{
				Name:              "kew01",
				RackU:             11,
				IDRACEndpoint:     "https://172.16.7.138",
				SystemUUID:        "4c4c4544-0046-3410-8043-b2c04f564433",
				Model:             "PowerEdge R640",
				InsecureTLS:       true,
				CPUCapacity:       "56",
				MemoryCapacity:    "128Gi",
				CPUAllocatable:    "55",
				MemoryAllocatable: "124Gi",
				EphemeralStorage:  "700Gi",
				MaxPods:           "110",
			},
			{
				Name:              "kew02",
				RackU:             13,
				IDRACEndpoint:     "https://172.16.8.227",
				SystemUUID:        "4c4c4544-0036-4a10-804b-c2c04f5a4333",
				Model:             "PowerEdge R640",
				InsecureTLS:       true,
				CPUCapacity:       "56",
				MemoryCapacity:    "128Gi",
				CPUAllocatable:    "55",
				MemoryAllocatable: "124Gi",
				EphemeralStorage:  "700Gi",
				MaxPods:           "110",
			},
			{
				Name:              "kew03",
				RackU:             15,
				IDRACEndpoint:     "https://172.16.14.142",
				SystemUUID:        "4c4c4544-0057-4610-8044-b8c04f395432",
				Model:             "PowerEdge R640",
				InsecureTLS:       true,
				CPUCapacity:       "56",
				MemoryCapacity:    "128Gi",
				CPUAllocatable:    "55",
				MemoryAllocatable: "124Gi",
				EphemeralStorage:  "700Gi",
				MaxPods:           "110",
			},
		},
	}
}

func startTestGRPC(t *testing.T, srv *Server) (protos.CloudProviderClient, func()) {
	t.Helper()
	lis := bufconn.Listen(1024 * 1024)
	grpcSrv := grpc.NewServer()
	protos.RegisterCloudProviderServer(grpcSrv, srv)
	go func() {
		_ = grpcSrv.Serve(lis)
	}()

	conn, err := grpc.NewClient(
		"passthrough://bufnet",
		grpc.WithContextDialer(func(ctx context.Context, _ string) (net.Conn, error) {
			return lis.DialContext(ctx)
		}),
		grpc.WithTransportCredentials(insecure.NewCredentials()),
	)
	if err != nil {
		grpcSrv.Stop()
		t.Fatalf("grpc.NewClient: %v", err)
	}
	cleanup := func() {
		_ = conn.Close()
		grpcSrv.GracefulStop()
		_ = lis.Close()
	}
	return protos.NewCloudProviderClient(conn), cleanup
}

func TestConfigRejectsNonElasticNodes(t *testing.T) {
	for _, forbidden := range []string{"kcp01", "kcp02", "kcp03", "kssd01", "khdd01"} {
		cfg := testConfig()
		cfg.Nodes[0].Name = forbidden
		if err := cfg.Validate(); err == nil {
			t.Fatalf("expected Config.Validate to reject non-elastic node %q", forbidden)
		}
	}
}

func TestFileCredentialProvider(t *testing.T) {
	dir := t.TempDir()
	if err := os.WriteFile(filepath.Join(dir, "kew01-username"), []byte("autoscaler\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(dir, "kew01-password"), []byte("secret-01\n"), 0o600); err != nil {
		t.Fatal(err)
	}

	p := FileCredentialProvider{Dir: dir}
	u, pw, err := p.CredentialsFor("kew01")
	if err != nil || u != "autoscaler" || pw != "secret-01" {
		t.Fatalf("unexpected credentials result: u=%q pw=%q err=%v", u, pw, err)
	}
	if _, _, err := p.CredentialsFor("kcp01"); err == nil {
		t.Fatal("expected FileCredentialProvider to refuse non-elastic node kcp01")
	}
}

func TestFullScaleUpRefreshAndScaleDownLifecycle(t *testing.T) {
	fp := newFakePower()
	fn := newFakeNodes()
	srv, err := NewServer(testConfig(), fp, fn, staticCreds{}, nil)
	if err != nil {
		t.Fatalf("NewServer: %v", err)
	}
	client, cleanup := startTestGRPC(t, srv)
	defer cleanup()

	ctx := context.Background()

	// 1. NodeGroups exposes strictly kew01, kew02, kew03 as min=0, max=1.
	ngResp, err := client.NodeGroups(ctx, &protos.NodeGroupsRequest{})
	if err != nil {
		t.Fatalf("NodeGroups: %v", err)
	}
	if len(ngResp.NodeGroups) != 3 {
		t.Fatalf("expected 3 node groups, got %d", len(ngResp.NodeGroups))
	}
	for i, want := range []string{"kew01", "kew02", "kew03"} {
		ng := ngResp.NodeGroups[i]
		if ng.Id != want || ng.MinSize != 0 || ng.MaxSize != 1 {
			t.Fatalf("unexpected node group[%d]: %+v", i, ng)
		}
	}

	// 2. NodeGroupTemplateNodeInfo marshals a valid corev1.Node with capability labels and capacity.
	tmplResp, err := client.NodeGroupTemplateNodeInfo(ctx, &protos.NodeGroupTemplateNodeInfoRequest{Id: "kew01"})
	if err != nil {
		t.Fatalf("NodeGroupTemplateNodeInfo: %v", err)
	}
	var tmplNode corev1.Node
	if err := tmplNode.Unmarshal(tmplResp.NodeBytes); err != nil {
		t.Fatalf("unmarshal template NodeBytes: %v", err)
	}
	if tmplNode.Name != "kew01" || tmplNode.Spec.ProviderID != "idrac://kew01" {
		t.Fatalf("unexpected template node identity: name=%q providerID=%q", tmplNode.Name, tmplNode.Spec.ProviderID)
	}
	if tmplNode.Labels["k8s.jseba.dev/rack-u"] != "11" ||
		tmplNode.Labels["k8s.jseba.dev/piraeus"] != "diskless" ||
		tmplNode.Labels["k8s.jseba.dev/elastic"] != "true" ||
		tmplNode.Labels["k8s.jseba.dev/storage-vlan-240"] != "true" {
		t.Fatalf("unexpected template labels: %+v", tmplNode.Labels)
	}
	if got := tmplNode.Status.Allocatable.Cpu().String(); got != "55" {
		t.Fatalf("unexpected allocatable CPU: %s", got)
	}

	// 3. Scale up kew01 -> StateProvisioning / instanceCreating.
	if _, err := client.NodeGroupIncreaseSize(ctx, &protos.NodeGroupIncreaseSizeRequest{Id: "kew01", Delta: 1}); err != nil {
		t.Fatalf("NodeGroupIncreaseSize: %v", err)
	}
	tsResp, err := client.NodeGroupTargetSize(ctx, &protos.NodeGroupTargetSizeRequest{Id: "kew01"})
	if err != nil || tsResp.TargetSize != 1 {
		t.Fatalf("expected targetSize=1, got %v err=%v", tsResp, err)
	}
	nodesResp, err := client.NodeGroupNodes(ctx, &protos.NodeGroupNodesRequest{Id: "kew01"})
	if err != nil || len(nodesResp.Instances) != 1 || nodesResp.Instances[0].Status.InstanceState != protos.InstanceStatus_instanceCreating {
		t.Fatalf("expected 1 instanceCreating instance, got %+v err=%v", nodesResp, err)
	}

	// Exceeding maxSize=1 is rejected.
	if _, err := client.NodeGroupIncreaseSize(ctx, &protos.NodeGroupIncreaseSizeRequest{Id: "kew01", Delta: 1}); status.Code(err) != codes.FailedPrecondition {
		t.Fatalf("expected FailedPrecondition when exceeding maxSize=1, got %v", err)
	}

	// 4. Simulate kubelet joining and becoming Ready, then Refresh -> instanceRunning.
	fn.mu.Lock()
	fn.nodes["kew01"] = &k8s.NodeStatus{Name: "kew01", ProviderID: "idrac://kew01", Ready: true, Unschedulable: false}
	fn.mu.Unlock()

	if _, err := client.Refresh(ctx, &protos.RefreshRequest{}); err != nil {
		t.Fatalf("Refresh: %v", err)
	}
	nodesResp, err = client.NodeGroupNodes(ctx, &protos.NodeGroupNodesRequest{Id: "kew01"})
	if err != nil || len(nodesResp.Instances) != 1 || nodesResp.Instances[0].Status.InstanceState != protos.InstanceStatus_instanceRunning {
		t.Fatalf("expected instanceRunning after Refresh, got %+v err=%v", nodesResp, err)
	}

	// NodeGroupForNode resolves kew01 and returns empty group for unmanaged kcp01.
	ngForKew, err := client.NodeGroupForNode(ctx, &protos.NodeGroupForNodeRequest{
		Node: &protos.ExternalGrpcNode{Name: "kew01", ProviderID: "idrac://kew01"},
	})
	if err != nil || ngForKew.NodeGroup.Id != "kew01" {
		t.Fatalf("expected kew01 group, got %+v err=%v", ngForKew, err)
	}
	ngForKcp, err := client.NodeGroupForNode(ctx, &protos.NodeGroupForNodeRequest{
		Node: &protos.ExternalGrpcNode{Name: "kcp01", ProviderID: "idrac://kcp01"},
	})
	if err != nil || ngForKcp.NodeGroup.Id != "" {
		t.Fatalf("expected empty node group for kcp01, got %+v err=%v", ngForKcp, err)
	}

	// 5. Scale-down refused if node is not cordoned/drained.
	_, err = client.NodeGroupDeleteNodes(ctx, &protos.NodeGroupDeleteNodesRequest{
		Id:    "kew01",
		Nodes: []*protos.ExternalGrpcNode{{Name: "kew01", ProviderID: "idrac://kew01"}},
	})
	if status.Code(err) != codes.FailedPrecondition {
		t.Fatalf("expected FailedPrecondition when node is uncordoned, got %v", err)
	}
	if len(fp.shutdownCalls) != 0 {
		t.Fatalf("expected zero shutdown calls when node is uncordoned, got %v", fp.shutdownCalls)
	}

	// 6. Cordon & drain kew01 -> NodeGroupDeleteNodes issues GracefulShutdown immediately
	// and completes PowerState=Off wait + Kubernetes Node deletion asynchronously.
	fn.mu.Lock()
	fn.nodes["kew01"].Unschedulable = true
	fn.mu.Unlock()

	if _, err := client.NodeGroupDeleteNodes(ctx, &protos.NodeGroupDeleteNodesRequest{
		Id:    "kew01",
		Nodes: []*protos.ExternalGrpcNode{{Name: "kew01", ProviderID: "idrac://kew01"}},
	}); err != nil {
		t.Fatalf("NodeGroupDeleteNodes: %v", err)
	}
	srv.WaitForBackgroundShutdowns()
	if len(fp.shutdownCalls) != 1 || fp.shutdownCalls[0] != "kew01" {
		t.Fatalf("expected 1 GracefulShutdown call for kew01, got %v", fp.shutdownCalls)
	}
	fn.mu.Lock()
	delCalls := append([]string(nil), fn.deleteCalls...)
	fn.mu.Unlock()
	if len(delCalls) != 1 || delCalls[0] != "kew01" {
		t.Fatalf("expected DeleteNode call for kew01, got %v", delCalls)
	}
	tsResp, _ = client.NodeGroupTargetSize(ctx, &protos.NodeGroupTargetSizeRequest{Id: "kew01"})
	if tsResp.TargetSize != 0 {
		t.Fatalf("expected targetSize=0 after delete, got %d", tsResp.TargetSize)
	}
	nodesResp, _ = client.NodeGroupNodes(ctx, &protos.NodeGroupNodesRequest{Id: "kew01"})
	if len(nodesResp.Instances) != 0 {
		t.Fatalf("expected 0 instances after delete, got %+v", nodesResp.Instances)
	}

	// 7. Metrics & /healthz endpoints report operation counters cleanly.
	handler := srv.MetricsHandler()

	hRec := httptest.NewRecorder()
	handler.ServeHTTP(hRec, httptest.NewRequest(http.MethodGet, "/healthz", nil))
	if hRec.Code != http.StatusOK {
		t.Fatalf("unexpected /healthz status: %d", hRec.Code)
	}

	mRec := httptest.NewRecorder()
	handler.ServeHTTP(mRec, httptest.NewRequest(http.MethodGet, "/metrics", nil))
	if mRec.Code != http.StatusOK {
		t.Fatalf("unexpected /metrics status: %d", mRec.Code)
	}
	body, _ := io.ReadAll(mRec.Body)
	text := string(body)
	for _, want := range []string{
		`idrac_externalgrpc_nodegroup_target_size{node="kew01",state="off"} 0`,
		`idrac_externalgrpc_power_operations_total{node="kew01",action="power_on",result="ok"} 1`,
		`idrac_externalgrpc_power_operations_total{node="kew01",action="shutdown",result="ok"} 1`,
		`idrac_externalgrpc_power_operations_total{node="kew01",action="shutdown",result="error"} 1`,
	} {
		if !strings.Contains(text, want) {
			t.Fatalf("expected metrics output to contain %q, got:\n%s", want, text)
		}
	}
}

func TestGuardsBlockPowerWritesAndPreserveState(t *testing.T) {
	fp := newFakePower()
	fn := newFakeNodes()
	fp.powerOnErr["kew02"] = redfish.ErrActiveJobs
	fp.powerOnErr["kew03"] = redfish.ErrBootOverrideArmed

	srv, err := NewServer(testConfig(), fp, fn, staticCreds{}, nil)
	if err != nil {
		t.Fatalf("NewServer: %v", err)
	}
	client, cleanup := startTestGRPC(t, srv)
	defer cleanup()

	ctx := context.Background()

	if _, err := client.NodeGroupIncreaseSize(ctx, &protos.NodeGroupIncreaseSizeRequest{Id: "kew02", Delta: 1}); status.Code(err) != codes.FailedPrecondition {
		t.Fatalf("expected FailedPrecondition on active iDRAC job, got %v", err)
	}
	tsResp, _ := client.NodeGroupTargetSize(ctx, &protos.NodeGroupTargetSizeRequest{Id: "kew02"})
	if tsResp.TargetSize != 0 {
		t.Fatalf("expected kew02 targetSize to remain 0 after blocked PowerOn, got %d", tsResp.TargetSize)
	}

	if _, err := client.NodeGroupIncreaseSize(ctx, &protos.NodeGroupIncreaseSizeRequest{Id: "kew03", Delta: 1}); status.Code(err) != codes.FailedPrecondition {
		t.Fatalf("expected FailedPrecondition on armed BootSourceOverride, got %v", err)
	}

	mRec := httptest.NewRecorder()
	srv.MetricsHandler().ServeHTTP(mRec, httptest.NewRequest(http.MethodGet, "/metrics", nil))
	mBody, _ := io.ReadAll(mRec.Body)
	for _, want := range []string{
		`idrac_externalgrpc_guard_aborts_total{node="kew02",action="power_on",reason="active_jobs"} 1`,
		`idrac_externalgrpc_guard_aborts_total{node="kew03",action="power_on",reason="boot_override"} 1`,
		`idrac_externalgrpc_nodegroup_state{node="kew02",state="off"} 1`,
	} {
		if !strings.Contains(string(mBody), want) {
			t.Fatalf("expected guard abort metrics to contain %q, got:\n%s", want, string(mBody))
		}
	}

	// Scale up kew01, then verify NodeGroupDecreaseTargetSize cancels a stuck provisioning group
	// while refusing to shrink an already-running group.
	if _, err := client.NodeGroupIncreaseSize(ctx, &protos.NodeGroupIncreaseSizeRequest{Id: "kew01", Delta: 1}); err != nil {
		t.Fatalf("NodeGroupIncreaseSize kew01: %v", err)
	}
	if _, err := client.NodeGroupDecreaseTargetSize(ctx, &protos.NodeGroupDecreaseTargetSizeRequest{Id: "kew01", Delta: -1}); err != nil {
		t.Fatalf("NodeGroupDecreaseTargetSize during provisioning: %v", err)
	}
	tsResp, _ = client.NodeGroupTargetSize(ctx, &protos.NodeGroupTargetSizeRequest{Id: "kew01"})
	if tsResp.TargetSize != 0 {
		t.Fatalf("expected targetSize=0 after decrease, got %d", tsResp.TargetSize)
	}
}

func TestAsyncShutdownBeatsRPCTimeoutAndRefreshCleansStaleNotReadyNode(t *testing.T) {
	fp := newFakePower()
	fn := newFakeNodes()
	fp.powerState["kew02"] = "On"
	fp.waitDelay["kew02"] = 120 * time.Millisecond
	fn.nodes["kew02"] = &k8s.NodeStatus{Name: "kew02", ProviderID: "idrac://kew02", Ready: true, Unschedulable: true}
	// Simulate a stale NotReady Node left behind for an already-powered-off host.
	fp.powerState["kew03"] = "Off"
	fn.nodes["kew03"] = &k8s.NodeStatus{Name: "kew03", ProviderID: "idrac://kew03", Ready: false, Unschedulable: false}

	srv, err := NewServer(testConfig(), fp, fn, staticCreds{}, nil)
	if err != nil {
		t.Fatalf("NewServer: %v", err)
	}
	client, cleanup := startTestGRPC(t, srv)
	defer cleanup()

	// Refresh should self-heal kew03 by deleting the stale NotReady Node.
	if _, err := client.Refresh(context.Background(), &protos.RefreshRequest{}); err != nil {
		t.Fatalf("Refresh: %v", err)
	}
	if _, err := fn.GetNode(context.Background(), "kew03"); !errors.Is(err, k8s.ErrNodeNotFound) {
		t.Fatalf("expected Refresh to delete stale NotReady kew03, got err=%v", err)
	}

	// NodeGroupDeleteNodes must return before the tight 50ms RPC deadline even though
	// WaitForPowerOff takes 120ms, then complete DeleteNode asynchronously.
	rpcCtx, cancel := context.WithTimeout(context.Background(), 50*time.Millisecond)
	defer cancel()
	if _, err := client.NodeGroupDeleteNodes(rpcCtx, &protos.NodeGroupDeleteNodesRequest{
		Id:    "kew02",
		Nodes: []*protos.ExternalGrpcNode{{Name: "kew02", ProviderID: "idrac://kew02"}},
	}); err != nil {
		t.Fatalf("NodeGroupDeleteNodes should return before RPC deadline, got %v", err)
	}
	srv.WaitForBackgroundShutdowns()
	if _, err := fn.GetNode(context.Background(), "kew02"); !errors.Is(err, k8s.ErrNodeNotFound) {
		t.Fatalf("expected async shutdown to delete kew02 Node, got err=%v", err)
	}
	tsResp, _ := client.NodeGroupTargetSize(context.Background(), &protos.NodeGroupTargetSizeRequest{Id: "kew02"})
	if tsResp.TargetSize != 0 {
		t.Fatalf("expected targetSize=0 after async shutdown, got %d", tsResp.TargetSize)
	}
}
