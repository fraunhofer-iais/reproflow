package cli

import (
	"os"
	"path/filepath"
	"testing"

	"reproflow/internal/spec"
)

func TestContainerPathsMirrorTheProject(t *testing.T) {
	m, err := newContainerMounts("/proj", "/work", "out")
	if err != nil {
		t.Fatal(err)
	}
	for ctr, host := range map[string]string{
		"/work/out/s3/model.npy": "/proj/out/s3/model.npy", // the output directory
		"/work/data/train.csv":   "/proj/data/train.csv",   // the workdir stands for the project
		"/datasets/x.csv":        "/datasets/x.csv",        // elsewhere: the same path
	} {
		if got, _ := m.hostPath(ctr); got != host {
			t.Errorf("hostPath(%s) = %s, want %s", ctr, got, host)
		}
		if got := m.containerPath(host); got != ctr {
			t.Errorf("containerPath(%s) = %s, want %s", host, got, ctr)
		}
	}
}

func TestOutFlagTakesAContainerPath(t *testing.T) {
	m, err := newContainerMounts("/proj", "/work", "/scratch/run1:/results")
	if err != nil {
		t.Fatal(err)
	}
	if m.out.Host != "/scratch/run1" || m.out.Container != "/results" {
		t.Fatalf("got %+v", m.out)
	}
	if got, _ := m.hostPath("/results/a.json"); got != "/scratch/run1/a.json" {
		t.Errorf("got %s", got)
	}
	if _, err := newContainerMounts("/proj", "/work", "x:/work"); err == nil {
		t.Error("an out mount on the workdir itself must be refused")
	}
}

func TestDeclaredArtifactsOutsideOutAreMounted(t *testing.T) {
	proj := t.TempDir()
	if err := os.MkdirAll(filepath.Join(proj, "data"), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(proj, "data", "train.csv"), []byte("x\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	m, _ := newContainerMounts(proj, "/work", "out")
	plans := []*artifactPlan{
		{name: "train", role: "input", art: spec.Artifact{}, path: filepath.Join(proj, "data", "train.csv")},
		{name: "db", role: "state", path: filepath.Join(proj, "state", "notes.db")},
		{name: "model", role: "output", path: filepath.Join(proj, "out", "model.npy")},   // in the out mount
		{name: "gone", role: "input", path: filepath.Join(proj, "data", "missing.csv")},  // missing: not mounted
		{name: "same", role: "output", path: filepath.Join(proj, "state", "other.json")}, // under state/ already
	}
	if err := m.addArtifacts(plans); err != nil {
		t.Fatal(err)
	}
	if len(m.artifacts) != 2 {
		t.Fatalf("want 2 mounts, got %+v", m.artifacts)
	}
	for _, a := range m.artifacts {
		switch a.Role {
		case "input:train":
			if !a.ReadOnly || a.Container != "/work/data/train.csv" {
				t.Errorf("input mount %+v", a)
			}
		case "state:db":
			if a.ReadOnly || a.Container != "/work/state" {
				t.Errorf("state mount %+v", a)
			}
			if _, err := os.Stat(filepath.Join(proj, "state")); err != nil {
				t.Error("the state's directory is created on the host")
			}
		default:
			t.Errorf("unexpected mount %+v", a)
		}
	}
}

func TestLostWritesFromDockerDiff(t *testing.T) {
	diff := "C /work\nA /work/chroma\nA /work/chroma/index.bin\nA /work/chroma/meta.json\nC /tmp\nA /tmp/scratch\n" +
		"C /root\nC /root/.bashrc\nD /etc/motd\nA /work/out\nA /rf-cache\n"
	got := lostWrites(diff, []string{"/work/out", "/rf-cache"})
	want := []string{"/root/.bashrc (changed, 1 files)", "/work/chroma (new, 2 files)"}
	if len(got) != len(want) || got[0] != want[0] || got[1] != want[1] {
		t.Fatalf("got %v, want %v", got, want)
	}
}

func TestReadWriteMountOutsideTheStartingDirectoryWarns(t *testing.T) {
	base, elsewhere := t.TempDir(), t.TempDir()
	m, _ := newContainerMounts(base, "/work", "out")
	if err := m.addArtifacts([]*artifactPlan{{name: "log", role: "output", path: filepath.Join(elsewhere, "run", "log.json")}}); err != nil {
		t.Fatal(err)
	}
	if len(m.warnings) != 1 || len(m.artifacts) != 1 || m.artifacts[0].Container != filepath.Join(elsewhere, "run") {
		t.Fatalf("warnings %v, mounts %+v", m.warnings, m.artifacts)
	}
}
