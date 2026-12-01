// Package plugin talks to language plugins (e.g. rf-py) through the plugin contract:
//
//	<plugin> info                       {"name", "language", "version"}
//	<plugin> detect  <path>             exit 0 if the plugin handles the project
//	<plugin> check   <path>             {"plugin": {...}, "findings": [...]}
//	<plugin> compile <path> --dry-run   the canonical spec JSON, writes nothing
//	<plugin> compile <path>             writes reproflow.spec.json + flake.nix
//
// The core only ever sees these outputs; it never parses language-specific files.
package plugin

import (
	"bytes"
	"encoding/json"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"sort"
	"strings"
)

// EnvVar lists plugin commands, separated by ';'. Each command is split on
// whitespace, e.g. "rfpy;python3 /path/to/rf-r.py".
const EnvVar = "RF_PLUGINS"

// Prefix of plugin executables found on PATH when RF_PLUGINS is unset
// (reproflow-plugin-python, ...): the core knows no plugin by name.
const PathPrefix = "reproflow-plugin-"

type Info struct {
	Name     string `json:"name"`
	Language string `json:"language"`
	Version  string `json:"version"`
	// Optional: how a project is set up for the plugin (e.g. a command), shown
	// when no plugin claims a project.
	Init string `json:"init,omitempty"`
}

type Finding struct {
	Level string `json:"level"` // ERROR, WARN, OK, INFO
	Where string `json:"where"`
	Msg   string `json:"msg"`
}

type CheckResult struct {
	Plugin   Info      `json:"plugin"`
	Findings []Finding `json:"findings"`
}

type CompileResult struct {
	Wrote      []string `json:"wrote"`
	SpecDigest string   `json:"spec_digest"`
}

type Plugin struct {
	Command string
	Info    Info
	argv    []string
}

func New(command string) *Plugin {
	return &Plugin{Command: command, argv: strings.Fields(command)}
}

// Configured returns the plugins listed in RF_PLUGINS, or the defaults found on PATH.
func Configured() []*Plugin {
	var plugins []*Plugin
	if v := strings.TrimSpace(os.Getenv(EnvVar)); v != "" {
		for _, c := range strings.Split(v, ";") {
			if c = strings.TrimSpace(c); c != "" {
				plugins = append(plugins, New(c))
			}
		}
		return plugins
	}
	seen := map[string]bool{}
	for _, dir := range filepath.SplitList(os.Getenv("PATH")) {
		matches, _ := filepath.Glob(filepath.Join(dir, PathPrefix+"*"))
		sort.Strings(matches)
		for _, m := range matches {
			name := filepath.Base(m)
			if st, err := os.Stat(m); err != nil || st.IsDir() || st.Mode()&0o111 == 0 || seen[name] {
				continue // PATH order: the first executable of a name wins
			}
			seen[name] = true
			plugins = append(plugins, New(m))
		}
	}
	return plugins
}

func (p *Plugin) run(stderrPassthrough bool, args ...string) ([]byte, error) {
	if len(p.argv) == 0 {
		return nil, fmt.Errorf("empty plugin command")
	}
	cmd := exec.Command(p.argv[0], append(p.argv[1:], args...)...)
	var stdout, stderr bytes.Buffer
	cmd.Stdout = &stdout
	if stderrPassthrough {
		cmd.Stderr = os.Stderr
	} else {
		cmd.Stderr = &stderr
	}
	if err := cmd.Run(); err != nil {
		msg := strings.TrimSpace(stderr.String())
		if msg == "" {
			msg = err.Error()
		}
		return stdout.Bytes(), fmt.Errorf("plugin %q %s: %s", p.Command, args[0], msg)
	}
	return stdout.Bytes(), nil
}

func (p *Plugin) LoadInfo() error {
	out, err := p.run(false, "info")
	if err != nil {
		return err
	}
	if err := json.Unmarshal(out, &p.Info); err != nil || p.Info.Name == "" {
		return fmt.Errorf("plugin %q returned invalid info: %s", p.Command, strings.TrimSpace(string(out)))
	}
	return nil
}

func (p *Plugin) Detect(path string) bool {
	ok, _ := p.DetectWhy(path)
	return ok
}

