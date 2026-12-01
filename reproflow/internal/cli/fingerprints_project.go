package cli

// Fingerprints that need the project's pinned tools.
//
// "sqlite": a database's content, not its bytes. SQLite files
// differ byte for byte for the same content (page layout, free lists, change
// counters), and tables often hold volatile columns (timestamps). It hashes
// the schema and every table's rows, sorted, without the columns the artifact
// declares in `ignore` ("table.column"). sqlite3 comes from the project's own
// pinned nixpkgs, so the output format can't change under the fingerprint.
//
// "probe": the project's own function says what identifies the content (for
// formats whose bytes don't, e.g. a vector index: its answers to fixed
// queries). It runs as an app of the project's flake, in the node's
// environment; its output (canonical JSON) is hashed.

import (
	"crypto/sha256"
	"encoding/hex"
	"fmt"
	"os/exec"
	"strings"
	"sync"

	"reproflow/internal/artifacts"
	"reproflow/internal/nix"
	"reproflow/internal/spec"
)

var (
	sqliteOnce sync.Once
	sqliteBin  string
	sqliteErr  error
)

// registerProjectFingerprints enables the fingerprints that need the project's
// pinned tools (here: sqlite3 from its nixpkgs input).
func registerProjectFingerprints(projectDir string) {
	artifacts.External["sqlite"] = func(path string, a spec.Artifact) (string, error) {
		sqliteOnce.Do(func() {
			var out string
			out, sqliteErr = nix.RunCapture(nix.ModeNix, "build", "--no-link", "--print-out-paths",
				"--inputs-from", projectDir, "nixpkgs#sqlite.bin")
			sqliteBin = strings.TrimSpace(out) + "/bin/sqlite3"
		})
		if sqliteErr != nil {
			return "", fmt.Errorf("sqlite3 from the project's nixpkgs: %w", sqliteErr)
		}
		return sqliteContent(sqliteBin, path, a.Ignore)
	}
	artifacts.External["probe"] = func(path string, a spec.Artifact) (string, error) {
		if a.Probe == nil {
			return "", fmt.Errorf("fingerprint probe without a probe app (recompile)")
		}
		// The probe runs in the node's environment, hermetic, and prints canonical JSON.
		cmd := nix.Command("run", projectDir+"#"+a.Probe.App, "--", path)
		cmd.Env = append(cmd.Environ(), "RF_ENV_MODE=repro", "RF_ENV=", "RF_ENV_PASS=", "RF_ENV_FILE=", "RF_RUNTIME_ENV=")
		out, err := cmd.Output()
		if ee, ok := err.(*exec.ExitError); ok {
			return "", fmt.Errorf("probe %s: %s", a.Probe.Run, lastLine(string(ee.Stderr)))
		}
		if err != nil {
			return "", fmt.Errorf("probe %s: %w", a.Probe.Run, err)
		}
		sum := sha256.Sum256(out)
		return "sha256:" + hex.EncodeToString(sum[:]), nil
	}
}

func lastLine(s string) string {
	lines := strings.Split(strings.TrimSpace(s), "\n")
	return lines[len(lines)-1]
}

func sqliteQuery(bin, db, sql string) (string, error) {
	out, err := exec.Command(bin, "-readonly", "-batch", "-noheader", "-list", db, sql).Output()
	if ee, ok := err.(*exec.ExitError); ok {
		return "", fmt.Errorf("sqlite3: %s", strings.TrimSpace(string(ee.Stderr)))
	}
	return string(out), err
}

func sqliteContent(bin, db string, ignore []string) (string, error) {
	skip := map[string]bool{}
	for _, c := range ignore {
		skip[c] = true
	}
	schema, err := sqliteQuery(bin, db, "SELECT type || ' ' || name || ': ' || coalesce(sql, '') FROM sqlite_schema "+
		"WHERE name NOT LIKE 'sqlite_%' ORDER BY type, name")
	if err != nil {
		return "", err
	}
	tables, err := sqliteQuery(bin, db, "SELECT name FROM sqlite_schema WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name")
	if err != nil {
		return "", err
	}
	h := sha256.New()
	fmt.Fprintf(h, "schema\n%s", schema)
	for _, table := range strings.Fields(tables) {
		cols, err := sqliteQuery(bin, db, fmt.Sprintf("SELECT name FROM pragma_table_info(%s) ORDER BY cid", sqlString(table)))
		if err != nil {
			return "", err
		}
		var exprs []string
		for _, c := range strings.Fields(cols) {
			if skip[table+"."+c] {
				continue
			}
			q := sqlIdent(c)
			exprs = append(exprs, fmt.Sprintf("CASE typeof(%s) WHEN 'blob' THEN 'x' || hex(%s) ELSE %s END", q, q, q))
		}
		fmt.Fprintf(h, "table %s (%d columns)\n", table, len(exprs))
		if len(exprs) == 0 {
			continue
		}
		// Rows as JSON arrays, sorted: the content, not the insertion order.
		rows, err := sqliteQuery(bin, db, fmt.Sprintf("SELECT json_array(%s) AS r FROM %s ORDER BY r",
			strings.Join(exprs, ", "), sqlIdent(table)))
		if err != nil {
			return "", err
		}
		h.Write([]byte(rows))
	}
	return "sha256:" + hex.EncodeToString(h.Sum(nil)), nil
}

func sqlString(s string) string { return "'" + strings.ReplaceAll(s, "'", "''") + "'" }
func sqlIdent(s string) string  { return `"` + strings.ReplaceAll(s, `"`, `""`) + `"` }
