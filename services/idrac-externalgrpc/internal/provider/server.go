package provider

import (
	"context"
	"errors"
	"fmt"
	"log/slog"
	"net/http"
	"sort"
	"strconv"
	"strings"
	"sync"
	"time"

	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/status"
	corev1 "k8s.io/api/core/v1"
	"k8s.io/apimachinery/pkg/api/resource"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"

	"github.com/jseba/homelab/services/idrac-externalgrpc/internal/k8s"
	"github.com/jseba/homelab/services/idrac-externalgrpc/internal/redfish"
	"github.com/jseba/homelab/services/idrac-externalgrpc/pkg/protos"
)

// GroupState tracks the lifecycle of one physical min=0, max=1 elastic server.
type GroupState string

const (
	StateOff          GroupState = "off"
	StateProvisioning GroupState = "provisioning"
	StateRunning      GroupState = "running"
	StateDeleting     GroupState = "deleting"
)

type groupRecord struct {
	cfg           ElasticNodeConfig
	state         GroupState
	targetSize    int32
	lastErr       string
	lastPowerOnAt time.Time
}

type metricKey struct {
	node   string
	action string
	result string
}

// Server implements cluster-autoscaler's externalgrpc CloudProviderServer for elastic Dell R640s.
type Server struct {
	protos.UnimplementedCloudProviderServer

	cfg          *Config
	power        redfish.PowerController
	nodes        k8s.NodeClient
	creds        CredentialProvider
	log          *slog.Logger
	powerOnGrace time.Duration

	mu          sync.Mutex
	groups      map[string]*groupRecord
	order       []string
	metrics     map[metricKey]int64
	guardAborts map[metricKey]int64
	bgWg        sync.WaitGroup
}

func NewServer(cfg *Config, power redfish.PowerController, nodes k8s.NodeClient, creds CredentialProvider, logger *slog.Logger) (*Server, error) {
	if err := cfg.Validate(); err != nil {
		return nil, err
	}
	if logger == nil {
		logger = slog.Default()
	}
	s := &Server{
		cfg:          cfg,
		power:        power,
		nodes:        nodes,
		creds:        creds,
		log:          logger,
		powerOnGrace: 30 * time.Second,
		groups:       make(map[string]*groupRecord, len(cfg.Nodes)),
		order:        make([]string, 0, len(cfg.Nodes)),
		metrics:      make(map[metricKey]int64),
		guardAborts:  make(map[metricKey]int64),
	}
	for _, nc := range cfg.Nodes {
		s.groups[nc.Name] = &groupRecord{
			cfg:        nc,
			state:      StateOff,
			targetSize: 0,
		}
		s.order = append(s.order, nc.Name)
	}
	return s, nil
}

func ProviderIDFor(nodeName string) string {
	return "idrac://" + nodeName
}

func (s *Server) recordMetricLocked(node, action, result string) {
	s.metrics[metricKey{node: node, action: action, result: result}]++
}

func (s *Server) recordGuardAbortLocked(node, action string, err error) {
	switch {
	case errors.Is(err, redfish.ErrActiveJobs):
		s.guardAborts[metricKey{node: node, action: action, result: "active_jobs"}]++
	case errors.Is(err, redfish.ErrBootOverrideArmed):
		s.guardAborts[metricKey{node: node, action: action, result: "boot_override"}]++
	}
}

func (s *Server) targetFor(cfg ElasticNodeConfig) (redfish.Target, error) {
	user, pass, err := s.creds.CredentialsFor(cfg.Name)
	if err != nil {
		return redfish.Target{}, err
	}
	return redfish.Target{
		NodeName:     cfg.Name,
		Endpoint:     cfg.IDRACEndpoint,
		SystemUUID:   cfg.SystemUUID,
		Model:        cfg.Model,
		Username:     user,
		Password:     pass,
		InsecureTLS:  cfg.InsecureTLS,
		PollInterval: s.cfg.PollInterval,
	}, nil
}

