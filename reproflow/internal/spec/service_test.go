package spec

import (
	"strings"
	"testing"
)

func TestValidateService(t *testing.T) {
	port := map[string]any{"env": "RF_SERVICE_PORT"}
	cases := map[string]struct {
		service any
		want    string // "" = valid
	}{
		"http":        {map[string]any{"port": port, "ready": map[string]any{"http": "/health"}}, ""},
		"tcp":         {map[string]any{"port": port, "ready": map[string]any{"tcp": true}, "start_timeout_s": 30.0}, ""},
		"log":         {map[string]any{"port": port, "ready": map[string]any{"log": "listening on"}}, ""},
		"no port":     {map[string]any{"ready": map[string]any{"tcp": true}}, "port.env"},
		"bad env":     {map[string]any{"port": map[string]any{"env": "1X"}, "ready": map[string]any{"tcp": true}}, "port.env"},
		"two checks":  {map[string]any{"port": port, "ready": map[string]any{"tcp": true, "http": "/h"}}, "exactly one"},
		"no check":    {map[string]any{"port": port, "ready": map[string]any{}}, "exactly one"},
		"bad path":    {map[string]any{"port": port, "ready": map[string]any{"http": "health"}}, "starting with /"},
		"bad regex":   {map[string]any{"port": port, "ready": map[string]any{"log": "("}}, "regular expression"},
		"bad timeout": {map[string]any{"port": port, "ready": map[string]any{"tcp": true}, "start_timeout_s": 0.0}, "positive"},
		"not object":  {"x", "must be an object"},
	}
	for name, c := range cases {
		s := loadFixture(t)
		s.Raw["nodes"].(map[string]any)["train"].(map[string]any)["service"] = c.service
		problems := strings.Join(Validate(s.Raw), "\n")
		if c.want == "" && problems != "" {
			t.Errorf("%s: expected valid, got %s", name, problems)
		}
		if c.want != "" && !strings.Contains(problems, c.want) {
			t.Errorf("%s: expected problem %q, got %q", name, c.want, problems)
		}
	}
}

func TestValidateUses(t *testing.T) {
	cases := map[string]struct {
		uses any
		want string
	}{
		"endpoint":     {map[string]any{"llm": map[string]any{"env": "LLM_URL", "endpoint": "https://llm.example.org"}}, ""},
		"node":         {map[string]any{"llm": map[string]any{"env": "LLM_URL", "node": "llm"}}, ""},
		"pin":          {map[string]any{"llm": map[string]any{"env": "LLM_URL", "identity": "sha256:ab"}}, ""},
		"off":          {map[string]any{"llm": map[string]any{"env": "LLM_URL", "identity": "off"}}, ""},
		"no env":       {map[string]any{"llm": map[string]any{"node": "llm"}}, ".env must name"},
		"not service":  {map[string]any{"llm": map[string]any{"env": "LLM_URL", "node": "train"}}, "not a service node"},
		"bad endpoint": {map[string]any{"llm": map[string]any{"env": "LLM_URL", "endpoint": "llm:8080"}}, "http(s) URL"},
		"bad pin":      {map[string]any{"llm": map[string]any{"env": "LLM_URL", "identity": "abc"}}, `"sha256:..."`},
	}
	for name, c := range cases {
		s := loadFixture(t)
		nodes := s.Raw["nodes"].(map[string]any)
		nodes["llm"] = map[string]any{"run": "x", "service": map[string]any{
			"port": map[string]any{"env": "P"}, "ready": map[string]any{"tcp": true}}}
		nodes["train"].(map[string]any)["uses"] = c.uses
		problems := strings.Join(Validate(s.Raw), "\n")
		if c.want == "" && problems != "" {
			t.Errorf("%s: expected valid, got %s", name, problems)
		}
		if c.want != "" && !strings.Contains(problems, c.want) {
			t.Errorf("%s: expected problem %q, got %q", name, c.want, problems)
		}
	}
}
