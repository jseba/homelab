package policy

import (
	"errors"
	"fmt"
	"regexp"
	"sort"
	"strings"
)

var slugPattern = regexp.MustCompile(`^[a-zA-Z0-9._-]+$`)

// Repo mirrors the subset of Woodpecker's model.Repo fields needed for secret resolution.
type Repo struct {
	ID            int64  `json:"id,omitempty"`
	Owner         string `json:"owner"`
	Name          string `json:"name"`
	FullName      string `json:"full_name"`
	DefaultBranch string `json:"default_branch"`
}

// Pipeline mirrors the subset of Woodpecker's model.Pipeline fields needed for secret resolution.
type Pipeline struct {
	ID       int64  `json:"id,omitempty"`
	Number   int64  `json:"number,omitempty"`
	Event    string `json:"event"`
	Branch   string `json:"branch"`
	Ref      string `json:"ref"`
	FromFork bool   `json:"from_fork,omitempty"`
}

// Bundle represents a single KV v2 secret object fetched from OpenBao.
type Bundle struct {
	Name   string
	Data   map[string]string
	Images []string
	Events []string
}

// Secret mirrors Woodpecker's model.Secret JSON payload returned by a secret extension.
type Secret struct {
	Name   string   `json:"name"`
	Value  string   `json:"value"`
	Images []string `json:"images,omitempty"`
	Events []string `json:"events,omitempty"`
}

// TrustTier classifies which OpenBao ci/ layers a pipeline is allowed to read.
type TrustTier string

const (
	TierBranches  TrustTier = "branches"
	TierProtected TrustTier = "protected"
	TierTags      TrustTier = "tags"
)

var (
	ErrOrgNotAllowed = errors.New("repository owner is not in allowed orgs")
	ErrInvalidSlug   = errors.New("invalid repository owner or name")
)

// Resolver computes ordered OpenBao KV v2 layer prefixes for a Woodpecker pipeline.
type Resolver struct {
	allowedOrgs map[string]struct{}
}

// NewResolver constructs a Resolver restricted strictly to allowedOrgs.
func NewResolver(allowedOrgs []string) (*Resolver, error) {
	orgs := make(map[string]struct{}, len(allowedOrgs))
	for _, raw := range allowedOrgs {
		org := strings.TrimSpace(raw)
		if org == "" {
			continue
		}
		if !isValidSlug(org) {
			return nil, fmt.Errorf("invalid allowed org %q: %w", org, ErrInvalidSlug)
		}
		orgs[org] = struct{}{}
	}
	if len(orgs) == 0 {
		return nil, errors.New("at least one allowed org must be configured")
	}
	return &Resolver{allowedOrgs: orgs}, nil
}

func isValidSlug(s string) bool {
	if s == "" || s == "." || s == ".." || strings.Contains(s, "..") {
		return false
	}
	return slugPattern.MatchString(s)
}

// ClassifyTrust determines the highest trust tier permitted for a pipeline.
//
// Rules:
//   - Forked pull requests or pull_request* events NEVER receive protected or tag secrets.
//   - `push` or `manual` events targeting repo.DefaultBranch (with non-empty default branch
//     and FromFork == false) receive `protected` (which includes `branches` layers).
//   - `tag` or `release` events (with FromFork == false) receive `tags` (which includes
//     `branches` and `protected` layers).
//   - All other events/branches receive `branches` only.
func ClassifyTrust(repo Repo, pipeline Pipeline) TrustTier {
	event := strings.ToLower(strings.TrimSpace(pipeline.Event))
	if pipeline.FromFork {
		return TierBranches
	}

	switch event {
	case "pull_request", "pull_request_closed", "pull_request_metadata":
		return TierBranches
	case "tag", "release":
		return TierTags
	case "push", "manual", "cron", "deployment":
		defBranch := strings.TrimSpace(repo.DefaultBranch)
		branch := strings.TrimSpace(pipeline.Branch)
		if defBranch != "" && branch == defBranch {
			return TierProtected
		}
		return TierBranches
	default:
		return TierBranches
	}
}

// LayerPaths returns the ordered list of OpenBao KV v2 prefixes (broadest -> narrowest)
// that the pipeline may read. Later entries override earlier entries on matching secret names.
func (r *Resolver) LayerPaths(repo Repo, pipeline Pipeline) ([]string, TrustTier, error) {
	owner := strings.TrimSpace(repo.Owner)
	name := strings.TrimSpace(repo.Name)
	if (owner == "" || name == "") && strings.Contains(repo.FullName, "/") {
		parts := strings.SplitN(strings.TrimSpace(repo.FullName), "/", 2)
		if owner == "" {
			owner = parts[0]
		}
		if name == "" {
			name = parts[1]
		}
	}

	if !isValidSlug(owner) || !isValidSlug(name) {
		return nil, "", fmt.Errorf("owner=%q name=%q: %w", owner, name, ErrInvalidSlug)
	}
	if _, ok := r.allowedOrgs[owner]; !ok {
		return nil, "", fmt.Errorf("owner=%q: %w", owner, ErrOrgNotAllowed)
	}

	tier := ClassifyTrust(repo, pipeline)
	paths := []string{
		"shared/branches",
		fmt.Sprintf("orgs/%s/branches", owner),
		fmt.Sprintf("repos/%s/%s/branches", owner, name),
	}

	if tier == TierProtected || tier == TierTags {
		paths = append(paths,
			"shared/protected",
			fmt.Sprintf("orgs/%s/protected", owner),
			fmt.Sprintf("repos/%s/%s/protected", owner, name),
		)
	}

	if tier == TierTags {
		paths = append(paths, fmt.Sprintf("repos/%s/%s/tags", owner, name))
	}

	return paths, tier, nil
}

// MergeLayers flattens ordered layers of bundles into a deterministic, name-sorted
// slice of Woodpecker Secrets. Later layers override earlier layers on matching secret names;
// within the same layer, bundles are processed in sorted bundle-name order for determinism.
// Any bundle named `_placeholder` (or starting with `_`) is skipped.
func MergeLayers(layers [][]Bundle) []Secret {
	merged := make(map[string]Secret)

	for _, layer := range layers {
		sortedBundles := make([]Bundle, len(layer))
		copy(sortedBundles, layer)
		sort.Slice(sortedBundles, func(i, j int) bool {
			return sortedBundles[i].Name < sortedBundles[j].Name
		})

		for _, b := range sortedBundles {
			if b.Name == "" || strings.HasPrefix(b.Name, "_") {
				continue
			}
			keys := make([]string, 0, len(b.Data))
			for k := range b.Data {
				keys = append(keys, k)
			}
			sort.Strings(keys)

			for _, k := range keys {
				name := strings.TrimSpace(k)
				if name == "" || strings.HasPrefix(name, "_") {
					continue
				}
				merged[name] = Secret{
					Name:   name,
					Value:  b.Data[k],
					Images: cloneSlice(b.Images),
					Events: cloneSlice(b.Events),
				}
			}
		}
	}

	out := make([]Secret, 0, len(merged))
	for _, s := range merged {
		out = append(out, s)
	}
	sort.Slice(out, func(i, j int) bool {
		return out[i].Name < out[j].Name
	})
	return out
}

func cloneSlice(in []string) []string {
	if len(in) == 0 {
		return nil
	}
	cp := make([]string, len(in))
	copy(cp, in)
	return cp
}