func (s *Server) resolveGroupName(node *protos.ExternalGrpcNode) string {
	if node == nil {
		return ""
	}
	if strings.HasPrefix(node.GetProviderID(), "idrac://") {
		cand := strings.TrimPrefix(node.GetProviderID(), "idrac://")
		if _, ok := s.groups[cand]; ok {
			return cand
		}
	}
	if _, ok := s.groups[node.GetName()]; ok {
		return node.GetName()
	}
	return ""
}

func (s *Server) toProtoNodeGroup(g *groupRecord) *protos.NodeGroup {
	return &protos.NodeGroup{
		Id:      g.cfg.Name,
		MinSize: 0,
		MaxSize: 1,
		Debug:   fmt.Sprintf("%s (U%d state=%s target=%d)", g.cfg.Name, g.cfg.RackU, g.state, g.targetSize),
	}
}

func (s *Server) NodeGroups(_ context.Context, _ *protos.NodeGroupsRequest) (*protos.NodeGroupsResponse, error) {
	s.mu.Lock()
	defer s.mu.Unlock()

	out := make([]*protos.NodeGroup, 0, len(s.order))
	for _, name := range s.order {
		out = append(out, s.toProtoNodeGroup(s.groups[name]))
	}
	return &protos.NodeGroupsResponse{NodeGroups: out}, nil
}

func (s *Server) NodeGroupForNode(_ context.Context, req *protos.NodeGroupForNodeRequest) (*protos.NodeGroupForNodeResponse, error) {
	s.mu.Lock()
	defer s.mu.Unlock()

	name := s.resolveGroupName(req.GetNode())
	if name == "" {
		return &protos.NodeGroupForNodeResponse{NodeGroup: &protos.NodeGroup{}}, nil
	}
	return &protos.NodeGroupForNodeResponse{NodeGroup: s.toProtoNodeGroup(s.groups[name])}, nil
}

func (s *Server) PricingNodePrice(_ context.Context, _ *protos.PricingNodePriceRequest) (*protos.PricingNodePriceResponse, error) {
	return nil, status.Error(codes.Unimplemented, "pricing not implemented")
}

func (s *Server) PricingPodPrice(_ context.Context, _ *protos.PricingPodPriceRequest) (*protos.PricingPodPriceResponse, error) {
	return nil, status.Error(codes.Unimplemented, "pricing not implemented")
}

func (s *Server) GPULabel(_ context.Context, _ *protos.GPULabelRequest) (*protos.GPULabelResponse, error) {
	return &protos.GPULabelResponse{Label: ""}, nil
}

func (s *Server) GetAvailableGPUTypes(_ context.Context, _ *protos.GetAvailableGPUTypesRequest) (*protos.GetAvailableGPUTypesResponse, error) {
	return &protos.GetAvailableGPUTypesResponse{}, nil
}

func (s *Server) Cleanup(_ context.Context, _ *protos.CleanupRequest) (*protos.CleanupResponse, error) {
	return &protos.CleanupResponse{}, nil
}

