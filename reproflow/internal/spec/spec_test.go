package spec

import (
	"encoding/json"
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"testing"
)

// Digest produced by the Python plugin (rfpy.common.spec_digest) for testdata/spec_unicode.json.
const pythonDigest = "a7802d110cb52c763c721a1c0a29a1d34da9674d038fc1f717cf08b8519da708"

func loadFixture(t *testing.T) *Spec {
	t.Helper()
	data, err := os.ReadFile(filepath.Join("testdata", "spec_unicode.json"))
	if err != nil {
		t.Fatal(err)
	}
	s, err := Parse(data)
	if err != nil {
		t.Fatal(err)
	}
	return s
}

func TestDigestMatchesPythonPlugin(t *testing.T) {
	s := loadFixture(t)
	if got := Digest(s.Raw); got != pythonDigest {
		t.Fatalf("digest mismatch with the Python plugin:\n got  %s\n want %s", got, pythonDigest)
	}
	if s.SpecDigest != pythonDigest {
		t.Fatalf("fixture spec_digest field = %s", s.SpecDigest)
	}
}

func TestDigestIgnoresDescriptiveKeys(t *testing.T) {
	s := loadFixture(t)
	s.Raw["origins"] = map[string]any{"/x": "changed"}
	s.Raw["generated"] = "changed"
	s.Raw["spec_digest"] = "changed"
	if got := Digest(s.Raw); got != pythonDigest {
		t.Fatalf("origins/generated/spec_digest must not affect the digest, got %s", got)
	}
}

func TestDigestDetectsEdits(t *testing.T) {
	s := loadFixture(t)
	s.Raw["default_node"] = "evaluate"
	if Digest(s.Raw) == pythonDigest {
		t.Fatal("editing the spec must change the digest")
	}
}

func TestCanonicalStringEscaping(t *testing.T) {
	bs := string(rune(92)) // backslash
	in := string([]rune{0xe9, 0x2713, 0x1f680, 9, 34, 92, 1, 0x7f, 47, 60})
	want := `"` + strings.NewReplacer("B", bs).Replace(`Bu00e9Bu2713Bud83dBude80BtB"BBBu0001Bu007f/<`) + `"`
	var b strings.Builder
	writeASCIIString(&b, in)
	if b.String() != want {
		t.Fatalf("got %s want %s", b.String(), want)
	}
}

func TestParseKeepsPluginKeyOrder(t *testing.T) {
	s := loadFixture(t)
	if !reflect.DeepEqual(s.NodeOrder, []string{"train", "evaluate"}) {
		t.Fatalf("node order = %v", s.NodeOrder)
	}
	if s.EnvironmentOrder[0] != "python" {
		t.Fatalf("environment order = %v", s.EnvironmentOrder)
	}
	if s.Nodes["train"].Profile.Env["PYTHONHASHSEED"] != "0" || s.Nodes["evaluate"].Profile != nil {
		t.Fatalf("unexpected profiles: %+v", s.Nodes)
	}
}

func TestValidate(t *testing.T) {
	s := loadFixture(t)
	if problems := Validate(s.Raw); len(problems) != 0 {
		t.Fatalf("fixture should be valid, got %v", problems)
	}

	s.Raw["schema_version"] = "rfspec/0.1"
	s.Raw["default_node"] = "missing"
	s.Raw["nodes"].(map[string]any)["evaluate"].(map[string]any)["profile"] = map[string]any{"name": "x"}
	problems := strings.Join(Validate(s.Raw), "\n")
	for _, want := range []string{"schema_version", "default_node", "nodes.evaluate.profile"} {
		if !strings.Contains(problems, want) {
			t.Errorf("expected a problem about %s, got:\n%s", want, problems)
		}
	}

	delete(s.Raw, "container")
	if problems := Validate(s.Raw); len(problems) == 0 || !strings.Contains(problems[len(problems)-1], "container") {
		t.Fatalf("missing container must be reported, got %v", problems)
	}
}

func TestValidateSeedBinding(t *testing.T) {
	cases := map[string]struct {
		seed any
		want string // substring of the expected problem; "" means valid
	}{
		"env":         {map[string]any{"env": "RF_SEED"}, ""},
		"arg+default": {map[string]any{"arg": "--seed", "default": json.Number("3")}, ""},
		"null":        {nil, ""},
		"both":        {map[string]any{"env": "RF_SEED", "arg": "--seed"}, "exactly one"},
		"neither":     {map[string]any{"default": json.Number("1")}, "exactly one"},
		"float":       {map[string]any{"env": "S", "default": json.Number("1.5")}, "integer"},
		"not object":  {"RF_SEED", "must be null"},
	}
	for name, c := range cases {
		s := loadFixture(t)
		s.Raw["nodes"].(map[string]any)["train"].(map[string]any)["seed"] = c.seed
		problems := strings.Join(Validate(s.Raw), "\n")
		if c.want == "" && problems != "" {
			t.Errorf("%s: expected valid, got %s", name, problems)
		}
		if c.want != "" && !strings.Contains(problems, c.want) {
			t.Errorf("%s: expected problem %q, got %q", name, c.want, problems)
		}
	}
}

