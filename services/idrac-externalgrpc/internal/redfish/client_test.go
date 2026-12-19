package redfish

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"net/http/httptest"
	"sync"
	"testing"
	"time"
)

type mockIDRAC struct {
	mu           sync.Mutex
	powerState   string
	bootOverride string
	uuid         string
	model        string
	jobs         []JobEntry
	allowable    []string
	resetCalls   []string
	offAfterGets int
	getCount     int
}

func newMockIDRAC() *mockIDRAC {
	return &mockIDRAC{
		powerState:   "Off",
		bootOverride: "Disabled",
		uuid:         "4c4c4544-0046-3410-8043-b2c04f564433",
		model:        "PowerEdge R640",
		allowable:    []string{"On", "GracefulShutdown", "GracefulRestart"},
		jobs: []JobEntry{
			{ID: "JID_100001", Name: "BIOS Config", JobState: "Completed"},
		},
	}
}

type handlerRoundTripper struct {
	handler http.Handler
}

func (rt handlerRoundTripper) RoundTrip(req *http.Request) (*http.Response, error) {
	rec := httptest.NewRecorder()
	rt.handler.ServeHTTP(rec, req)
	return rec.Result(), nil
}

func (m *mockIDRAC) transport() http.RoundTripper {
	return handlerRoundTripper{handler: http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		user, pass, ok := r.BasicAuth()
		if !ok || user != "autoscaler" || pass != "secret-pass" {
			http.Error(w, "unauthorized", http.StatusUnauthorized)
			return
		}
		m.mu.Lock()
		defer m.mu.Unlock()

		switch {
		case r.Method == http.MethodGet && r.URL.Path == systemPath:
			m.getCount++
			if m.offAfterGets > 0 && m.getCount >= m.offAfterGets {
				m.powerState = "Off"
			}
			var sys SystemState
			sys.ID = "System.Embedded.1"
			sys.Model = m.model
			sys.UUID = m.uuid
			sys.PowerState = m.powerState
			sys.Boot.BootSourceOverrideEnabled = m.bootOverride
			sys.Actions.Reset.Target = resetPath
			sys.Actions.Reset.AllowableValues = m.allowable
			_ = json.NewEncoder(w).Encode(sys)

		case r.Method == http.MethodGet && r.URL.Path == "/redfish/v1/Managers/iDRAC.Embedded.1/Jobs":
			_ = json.NewEncoder(w).Encode(jobsCollection{Members: m.jobs})

		case r.Method == http.MethodPost && r.URL.Path == resetPath:
			var body map[string]string
			if err := json.NewDecoder(r.Body).Decode(&body); err != nil {
				http.Error(w, err.Error(), http.StatusBadRequest)
				return
			}
			rt := body["ResetType"]
			m.resetCalls = append(m.resetCalls, rt)
			if rt == "On" {
				m.powerState = "On"
			}
			w.WriteHeader(http.StatusNoContent)

		default:
			http.NotFound(w, r)
		}
	})}
}

func baseTarget() Target {
	return Target{
		NodeName:     "kew01",
		Endpoint:     "https://172.16.7.138",
		SystemUUID:   "4c4c4544-0046-3410-8043-b2c04f564433",
		Model:        "PowerEdge R640",
		Username:     "autoscaler",
		Password:     "secret-pass",
		InsecureTLS:  true,
		PollInterval: 5 * time.Millisecond,
	}
}

func TestPowerOnSuccessAndIdempotent(t *testing.T) {
	mock := newMockIDRAC()
	client := &Client{HTTPTimeout: 5 * time.Second, Transport: mock.transport()}
	target := baseTarget()

	if err := client.PowerOn(context.Background(), target); err != nil {
		t.Fatalf("PowerOn failed: %v", err)
	}
	if err := client.PowerOn(context.Background(), target); err != nil {
		t.Fatalf("second PowerOn failed: %v", err)
	}
	if len(mock.resetCalls) != 1 || mock.resetCalls[0] != "On" {
		t.Fatalf("expected exactly one On reset call, got %v", mock.resetCalls)
	}
}

func TestGracefulShutdownPollsUntilOffNeverUsesForceOff(t *testing.T) {
	mock := newMockIDRAC()
	mock.powerState = "On"
	mock.offAfterGets = 3

	client := &Client{HTTPTimeout: 5 * time.Second, Transport: mock.transport()}
	target := baseTarget()

	ctx, cancel := context.WithTimeout(context.Background(), 2*time.Second)
	defer cancel()
	if err := client.GracefulShutdownAndWait(ctx, target); err != nil {
		t.Fatalf("GracefulShutdownAndWait failed: %v", err)
	}
	if len(mock.resetCalls) != 1 || mock.resetCalls[0] != "GracefulShutdown" {
		t.Fatalf("expected only GracefulShutdown, got %v", mock.resetCalls)
	}
}

func TestPrechecksBlockActiveJobsBootOverrideAndIdentityMismatch(t *testing.T) {
	cases := []struct {
		name      string
		mutate    func(*mockIDRAC)
		wantError error
	}{
		{
			name: "scheduled JID job blocks power write",
			mutate: func(m *mockIDRAC) {
				m.jobs = append(m.jobs, JobEntry{ID: "JID_200002", Name: "BIOS Apply", JobState: "Scheduled"})
			},
			wantError: ErrActiveJobs,
		},
		{
			name: "running JID job blocks power write",
			mutate: func(m *mockIDRAC) {
				m.jobs = append(m.jobs, JobEntry{ID: "JID_200003", Name: "Firmware", JobState: "Running"})
			},
			wantError: ErrActiveJobs,
		},
		{
			name: "armed boot override blocks power write",
			mutate: func(m *mockIDRAC) {
				m.bootOverride = "Once"
			},
			wantError: ErrBootOverrideArmed,
		},
		{
			name: "UUID mismatch blocks power write",
			mutate: func(m *mockIDRAC) {
				m.uuid = "00000000-0000-0000-0000-000000000000"
			},
			wantError: ErrIdentityMismatch,
		},
		{
			name: "missing GracefulShutdown allowable value blocks shutdown",
			mutate: func(m *mockIDRAC) {
				m.powerState = "On"
				m.allowable = []string{"On", "ForceOff"}
			},
			wantError: ErrResetTypeUnsupported,
		},
	}

	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			mock := newMockIDRAC()
			tc.mutate(mock)

			client := &Client{HTTPTimeout: 5 * time.Second, Transport: mock.transport()}
			target := baseTarget()

			var err error
			if mock.powerState == "On" {
				err = client.GracefulShutdownAndWait(context.Background(), target)
			} else {
				err = client.PowerOn(context.Background(), target)
			}
			if !errors.Is(err, tc.wantError) {
				t.Fatalf("expected error %v, got %v", tc.wantError, err)
			}
			if len(mock.resetCalls) != 0 {
				t.Fatalf("expected zero Redfish resets when precheck fails, got %v", mock.resetCalls)
			}
		})
	}
}