// Refresh reconciles in-memory node group state against live Redfish PowerState and Kubernetes Node readiness.
func (s *Server) Refresh(ctx context.Context, _ *protos.RefreshRequest) (*protos.RefreshResponse, error) {
	s.mu.Lock()
	names := append([]string(nil), s.order...)
	cfgs := make(map[string]ElasticNodeConfig, len(names))
	for _, n := range names {
		cfgs[n] = s.groups[n].cfg
	}
	s.mu.Unlock()

	for _, name := range names {
		cfg := cfgs[name]
		target, err := s.targetFor(cfg)
		if err != nil {
			s.log.Warn("refresh credential lookup failed", "node", name, "err", err)
			continue
		}
		pwr, pwrErr := s.power.GetPowerState(ctx, target)
		nodeStatus, k8sErr := s.nodes.GetNode(ctx, name)
		nodeExists := k8sErr == nil && nodeStatus != nil

		s.mu.Lock()
		g := s.groups[name]
		if g.state == StateDeleting {
			s.mu.Unlock()
			continue
		}
		if pwrErr != nil {
			g.lastErr = pwrErr.Error()
			s.recordMetricLocked(name, "refresh", "error")
			s.mu.Unlock()
			continue
		}
		g.lastErr = ""
		cleanupStaleNode := false
		switch {
		case strings.EqualFold(pwr, "Off"):
			inPowerOnGrace := g.state == StateProvisioning && !g.lastPowerOnAt.IsZero() && time.Since(g.lastPowerOnAt) < s.powerOnGrace
			if !inPowerOnGrace {
				g.state = StateOff
				g.targetSize = 0
				g.lastPowerOnAt = time.Time{}
				if nodeExists && !nodeStatus.Ready {
					cleanupStaleNode = true
				}
			}
		case strings.EqualFold(pwr, "On") && nodeExists && nodeStatus.Ready:
			g.state = StateRunning
			g.targetSize = 1
			g.lastPowerOnAt = time.Time{}
		case strings.EqualFold(pwr, "On"):
			// Server is powered on and booting or registering kubelet.
			g.state = StateProvisioning
			g.targetSize = 1
		}
		s.recordMetricLocked(name, "refresh", "ok")
		s.mu.Unlock()

		if cleanupStaleNode {
			if err := s.nodes.DeleteNode(ctx, name); err != nil {
				s.log.Warn("failed to clean up stale NotReady Node for powered-off elastic host", "node", name, "err", err)
			} else {
				s.log.Info("cleaned up stale NotReady Node for powered-off elastic host", "node", name)
			}
		}
	}

	return &protos.RefreshResponse{}, nil
}

func (s *Server) NodeGroupTargetSize(_ context.Context, req *protos.NodeGroupTargetSizeRequest) (*protos.NodeGroupTargetSizeResponse, error) {
	s.mu.Lock()
	defer s.mu.Unlock()

	g, ok := s.groups[req.GetId()]
	if !ok {
		return nil, status.Errorf(codes.NotFound, "unknown node group %q", req.GetId())
	}
	return &protos.NodeGroupTargetSizeResponse{TargetSize: g.targetSize}, nil
}

// NodeGroupIncreaseSize powers on the requested elastic R640 via guarded Redfish ComputerSystem.Reset {"ResetType": "On"}.
func (s *Server) NodeGroupIncreaseSize(ctx context.Context, req *protos.NodeGroupIncreaseSizeRequest) (*protos.NodeGroupIncreaseSizeResponse, error) {
	id := req.GetId()
	delta := req.GetDelta()
	if delta <= 0 {
		return nil, status.Errorf(codes.InvalidArgument, "delta must be positive, got %d", delta)
	}

	s.mu.Lock()
	g, ok := s.groups[id]
	if !ok {
		s.mu.Unlock()
		return nil, status.Errorf(codes.NotFound, "unknown node group %q", id)
	}
	if g.targetSize+delta > 1 {
		s.mu.Unlock()
		return nil, status.Errorf(codes.FailedPrecondition, "node group %s maxSize is 1 (current targetSize=%d, delta=%d)", id, g.targetSize, delta)
	}
	if g.state == StateDeleting {
		s.mu.Unlock()
		return nil, status.Errorf(codes.FailedPrecondition, "node group %s is currently shutting down", id)
	}
	cfg := g.cfg
	s.mu.Unlock()

	target, err := s.targetFor(cfg)
	if err != nil {
		s.mu.Lock()
		s.recordMetricLocked(id, "power_on", "error")
		s.mu.Unlock()
		return nil, status.Errorf(codes.Internal, "load iDRAC credentials for %s: %v", id, err)
	}

	if err := s.power.PowerOn(ctx, target); err != nil {
		s.mu.Lock()
		s.groups[id].lastErr = err.Error()
		s.recordMetricLocked(id, "power_on", "error")
		s.recordGuardAbortLocked(id, "power_on", err)
		s.mu.Unlock()
		if errors.Is(err, redfish.ErrActiveJobs) || errors.Is(err, redfish.ErrBootOverrideArmed) {
			return nil, status.Errorf(codes.FailedPrecondition, "power on blocked for %s: %v", id, err)
		}
		return nil, status.Errorf(codes.Internal, "power on failed for %s: %v", id, err)
	}

	s.mu.Lock()
	g = s.groups[id]
	g.state = StateProvisioning
	g.targetSize = 1
	g.lastErr = ""
	g.lastPowerOnAt = time.Now()
	s.recordMetricLocked(id, "power_on", "ok")
	s.mu.Unlock()

	s.log.Info("powered on elastic node", "node", id, "rack_u", cfg.RackU)
	return &protos.NodeGroupIncreaseSizeResponse{}, nil
}

