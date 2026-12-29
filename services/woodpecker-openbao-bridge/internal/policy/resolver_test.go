package policy

import (
	"errors"
	"reflect"
	"testing"
)

func TestLayerPathsAndTrustClassification(t *testing.T) {
	r, err := NewResolver([]string{"sebalabs"})
	if err != nil {
		t.Fatalf("NewResolver: %v", err)
	}

	baseRepo := Repo{
		Owner:         "sebalabs",
		Name:          "homelab",
		FullName:      "sebalabs/homelab",
		DefaultBranch: "main",
	}

	tests := []struct {
		name      string
		repo      Repo
		pipeline  Pipeline
		wantTier  TrustTier
		wantPaths []string
		wantErr   error
	}{
		{
			name:     "pull_request on default branch gets branches tier only",
			repo:     baseRepo,
			pipeline: Pipeline{Event: "pull_request", Branch: "main"},
			wantTier: TierBranches,
			wantPaths: []string{
				"shared/branches",
				"orgs/sebalabs/branches",
				"repos/sebalabs/homelab/branches",
			},
		},
		{
			name:     "push on feature branch gets branches tier only",
			repo:     baseRepo,
			pipeline: Pipeline{Event: "push", Branch: "feature-x"},
			wantTier: TierBranches,
			wantPaths: []string{
				"shared/branches",
				"orgs/sebalabs/branches",
				"repos/sebalabs/homelab/branches",
			},
		},
		{
			name:     "push on default branch gets branches plus protected",
			repo:     baseRepo,
			pipeline: Pipeline{Event: "push", Branch: "main"},
			wantTier: TierProtected,
			wantPaths: []string{
				"shared/branches",
				"orgs/sebalabs/branches",
				"repos/sebalabs/homelab/branches",
				"shared/protected",
				"orgs/sebalabs/protected",
				"repos/sebalabs/homelab/protected",
			},
		},
		{
			name:     "manual on default branch gets protected",
			repo:     baseRepo,
			pipeline: Pipeline{Event: "manual", Branch: "main"},
			wantTier: TierProtected,
			wantPaths: []string{
				"shared/branches",
				"orgs/sebalabs/branches",
				"repos/sebalabs/homelab/branches",
				"shared/protected",
				"orgs/sebalabs/protected",
				"repos/sebalabs/homelab/protected",
			},
		},
		{
			name:     "fork pipeline never gets protected or tags",
			repo:     baseRepo,
			pipeline: Pipeline{Event: "push", Branch: "main", FromFork: true},
			wantTier: TierBranches,
			wantPaths: []string{
				"shared/branches",
				"orgs/sebalabs/branches",
				"repos/sebalabs/homelab/branches",
			},
		},
		{
			name:     "tag event gets branches, protected, and tags",
			repo:     baseRepo,
			pipeline: Pipeline{Event: "tag", Branch: "main", Ref: "refs/tags/v1.0.0"},
			wantTier: TierTags,
			wantPaths: []string{
				"shared/branches",
				"orgs/sebalabs/branches",
				"repos/sebalabs/homelab/branches",
				"shared/protected",
				"orgs/sebalabs/protected",
				"repos/sebalabs/homelab/protected",
				"repos/sebalabs/homelab/tags",
			},
		},
		{
			name:     "disallowed org is rejected",
			repo:     Repo{Owner: "otherorg", Name: "homelab", DefaultBranch: "main"},
			pipeline: Pipeline{Event: "push", Branch: "main"},
			wantErr:  ErrOrgNotAllowed,
		},
		{
			name:     "path traversal in repo name is rejected",
			repo:     Repo{Owner: "sebalabs", Name: "../kv", DefaultBranch: "main"},
			pipeline: Pipeline{Event: "push", Branch: "main"},
			wantErr:  ErrInvalidSlug,
		},
		{
			name:     "slash injection in owner is rejected",
			repo:     Repo{Owner: "sebalabs/other", Name: "homelab", DefaultBranch: "main"},
			pipeline: Pipeline{Event: "push", Branch: "main"},
			wantErr:  ErrInvalidSlug,
		},
	}

	for _, tc := range tests {
		t.Run(tc.name, func(t *testing.T) {
			paths, tier, err := r.LayerPaths(tc.repo, tc.pipeline)
			if tc.wantErr != nil {
				if !errors.Is(err, tc.wantErr) {
					t.Fatalf("got err=%v, want %v", err, tc.wantErr)
				}
				return
			}
			if err != nil {
				t.Fatalf("unexpected err: %v", err)
			}
			if tier != tc.wantTier {
				t.Fatalf("got tier=%q, want %q", tier, tc.wantTier)
			}
			if !reflect.DeepEqual(paths, tc.wantPaths) {
				t.Fatalf("got paths=%v, want %v", paths, tc.wantPaths)
			}
		})
	}
}

func TestMergeLayersPrecedenceAndPlaceholderFiltering(t *testing.T) {
	layers := [][]Bundle{
		// shared/branches
		{
			{Name: "_placeholder", Data: map[string]string{"managed_by": "tofu/forgejo"}},
			{
				Name:   "cache",
				Data:   map[string]string{"s3_key": "shared-val", "shared_only": "ok"},
				Images: []string{"git.apps.jseba.dev/sebalabs/homelab-ci:*"},
			},
		},
		// orgs/sebalabs/branches
		{
			{
				Name:   "cache",
				Data:   map[string]string{"s3_key": "org-val", "_internal": "skip"},
				Images: []string{"git.apps.jseba.dev/sebalabs/homelab-ci:v2"},
			},
		},
		// repos/sebalabs/homelab/protected
		{
			{
				Name:   "deploy",
				Data:   map[string]string{"s3_key": "repo-protected-val", "deploy_token": "tok-123"},
				Events: []string{"push", "manual"},
			},
		},
	}

	got := MergeLayers(layers)
	want := []Secret{
		{
			Name:   "deploy_token",
			Value:  "tok-123",
			Events: []string{"push", "manual"},
		},
		{
			Name:   "s3_key",
			Value:  "repo-protected-val",
			Events: []string{"push", "manual"},
		},
		{
			Name:   "shared_only",
			Value:  "ok",
			Images: []string{"git.apps.jseba.dev/sebalabs/homelab-ci:*"},
		},
	}
	if !reflect.DeepEqual(got, want) {
		t.Fatalf("MergeLayers mismatch:\ngot:  %+v\nwant: %+v", got, want)
	}
}