// DetectWhy also returns why a plugin declined, if it said so on stderr
// (e.g. its project file doesn't parse): shown when no plugin handles a project.
func (p *Plugin) DetectWhy(path string) (bool, string) {
	cmd := exec.Command(p.argv[0], append(p.argv[1:], "detect", path)...)
	var stderr bytes.Buffer
	cmd.Stderr = &stderr
	err := cmd.Run()
	return err == nil, strings.TrimSpace(stderr.String())
}

func (p *Plugin) Check(path string) (*CheckResult, error) {
	out, err := p.run(false, "check", path)
	if err != nil {
		return nil, err
	}
	var res CheckResult
	if err := json.Unmarshal(out, &res); err != nil {
		return nil, fmt.Errorf("plugin %q check returned invalid JSON: %w", p.Command, err)
	}
	return &res, nil
}

// Vary applies a change set to a copy of a project (e.g. other dependency
// pins or interpreter version) and relocks it; what the keys mean is the
// plugin's business. Optional verb: plugins without it can't make variants.
func (p *Plugin) Vary(path string, change []byte) error {
	_, err := p.run(true, "vary", path, "--set", string(change))
	return err
}

// DryRun returns the spec the plugin would write, without writing anything.
func (p *Plugin) DryRun(path string) ([]byte, error) {
	return p.run(false, "compile", path, "--dry-run")
}

// Compile writes the spec and flake. The plugin's progress output goes to stderr.
func (p *Plugin) Compile(path string) (*CompileResult, error) {
	out, err := p.run(true, "compile", path)
	if err != nil {
		return nil, err
	}
	var res CompileResult
	if err := json.Unmarshal(out, &res); err != nil {
		return nil, fmt.Errorf("plugin %q compile returned invalid JSON: %w", p.Command, err)
	}
	return &res, nil
}

// Select picks the plugin for a project.
//
//   - explicit (--plugin NAME) wins, but the plugin must still claim the project;
//   - otherwise the plugins that claim the project (detect) are candidates;
//   - pinned (the plugin recorded in an existing spec) breaks ties;
//   - several candidates without a pin is an error, never a guess.
func Select(plugins []*Plugin, path, explicit, pinned string) (*Plugin, error) {
	if len(plugins) == 0 {
		return nil, fmt.Errorf("no language plugins found: none in %s, no %s* on PATH; install the plugin for the project's language", EnvVar, PathPrefix)
	}
	var claimed []*Plugin
	var problems []string
	declined := map[*Plugin]string{}
	for _, p := range plugins {
		if err := p.LoadInfo(); err != nil {
			problems = append(problems, err.Error())
			continue
		}
		if ok, why := p.DetectWhy(path); ok {
			claimed = append(claimed, p)
		} else if why != "" {
			declined[p] = why
		}
	}
	names := func(ps []*Plugin) string {
		var n []string
		for _, p := range ps {
			n = append(n, p.Info.Name)
		}
		return strings.Join(n, ", ")
	}

	if explicit != "" {
		for _, p := range claimed {
			if p.Info.Name == explicit {
				return p, nil
			}
		}
		return nil, fmt.Errorf("plugin %q does not handle %s (plugins that do: [%s])", explicit, path, names(claimed))
	}
	if len(claimed) == 0 {
		msg := fmt.Sprintf("no language plugin handles %s; initialize it with its plugin first", path)
		for _, p := range plugins {
			if p.Info.Name != "" {
				hint := p.Info.Init
				if hint == "" {
					hint = "see its documentation"
				}
				msg += fmt.Sprintf("\n  %s (%s): %s", p.Info.Name, p.Info.Language, hint)
				if why := declined[p]; why != "" {
					msg += fmt.Sprintf("\n    it declined: %s", why)
				}
			}
		}
		if len(problems) > 0 {
			msg += "\n  " + strings.Join(problems, "\n  ")
		}
		return nil, fmt.Errorf("%s", msg)
	}
	if pinned != "" {
		for _, p := range claimed {
			if p.Info.Name == pinned {
				return p, nil
			}
		}
		return nil, fmt.Errorf("the existing spec was written by plugin %q, but only [%s] handle %s; pass --plugin to switch", pinned, names(claimed), path)
	}
	if len(claimed) > 1 {
		return nil, fmt.Errorf("several plugins handle %s: [%s]; pass --plugin NAME", path, names(claimed))
	}
	return claimed[0], nil
}