// WaitForBackgroundShutdowns blocks until all asynchronous shutdown completion goroutines exit.
func (s *Server) WaitForBackgroundShutdowns() {
	s.bgWg.Wait()
}

// NodeGroupDeleteNodes verifies the node is cordoned & drained, issues Redfish GracefulShutdown
// (never ForceOff), and completes the PowerState == "Off" poll + Kubernetes Node deletion
// asynchronously so cluster-autoscaler's 10s externalgrpc RPC deadline is never exceeded.
func (s *Server) NodeGroupDeleteNodes(ctx context.Context, req *protos.NodeGroupDeleteNodesRequest) (*protos.NodeGroupDeleteNodesResponse, error) {
	id := req.GetId()
	if len(req.GetNodes()) == 0 {
		return nil, status.Error(codes.InvalidArgument, "nodes list must not be empty")
	}

	s.mu.Lock()
	g, ok := s.groups[id]
	if !ok {
		s.mu.Unlock()
		return nil, status.Errorf(codes.NotFound, "unknown node group %q", id)
	}
	for _, n := range req.GetNodes() {
		if s.resolveGroupName(n) != id {
			s.mu.Unlock()
			return nil, status.Errorf(codes.InvalidArgument, "node %q (%s) does not belong to node group %q", n.GetName(), n.GetProviderID(), id)
		}
	}
	if g.state == StateDeleting {
		s.mu.Unlock()
		return &protos.NodeGroupDeleteNodesResponse{}, nil
	}
	prevState := g.state
	prevTarget := g.targetSize
	g.state = StateDeleting
	cfg := g.cfg
	s.mu.Unlock()

	rollback := func(err error) {
		s.mu.Lock()
		s.groups[id].state = prevState
		s.groups[id].targetSize = prevTarget
		s.groups[id].lastErr = err.Error()
		s.recordMetricLocked(id, "shutdown", "error")
		s.recordGuardAbortLocked(id, "shutdown", err)
		s.mu.Unlock()
	}

	if err := s.nodes.VerifyCordonedAndDrained(ctx, id); err != nil {
		rollback(err)
		return nil, status.Errorf(codes.FailedPrecondition, "refusing scale-down of %s: %v", id, err)
	}

	target, err := s.targetFor(cfg)
	if err != nil {
		rollback(err)
		return nil, status.Errorf(codes.Internal, "load iDRAC credentials for %s: %v", id, err)
	}

	alreadyOff, err := s.power.InitiateGracefulShutdown(ctx, target)
	if err != nil {
		rollback(err)
		if errors.Is(err, redfish.ErrActiveJobs) || errors.Is(err, redfish.ErrBootOverrideArmed) {
			return nil, status.Errorf(codes.FailedPrecondition, "shutdown blocked for %s: %v", id, err)
		}
		return nil, status.Errorf(codes.Internal, "graceful shutdown failed for %s: %v", id, err)
	}

	if alreadyOff {
		if err := s.nodes.DeleteNode(ctx, id); err != nil {
			rollback(err)
			return nil, status.Errorf(codes.Internal, "delete Kubernetes Node %s after power-off: %v", id, err)
		}
		s.mu.Lock()
		g = s.groups[id]
		g.state = StateOff
		g.targetSize = 0
		g.lastErr = ""
		g.lastPowerOnAt = time.Time{}
		s.recordMetricLocked(id, "shutdown", "ok")
		s.mu.Unlock()
		s.log.Info("deleted Kubernetes Node for already-off elastic host", "node", id, "rack_u", cfg.RackU)
		return &protos.NodeGroupDeleteNodesResponse{}, nil
	}

	s.mu.Lock()
	g = s.groups[id]
	g.state = StateDeleting
	g.targetSize = 0
	g.lastErr = ""
	g.lastPowerOnAt = time.Time{}
	s.mu.Unlock()

	s.log.Info("initiated Redfish GracefulShutdown; awaiting PowerState=Off asynchronously", "node", id, "rack_u", cfg.RackU)

	s.bgWg.Add(1)
	go func() {
		defer s.bgWg.Done()
		bgCtx, cancel := context.WithTimeout(context.Background(), s.cfg.ShutdownTimeout)
		defer cancel()

		if err := s.power.WaitForPowerOff(bgCtx, target); err != nil {
			s.log.Error("asynchronous graceful shutdown wait failed", "node", id, "err", err)
			s.mu.Lock()
			s.groups[id].lastErr = err.Error()
			s.recordMetricLocked(id, "shutdown", "error")
			s.mu.Unlock()
			return
		}
		if err := s.nodes.DeleteNode(bgCtx, id); err != nil {
			s.log.Error("delete Kubernetes Node failed after PowerState=Off", "node", id, "err", err)
			s.mu.Lock()
			s.groups[id].lastErr = err.Error()
			s.recordMetricLocked(id, "shutdown", "error")
			s.mu.Unlock()
			return
		}
		s.mu.Lock()
		g := s.groups[id]
		g.state = StateOff
		g.targetSize = 0
		g.lastErr = ""
		g.lastPowerOnAt = time.Time{}
		s.recordMetricLocked(id, "shutdown", "ok")
		s.mu.Unlock()
		s.log.Info("gracefully shut down and deleted Kubernetes Node", "node", id, "rack_u", cfg.RackU)
	}()

	return &protos.NodeGroupDeleteNodesResponse{}, nil
}

