package cli

// `reproflow variant`: a copy of a compiled project with a change set applied
// by its language plugin (e.g. other dependency pins, another interpreter
// version), relocked and compiled. Experiments (reprobench) vary projects this
// way without knowing their language: the core copies what the spec says
// belongs to the project, the plugin interprets the change set.

import (
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"strings"

	"reproflow/internal/spec"
)

// variantMarker marks a directory as a variant reproflow wrote (and may replace).
const variantMarker = ".reproflow-variant.json"

// Derived files a variant starts from (flake.lock keeps the project's pinned
// Nix inputs); compile rewrites them.
var variantDerivedFiles = []string{spec.FileName, "flake.nix", "flake.lock"}

func cmdVariant(opts GlobalOptions, flakeRef string, args []string) error {
	flags, err := parseProjectFlags("variant", args, "out", "set", "force", "plugin")
	if err != nil {
		return err
	}
	if flags.out == "out" || flags.set == "" { // "out": parseProjectFlags' default for sail
		return fmt.Errorf("variant: needs --out DIR and --set JSON (the change set the language plugin applies)")
	}
	var change map[string]any
	if err := json.Unmarshal([]byte(flags.set), &change); err != nil {
		return fmt.Errorf("variant: --set must be a JSON object: %w", err)
	}
	src, err := projectDir(flakeRef)
	if err != nil {
		return err
	}
	out, err := filepath.Abs(flags.out)
	if err != nil {
		return err
	}
	if err := makeVariant(src, out, change); err != nil {
		return err
	}
	p, err := selectPlugin(out, flags.plugin)
	if err != nil {
		return err
	}
	fmt.Printf("== vary (plugin %s)\n", p.Info.Name)
	if err := p.Vary(out, []byte(flags.set)); err != nil {
		return fmt.Errorf("%w\n  (making variants needs the plugin's optional `vary` verb)", err)
	}
	fmt.Println()
	_, err = compileProject(opts, out, flags)
	return err
}

// makeVariant copies the project's source boundary and derived files to out.
func makeVariant(src, out string, change map[string]any) error {
	s, err := spec.Load(src)
	if err != nil {
		return fmt.Errorf("variant: %s has no readable %s (%v); compile it first", src, spec.FileName, err)
	}
	if entries, err := os.ReadDir(out); err == nil && len(entries) > 0 {
		if _, err := os.Stat(filepath.Join(out, variantMarker)); err != nil {
			return fmt.Errorf("variant: %s exists and is not a variant reproflow made; choose an empty or new directory", out)
		}
		if err := os.RemoveAll(out); err != nil {
			return err
		}
	}
	files := append(append([]string{}, s.Source.BoundaryFiles...), variantDerivedFiles...)
	seen := map[string]bool{}
	for _, rel := range files {
		if seen[rel] {
			continue
		}
		seen[rel] = true
		if filepath.IsAbs(rel) || strings.HasPrefix(filepath.Clean(rel), "..") {
			return fmt.Errorf("variant: spec lists %q outside the project", rel)
		}
		data, err := os.ReadFile(filepath.Join(src, rel))
		if err != nil {
			if os.IsNotExist(err) && !contains(s.Source.BoundaryFiles, rel) {
				continue // a derived file not written yet
			}
			return fmt.Errorf("variant: %w", err)
		}
		info, _ := os.Stat(filepath.Join(src, rel))
		dst := filepath.Join(out, rel)
		if err := os.MkdirAll(filepath.Dir(dst), 0o755); err != nil {
			return err
		}
		if err := os.WriteFile(dst, data, info.Mode().Perm()); err != nil {
			return err
		}
	}
	marker, _ := json.MarshalIndent(map[string]any{"source": src, "set": change, "plugin": s.Plugin.Name}, "", "  ")
	return os.WriteFile(filepath.Join(out, variantMarker), append(marker, '\n'), 0o644)
}

func contains(list []string, s string) bool {
	for _, x := range list {
		if x == s {
			return true
		}
	}
	return false
}
