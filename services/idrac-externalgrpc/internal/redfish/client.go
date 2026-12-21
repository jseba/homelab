package redfish

import (
	"bytes"
	"context"
	"crypto/tls"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"regexp"
	"slices"
	"strings"
	"time"
)

const (
	systemPath = "/redfish/v1/Systems/System.Embedded.1"
	resetPath  = "/redfish/v1/Systems/System.Embedded.1/Actions/ComputerSystem.Reset"
	jobsPath   = "/redfish/v1/Managers/iDRAC.Embedded.1/Jobs?$expand=.($levels=1)"
)

var jidPattern = regexp.MustCompile(`^JID_[0-9]+$`)

// terminalJobStates are Dell iDRAC9 JobState values that do not block host power actions.
var terminalJobStates = map[string]bool{
	"completed":           true,
	"completedwitherrors": true,
	"failed":              true,
	"canceled":            true,
	"cancelled":           true,
}

var (
	ErrActiveJobs           = errors.New("redfish precheck blocked: active or scheduled JID_* job(s) present")
	ErrBootOverrideArmed    = errors.New("redfish precheck blocked: BootSourceOverrideEnabled is not Disabled")
	ErrIdentityMismatch     = errors.New("redfish identity verification failed")
	ErrResetTypeUnsupported = errors.New("requested ResetType not advertised by ComputerSystem.Reset")
)

// Target describes one elastic R640 iDRAC9 endpoint and its expected hardware identity.
type Target struct {
	NodeName     string
	Endpoint     string // e.g. https://172.16.7.138
	SystemUUID   string
	Model        string // e.g. PowerEdge R640
	Username     string
	Password     string
	InsecureTLS  bool
	PollInterval time.Duration
}

// SystemState models the verified subset of /redfish/v1/Systems/System.Embedded.1.
type SystemState struct {
	ID         string `json:"Id"`
	Model      string `json:"Model"`
	UUID       string `json:"UUID"`
	PowerState string `json:"PowerState"`
	Boot       struct {
		BootSourceOverrideEnabled string `json:"BootSourceOverrideEnabled"`
		BootSourceOverrideTarget  string `json:"BootSourceOverrideTarget"`
	} `json:"Boot"`
	Actions struct {
		Reset struct {
			Target          string   `json:"target"`
			AllowableValues []string `json:"ResetType@Redfish.AllowableValues"`
		} `json:"#ComputerSystem.Reset"`
	} `json:"Actions"`
}

// JobEntry models one expanded iDRAC9 job in /Managers/iDRAC.Embedded.1/Jobs.
type JobEntry struct {
	ID       string `json:"Id"`
	Name     string `json:"Name"`
	JobState string `json:"JobState"`
	JobType  string `json:"JobType"`
}

type jobsCollection struct {
	Members []JobEntry `json:"Members"`
}

// PowerController abstracts guarded iDRAC9 power operations for the gRPC server.
type PowerController interface {
	GetPowerState(ctx context.Context, target Target) (string, error)
	PowerOn(ctx context.Context, target Target) error
	InitiateGracefulShutdown(ctx context.Context, target Target) (alreadyOff bool, err error)
	WaitForPowerOff(ctx context.Context, target Target) error
	GracefulShutdownAndWait(ctx context.Context, target Target) error
}

// Client executes guarded Redfish HTTPS requests against Dell iDRAC9 controllers.
type Client struct {
	HTTPTimeout time.Duration
	Transport   http.RoundTripper
}

func NewClient() *Client {
	return &Client{
		HTTPTimeout: 15 * time.Second,
	}
}

func (c *Client) httpClient(insecureTLS bool) *http.Client {
	tr := c.Transport
	if tr == nil {
		tr = &http.Transport{
			TLSClientConfig: &tls.Config{
				MinVersion:         tls.VersionTLS12,
				InsecureSkipVerify: insecureTLS, //nolint:gosec // iDRAC9 uses self-signed LAN certs unless custom CA is mounted
			},
		}
	}
	timeout := c.HTTPTimeout
	if timeout <= 0 {
		timeout = 15 * time.Second
	}
	return &http.Client{
		Transport: tr,
		Timeout:   timeout,
	}
}