func (s *Server) NodeGroupDecreaseTargetSize(_ context.Context, req *protos.NodeGroupDecreaseTargetSizeRequest) (*protos.NodeGroupDecreaseTargetSizeResponse, error) {
	id := req.GetId()
	delta := req.GetDelta()
	if delta >= 0 {
		return nil, status.Errorf(codes.InvalidArgument, "delta must be negative, got %d", delta)
	}

	s.mu.Lock()
	defer s.mu.Unlock()

	g, ok := s.groups[id]
	if !ok {
		return nil, status.Errorf(codes.NotFound, "unknown node group %q", id)
	}
	if g.state == StateRunning {
		return nil, status.Errorf(codes.FailedPrecondition, "cannot decrease target size for running node %s; use NodeGroupDeleteNodes", id)
	}
	if g.targetSize+delta < 0 {
		return nil, status.Errorf(codes.FailedPrecondition, "cannot decrease target size below 0 (current=%d, delta=%d)", g.targetSize, delta)
	}
	g.targetSize += delta
	if g.targetSize == 0 {
		g.state = StateOff
	}
	return &protos.NodeGroupDecreaseTargetSizeResponse{}, nil
}

func (s *Server) NodeGroupNodes(_ context.Context, req *protos.NodeGroupNodesRequest) (*protos.NodeGroupNodesResponse, error) {
	s.mu.Lock()
	defer s.mu.Unlock()

	g, ok := s.groups[req.GetId()]
	if !ok {
		return nil, status.Errorf(codes.NotFound, "unknown node group %q", req.GetId())
	}

	var instState protos.InstanceStatus_InstanceState
	switch g.state {
	case StateOff:
		return &protos.NodeGroupNodesResponse{}, nil
	case StateProvisioning:
		instState = protos.InstanceStatus_instanceCreating
	case StateRunning:
		instState = protos.InstanceStatus_instanceRunning
	case StateDeleting:
		instState = protos.InstanceStatus_instanceDeleting
	default:
		instState = protos.InstanceStatus_unspecified
	}

	return &protos.NodeGroupNodesResponse{
		Instances: []*protos.Instance{
			{
				Id: ProviderIDFor(g.cfg.Name),
				Status: &protos.InstanceStatus{
					InstanceState: instState,
				},
			},
		},
	}, nil
}