func TestFlakeDigest(t *testing.T) {
	d, gen := FlakeDigest(FlakeHeaderLine + "\n" + FlakeDigestPrefix + "abc\n{ }\n")
	if !gen || d != "abc" {
		t.Fatalf("got %q %v", d, gen)
	}
	if _, gen := FlakeDigest("{ description = \"hand written\"; }\n"); gen {
		t.Fatal("hand-written flake must not count as generated")
	}
}

func TestValidateBindings(t *testing.T) {
	cases := map[string]struct {
		bindings any
		want     string
	}{
		"arg+file":   {map[string]any{"model": map[string]any{"arg": "--out-dir", "file": "model.npy"}}, ""},
		"env":        {map[string]any{"model": map[string]any{"env": "MODEL_PATH"}}, ""},
		"path":       {map[string]any{"model": map[string]any{"path": "out/model.npy"}}, ""},
		"null":       {nil, ""},
		"two kinds":  {map[string]any{"model": map[string]any{"arg": "--m", "env": "M"}}, "exactly one"},
		"path+file":  {map[string]any{"model": map[string]any{"path": "out", "file": "m.npy"}}, "goes with 'arg' or 'env'"},
		"escaping":   {map[string]any{"model": map[string]any{"arg": "--o", "file": "../m.npy"}}, "relative path inside"},
		"not an io":  {map[string]any{"other": map[string]any{"arg": "--o"}}, "not in the node's inputs or outputs"},
		"not object": {"x", "must be an object"},
	}
	for name, c := range cases {
		s := loadFixture(t)
		node := s.Raw["nodes"].(map[string]any)["train"].(map[string]any)
		node["outputs"] = []any{"model"}
		node["bindings"] = c.bindings
		problems := strings.Join(Validate(s.Raw), "\n")
		if c.want == "" && problems != "" {
			t.Errorf("%s: expected valid, got %s", name, problems)
		}
		if c.want != "" && !strings.Contains(problems, c.want) {
			t.Errorf("%s: expected problem %q, got %q", name, c.want, problems)
		}
	}
}

func TestValidateDriverRequirement(t *testing.T) {
	cases := map[string]struct {
		driver any
		want   string // substring of the expected problem; "" means valid
	}{
		"full":           {map[string]any{"cuda": "12.1", "min_version": "525.60.13", "recommended_version": "530.30.02"}, ""},
		"no recommended": {map[string]any{"cuda": "10.2", "min_version": "440.33"}, ""},
		"null":           {nil, ""},
		"no min":         {map[string]any{"cuda": "12.1"}, "min_version"},
		"not a version":  {map[string]any{"cuda": "12.1", "min_version": "latest"}, "min_version"},
		"not object":     {"525.60.13", "must be an object"},
	}
	for name, c := range cases {
		s := loadFixture(t)
		s.Raw["nodes"].(map[string]any)["train"].(map[string]any)["nvidia_driver"] = c.driver
		problems := strings.Join(Validate(s.Raw), "\n")
		if c.want == "" && problems != "" {
			t.Errorf("%s: expected valid, got %s", name, problems)
		}
		if c.want != "" && !strings.Contains(problems, c.want) {
			t.Errorf("%s: expected problem %q, got %q", name, c.want, problems)
		}
	}
}

func TestValidateArtifactSource(t *testing.T) {
	cases := map[string]struct {
		source any
		want   string
	}{
		"pinned":   {map[string]any{"type": "hf", "ref": "hf:org/m@abc1234", "digest": "sha256:00"}, ""},
		"unlocked": {map[string]any{"type": "hf", "repo": "org/m"}, "not pinned"},
		"invalid":  {"hf:org/m", "must be an object"},
	}
	for name, c := range cases {
		s := loadFixture(t)
		arts := s.Raw["artifacts"].(map[string]any)
		arts["embedder"] = map[string]any{"kind": "dir", "source": c.source}
		problems := strings.Join(Validate(s.Raw), "\n")
		if c.want == "" && problems != "" {
			t.Errorf("%s: expected valid, got %s", name, problems)
		}
		if c.want != "" && !strings.Contains(problems, c.want) {
			t.Errorf("%s: expected problem %q, got %q", name, c.want, problems)
		}
	}
}