func (c *Client) doJSON(ctx context.Context, target Target, method, path string, reqBody any, out any) error {
	var bodyReader io.Reader
	if reqBody != nil {
		raw, err := json.Marshal(reqBody)
		if err != nil {
			return fmt.Errorf("marshal request body: %w", err)
		}
		bodyReader = bytes.NewReader(raw)
	}

	url := strings.TrimRight(target.Endpoint, "/") + path
	req, err := http.NewRequestWithContext(ctx, method, url, bodyReader)
	if err != nil {
		return fmt.Errorf("build request %s %s: %w", method, path, err)
	}
	req.SetBasicAuth(target.Username, target.Password)
	req.Header.Set("Accept", "application/json")
	if reqBody != nil {
		req.Header.Set("Content-Type", "application/json")
	}

	resp, err := c.httpClient(target.InsecureTLS).Do(req)
	if err != nil {
		return fmt.Errorf("redfish %s %s on %s: %w", method, path, target.NodeName, err)
	}
	defer resp.Body.Close()

	respBytes, err := io.ReadAll(io.LimitReader(resp.Body, 1<<20))
	if err != nil {
		return fmt.Errorf("read response %s %s on %s: %w", method, path, target.NodeName, err)
	}
	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		return fmt.Errorf("redfish %s %s on %s returned HTTP %d: %s", method, path, target.NodeName, resp.StatusCode, strings.TrimSpace(string(respBytes)))
	}
	if out != nil && len(respBytes) > 0 {
		if err := json.Unmarshal(respBytes, out); err != nil {
			return fmt.Errorf("decode response %s %s on %s: %w", method, path, target.NodeName, err)
		}
	}
	return nil
}

func (c *Client) getVerifiedSystem(ctx context.Context, target Target) (*SystemState, error) {
	var sys SystemState
	if err := c.doJSON(ctx, target, http.MethodGet, systemPath, nil, &sys); err != nil {
		return nil, err
	}
	if sys.ID != "System.Embedded.1" {
		return nil, fmt.Errorf("%w: unexpected System Id %q", ErrIdentityMismatch, sys.ID)
	}
	if target.SystemUUID != "" && !strings.EqualFold(sys.UUID, target.SystemUUID) {
		return nil, fmt.Errorf("%w: UUID %q does not match expected %q", ErrIdentityMismatch, sys.UUID, target.SystemUUID)
	}
	if target.Model != "" && !strings.EqualFold(sys.Model, target.Model) {
		return nil, fmt.Errorf("%w: Model %q does not match expected %q", ErrIdentityMismatch, sys.Model, target.Model)
	}
	if sys.Actions.Reset.Target != "" && sys.Actions.Reset.Target != resetPath {
		return nil, fmt.Errorf("%w: unexpected reset target %q", ErrIdentityMismatch, sys.Actions.Reset.Target)
	}
	return &sys, nil
}

func (c *Client) assertNoActiveJobs(ctx context.Context, target Target) error {
	var jobs jobsCollection
	if err := c.doJSON(ctx, target, http.MethodGet, jobsPath, nil, &jobs); err != nil {
		return err
	}
	var blocking []string
	for _, job := range jobs.Members {
		if !jidPattern.MatchString(job.ID) {
			continue
		}
		stateKey := strings.ToLower(strings.TrimSpace(job.JobState))
		if !terminalJobStates[stateKey] {
			blocking = append(blocking, fmt.Sprintf("%s(%s)", job.ID, job.JobState))
		}
	}
	if len(blocking) > 0 {
		return fmt.Errorf("%w on %s: %s", ErrActiveJobs, target.NodeName, strings.Join(blocking, ", "))
	}
	return nil
}