func (s *Server) NodeGroupTemplateNodeInfo(_ context.Context, req *protos.NodeGroupTemplateNodeInfoRequest) (*protos.NodeGroupTemplateNodeInfoResponse, error) {
	s.mu.Lock()
	g, ok := s.groups[req.GetId()]
	s.mu.Unlock()
	if !ok {
		return nil, status.Errorf(codes.NotFound, "unknown node group %q", req.GetId())
	}

	labels := map[string]string{
		"kubernetes.io/hostname":         g.cfg.Name,
		"kubernetes.io/os":               "linux",
		"kubernetes.io/arch":             "amd64",
		"k8s.jseba.dev/rack-u":           strconv.Itoa(g.cfg.RackU),
		"k8s.jseba.dev/storage-vlan-240": "true",
		"k8s.jseba.dev/piraeus":          "diskless",
		"k8s.jseba.dev/elastic":          "true",
		"k8s.jseba.dev/role":             "elastic-worker",
	}
	for k, v := range g.cfg.Labels {
		labels[k] = v
	}

	capCPU, err := resource.ParseQuantity(g.cfg.CPUCapacity)
	if err != nil {
		return nil, status.Errorf(codes.Internal, "invalid cpuCapacity %q: %v", g.cfg.CPUCapacity, err)
	}
	capMem, err := resource.ParseQuantity(g.cfg.MemoryCapacity)
	if err != nil {
		return nil, status.Errorf(codes.Internal, "invalid memoryCapacity %q: %v", g.cfg.MemoryCapacity, err)
	}
	allocCPU, err := resource.ParseQuantity(g.cfg.CPUAllocatable)
	if err != nil {
		return nil, status.Errorf(codes.Internal, "invalid cpuAllocatable %q: %v", g.cfg.CPUAllocatable, err)
	}
	allocMem, err := resource.ParseQuantity(g.cfg.MemoryAllocatable)
	if err != nil {
		return nil, status.Errorf(codes.Internal, "invalid memoryAllocatable %q: %v", g.cfg.MemoryAllocatable, err)
	}
	ephem, err := resource.ParseQuantity(g.cfg.EphemeralStorage)
	if err != nil {
		return nil, status.Errorf(codes.Internal, "invalid ephemeralStorage %q: %v", g.cfg.EphemeralStorage, err)
	}
	maxPods, err := resource.ParseQuantity(g.cfg.MaxPods)
	if err != nil {
		return nil, status.Errorf(codes.Internal, "invalid maxPods %q: %v", g.cfg.MaxPods, err)
	}

	node := &corev1.Node{
		ObjectMeta: metav1.ObjectMeta{
			Name:   g.cfg.Name,
			Labels: labels,
		},
		Spec: corev1.NodeSpec{
			ProviderID: ProviderIDFor(g.cfg.Name),
		},
		Status: corev1.NodeStatus{
			Capacity: corev1.ResourceList{
				corev1.ResourceCPU:              capCPU,
				corev1.ResourceMemory:           capMem,
				corev1.ResourceEphemeralStorage: ephem,
				corev1.ResourcePods:             maxPods,
			},
			Allocatable: corev1.ResourceList{
				corev1.ResourceCPU:              allocCPU,
				corev1.ResourceMemory:           allocMem,
				corev1.ResourceEphemeralStorage: ephem,
				corev1.ResourcePods:             maxPods,
			},
			Conditions: []corev1.NodeCondition{
				{Type: corev1.NodeReady, Status: corev1.ConditionTrue},
			},
		},
	}

	nodeBytes, err := node.Marshal()
	if err != nil {
		return nil, status.Errorf(codes.Internal, "marshal template v1.Node for %s: %v", g.cfg.Name, err)
	}
	return &protos.NodeGroupTemplateNodeInfoResponse{
		NodeBytes: nodeBytes,
	}, nil
}

