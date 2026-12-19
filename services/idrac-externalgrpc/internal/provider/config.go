package provider

import (
	"fmt"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"time"

	"gopkg.in/yaml.v3"
)

var elasticNodeNameRe = regexp.MustCompile(`^kew[0-9]{2}$`)

// Config defines the elastic R640 node groups managed by the externalgrpc server.
type Config struct {
	ListenAddr       string              `yaml:"listenAddr"`
	MetricsAddr      string              `yaml:"metricsAddr"`
	CredentialsDir   string              `yaml:"credentialsDir"`
	ShutdownTimeout  time.Duration       `yaml:"shutdownTimeout"`
	PollInterval     time.Duration       `yaml:"pollInterval"`
	Nodes            []ElasticNodeConfig `yaml:"nodes"`
}

// ElasticNodeConfig describes a single min=0, max=1 bare-metal elastic R640 node group.
type ElasticNodeConfig struct {
	Name             string            `yaml:"name"`
	RackU            int               `yaml:"rackU"`
	IDRACEndpoint    string            `yaml:"idracEndpoint"`
	SystemUUID       string            `yaml:"systemUUID"`
	Model            string            `yaml:"model"`
	InsecureTLS      bool              `yaml:"insecureTLS"`
	CPUCapacity      string            `yaml:"cpuCapacity"`
	MemoryCapacity   string            `yaml:"memoryCapacity"`
	CPUAllocatable   string            `yaml:"cpuAllocatable"`
	MemoryAllocatable string           `yaml:"memoryAllocatable"`
	EphemeralStorage string            `yaml:"ephemeralStorage"`
	MaxPods          string            `yaml:"maxPods"`
	Labels           map[string]string `yaml:"labels"`
}

func LoadConfig(path string) (*Config, error) {
	raw, err := os.ReadFile(path)
	if err != nil {
		return nil, fmt.Errorf("read config %s: %w", path, err)
	}
	var cfg Config
	if err := yaml.Unmarshal(raw, &cfg); err != nil {
		return nil, fmt.Errorf("parse config %s: %w", path, err)
	}
	if err := cfg.Validate(); err != nil {
		return nil, err
	}
	return &cfg, nil
}

func (c *Config) Validate() error {
	if c.ListenAddr == "" {
		c.ListenAddr = ":50051"
	}
	if c.MetricsAddr == "" {
		c.MetricsAddr = ":8080"
	}
	if c.ShutdownTimeout <= 0 {
		c.ShutdownTimeout = 3 * time.Minute
	}
	if c.PollInterval <= 0 {
		c.PollInterval = 5 * time.Second
	}
	if len(c.Nodes) == 0 {
		return fmt.Errorf("config must declare at least one elastic node group")
	}
	seenNames := make(map[string]bool)
	seenEndpoints := make(map[string]bool)
	for i := range c.Nodes {
		n := &c.Nodes[i]
		if !elasticNodeNameRe.MatchString(n.Name) {
			return fmt.Errorf("node %q rejected: only elastic worker hostnames (kewXX) may be autoscaled", n.Name)
		}
		if seenNames[n.Name] {
			return fmt.Errorf("duplicate elastic node group %q", n.Name)
		}
		seenNames[n.Name] = true
		if !strings.HasPrefix(n.IDRACEndpoint, "https://") {
			return fmt.Errorf("node %s idracEndpoint %q must use https://", n.Name, n.IDRACEndpoint)
		}
		if seenEndpoints[n.IDRACEndpoint] {
			return fmt.Errorf("duplicate iDRAC endpoint %q", n.IDRACEndpoint)
		}
		seenEndpoints[n.IDRACEndpoint] = true
		if n.SystemUUID == "" {
			return fmt.Errorf("node %s requires systemUUID for Redfish identity verification", n.Name)
		}
		if n.Model == "" {
			n.Model = "PowerEdge R640"
		}
		if n.EphemeralStorage == "" {
			n.EphemeralStorage = "700Gi"
		}
		if n.MaxPods == "" {
			n.MaxPods = "110"
		}
	}
	return nil
}

// CredentialProvider reads scoped power-only iDRAC credentials for a single elastic node.
type CredentialProvider interface {
	CredentialsFor(nodeName string) (username, password string, err error)
}

// FileCredentialProvider reads OpenBao-projected Secret files from
// <dir>/<nodeName>-username and <dir>/<nodeName>-password (or <dir>/<nodeName>/{username,password}).
type FileCredentialProvider struct {
	Dir string
}

func (p FileCredentialProvider) CredentialsFor(nodeName string) (string, string, error) {
	if !elasticNodeNameRe.MatchString(nodeName) {
		return "", "", fmt.Errorf("refusing credential lookup for non-elastic node %q", nodeName)
	}
	userPath := filepath.Join(p.Dir, nodeName+"-username")
	passPath := filepath.Join(p.Dir, nodeName+"-password")
	if _, err := os.Stat(userPath); err != nil {
		userPath = filepath.Join(p.Dir, nodeName, "username")
		passPath = filepath.Join(p.Dir, nodeName, "password")
	}
	uBytes, err := os.ReadFile(userPath)
	if err != nil {
		return "", "", fmt.Errorf("read username for %s: %w", nodeName, err)
	}
	pBytes, err := os.ReadFile(passPath)
	if err != nil {
		return "", "", fmt.Errorf("read password for %s: %w", nodeName, err)
	}
	u := strings.TrimSpace(string(uBytes))
	pw := strings.TrimSpace(string(pBytes))
	if u == "" || pw == "" {
		return "", "", fmt.Errorf("empty iDRAC credentials for %s", nodeName)
	}
	return u, pw, nil
}