func (c *Client) precheckForPowerWrite(ctx context.Context, target Target) (*SystemState, error) {
	sys, err := c.getVerifiedSystem(ctx, target)
	if err != nil {
		return nil, err
	}
	if sys.Boot.BootSourceOverrideEnabled != "Disabled" {
		return nil, fmt.Errorf(
			"%w on %s: BootSourceOverrideEnabled=%q target=%q",
			ErrBootOverrideArmed,
			target.NodeName,
			sys.Boot.BootSourceOverrideEnabled,
			sys.Boot.BootSourceOverrideTarget,
		)
	}
	if err := c.assertNoActiveJobs(ctx, target); err != nil {
		return nil, err
	}
	return sys, nil
}

// GetPowerState returns the verified Redfish PowerState ("On" or "Off").
func (c *Client) GetPowerState(ctx context.Context, target Target) (string, error) {
	sys, err := c.getVerifiedSystem(ctx, target)
	if err != nil {
		return "", err
	}
	return sys.PowerState, nil
}

// PowerOn enforces ansible/IDRAC.md prechecks and issues ComputerSystem.Reset {"ResetType": "On"}.
func (c *Client) PowerOn(ctx context.Context, target Target) error {
	sys, err := c.precheckForPowerWrite(ctx, target)
	if err != nil {
		return err
	}
	if strings.EqualFold(sys.PowerState, "On") {
		return nil
	}
	if !slices.Contains(sys.Actions.Reset.AllowableValues, "On") {
		return fmt.Errorf("%w: On not in %v", ErrResetTypeUnsupported, sys.Actions.Reset.AllowableValues)
	}
	return c.doJSON(ctx, target, http.MethodPost, resetPath, map[string]string{"ResetType": "On"}, nil)
}

// InitiateGracefulShutdown enforces ansible/IDRAC.md prechecks and issues ONLY
// GracefulShutdown (never ForceOff or iDRAC reset) without blocking on OS shutdown.
func (c *Client) InitiateGracefulShutdown(ctx context.Context, target Target) (bool, error) {
	sys, err := c.precheckForPowerWrite(ctx, target)
	if err != nil {
		return false, err
	}
	if strings.EqualFold(sys.PowerState, "Off") {
		return true, nil
	}
	if !slices.Contains(sys.Actions.Reset.AllowableValues, "GracefulShutdown") {
		return false, fmt.Errorf("%w: GracefulShutdown not in %v", ErrResetTypeUnsupported, sys.Actions.Reset.AllowableValues)
	}
	if err := c.doJSON(ctx, target, http.MethodPost, resetPath, map[string]string{"ResetType": "GracefulShutdown"}, nil); err != nil {
		return false, err
	}
	return false, nil
}

// WaitForPowerOff polls Redfish PowerState until the server reaches "Off" or ctx expires.
func (c *Client) WaitForPowerOff(ctx context.Context, target Target) error {
	pollInterval := target.PollInterval
	if pollInterval <= 0 {
		pollInterval = 5 * time.Second
	}
	ticker := time.NewTicker(pollInterval)
	defer ticker.Stop()

	for {
		select {
		case <-ctx.Done():
			return fmt.Errorf("timed out waiting for %s to reach PowerState=Off after GracefulShutdown: %w", target.NodeName, ctx.Err())
		case <-ticker.C:
			state, err := c.GetPowerState(ctx, target)
			if err != nil {
				continue
			}
			if strings.EqualFold(state, "Off") {
				return nil
			}
		}
	}
}

// GracefulShutdownAndWait enforces ansible/IDRAC.md prechecks, issues ONLY GracefulShutdown
// (never ForceOff or iDRAC reset), and polls until PowerState == "Off".
func (c *Client) GracefulShutdownAndWait(ctx context.Context, target Target) error {
	alreadyOff, err := c.InitiateGracefulShutdown(ctx, target)
	if err != nil || alreadyOff {
		return err
	}
	return c.WaitForPowerOff(ctx, target)
}