func (s *Server) NodeGroupGetOptions(_ context.Context, _ *protos.NodeGroupAutoscalingOptionsRequest) (*protos.NodeGroupAutoscalingOptionsResponse, error) {
	return nil, status.Error(codes.Unimplemented, "use cluster-autoscaler global flags")
}

// MetricsHandler exposes minimal Prometheus text exposition format metrics and /healthz.
func (s *Server) MetricsHandler() http.Handler {
	mux := http.NewServeMux()
	mux.HandleFunc("/healthz", func(w http.ResponseWriter, _ *http.Request) {
		w.WriteHeader(http.StatusOK)
		_, _ = w.Write([]byte("ok\n"))
	})
	mux.HandleFunc("/metrics", func(w http.ResponseWriter, _ *http.Request) {
		s.mu.Lock()
		defer s.mu.Unlock()

		w.Header().Set("Content-Type", "text/plain; version=0.0.4; charset=utf-8")
		_, _ = fmt.Fprintln(w, "# HELP idrac_externalgrpc_nodegroup_target_size Current target size per elastic node group.")
		_, _ = fmt.Fprintln(w, "# TYPE idrac_externalgrpc_nodegroup_target_size gauge")
		for _, name := range s.order {
			g := s.groups[name]
			_, _ = fmt.Fprintf(w, "idrac_externalgrpc_nodegroup_target_size{node=%q,state=%q} %d\n", name, g.state, g.targetSize)
		}
		_, _ = fmt.Fprintln(w, "# HELP idrac_externalgrpc_nodegroup_state Current lifecycle state indicator per elastic node group.")
		_, _ = fmt.Fprintln(w, "# TYPE idrac_externalgrpc_nodegroup_state gauge")
		allStates := []GroupState{StateOff, StateProvisioning, StateRunning, StateDeleting}
		for _, name := range s.order {
			g := s.groups[name]
			for _, st := range allStates {
				val := 0
				if g.state == st {
					val = 1
				}
				_, _ = fmt.Fprintf(w, "idrac_externalgrpc_nodegroup_state{node=%q,state=%q} %d\n", name, st, val)
			}
		}
		_, _ = fmt.Fprintln(w, "# HELP idrac_externalgrpc_power_operations_total Counter of Redfish externalgrpc operations by node, action, and result.")
		_, _ = fmt.Fprintln(w, "# TYPE idrac_externalgrpc_power_operations_total counter")
		keys := make([]metricKey, 0, len(s.metrics))
		for k := range s.metrics {
			keys = append(keys, k)
		}
		sort.Slice(keys, func(i, j int) bool {
			if keys[i].node != keys[j].node {
				return keys[i].node < keys[j].node
			}
			if keys[i].action != keys[j].action {
				return keys[i].action < keys[j].action
			}
			return keys[i].result < keys[j].result
		})
		for _, k := range keys {
			_, _ = fmt.Fprintf(w, "idrac_externalgrpc_power_operations_total{node=%q,action=%q,result=%q} %d\n", k.node, k.action, k.result, s.metrics[k])
		}
		_, _ = fmt.Fprintln(w, "# HELP idrac_externalgrpc_guard_aborts_total Counter of Redfish power operations aborted by hardware safety guards.")
		_, _ = fmt.Fprintln(w, "# TYPE idrac_externalgrpc_guard_aborts_total counter")
		abortKeys := make([]metricKey, 0, len(s.guardAborts))
		for k := range s.guardAborts {
			abortKeys = append(abortKeys, k)
		}
		sort.Slice(abortKeys, func(i, j int) bool {
			if abortKeys[i].node != abortKeys[j].node {
				return abortKeys[i].node < abortKeys[j].node
			}
			if abortKeys[i].action != abortKeys[j].action {
				return abortKeys[i].action < abortKeys[j].action
			}
			return abortKeys[i].result < abortKeys[j].result
		})
		for _, k := range abortKeys {
			_, _ = fmt.Fprintf(w, "idrac_externalgrpc_guard_aborts_total{node=%q,action=%q,reason=%q} %d\n", k.node, k.action, k.result, s.guardAborts[k])
		}
	})
	return mux
}
