package cli

import (
	"strings"
	"testing"

	"reproflow/internal/spec"
)

func parmaSpec() *spec.Spec {
	return &spec.Spec{
		Project:     spec.Project{Name: "parma-toy"},
		DefaultNode: "train",
		Container:   spec.Container{Workdir: "/work", Entrypoints: map[string]string{"train": "/bin/train", "evaluate": "/bin/evaluate"}},
		Artifacts: map[string]spec.Artifact{
			"model":   {Kind: "file", Format: "json"},
			"metrics": {Kind: "file", Format: "json"},
			"report":  {Kind: "dir"},
			"log":     {Kind: "file"},
		},
		Nodes: map[string]spec.Node{
			"train": {
				Seed:    &spec.SeedBinding{Env: "RF_SEED"},
				Options: &spec.NodeOptions{Env: []string{"EPOCHS"}},
				Outputs: []string{"model", "report", "log"},
				Bindings: map[string]spec.IOBinding{
					"model":  {Path: "/data/out/model.json"},
					"report": {Path: "out/report"},
					"log":    {Env: "DATA_DIR", File: "out/log.txt", Default: "/data"},
				},
			},
			"evaluate": {
				Inputs:   []string{"model"},
				Outputs:  []string{"metrics"},
				Bindings: map[string]spec.IOBinding{"model": {Path: "/data/in/model.json"}, "metrics": {Arg: "--out"}},
			},
		},
	}
}

func TestParmaNodeForAlignedNode(t *testing.T) {
	n, problems, _ := parmaNodeFor(parmaSpec(), "train", parmaImage{Name: "parma_toy", Version: "1"}, false)
	if len(problems) > 0 {
		t.Fatalf("unexpected problems: %v", problems)
	}
	if n.Name != "parma_toy_train" {
		t.Errorf("name %q", n.Name)
	}
	if c := n.Input["seed"]; c.Type != "environment_var" || c.EnvVar != "RF_SEED" || c.Format != "str" {
		t.Errorf("seed channel %+v", c)
	}
	if c := n.Input["epochs"]; c.EnvVar != "EPOCHS" {
		t.Errorf("option channel %+v", c)
	}
	if c := n.Output["model"]; c.Type != "file" || c.Format != "json" || c.Path != "/data/out/model.json" {
		t.Errorf("model channel %+v", c)
	}
	if c := n.Output["log"]; c.Path != "/data/out/log.txt" {
		t.Errorf("env binding with a default maps to its default path: %+v", c)
	}
	if c := n.Output["report"]; c.Type != "directory" || c.Path != "/work/out/report" {
		t.Errorf("relative path resolves against the workdir: %+v", c)
	}
}

func TestParmaNodeForReportsMisalignment(t *testing.T) {
	_, problems, _ := parmaNodeFor(parmaSpec(), "evaluate", parmaImage{Name: "x", Version: "1"}, false)
	all := strings.Join(problems, "\n")
	for _, want := range []string{"not the image's default node", "is named by the argument --out, which has no default"} {
		if !strings.Contains(all, want) {
			t.Errorf("missing problem %q in:\n%s", want, all)
		}
	}
	n, problems, notes := parmaNodeFor(parmaSpec(), "evaluate", parmaImage{Name: "x", Version: "1"}, true)
	if n.Entry != "/bin/evaluate" || len(notes) == 0 || strings.Contains(strings.Join(problems, "\n"), "default node") {
		t.Errorf("--with-entrypoint: entry %q notes %v problems %v", n.Entry, notes, problems)
	}
}

func TestParmaIdent(t *testing.T) {
	for in, want := range map[string]string{"parma-toy_train": "parma_toy_train", "9lives": "n_9lives", "a.b": "a_b"} {
		if got := parmaIdent(in); got != want {
			t.Errorf("parmaIdent(%q) = %q, want %q", in, got, want)
		}
	}
}

func TestParmaNodeForSingleNodeProjectWithPinnedInput(t *testing.T) {
	s := &spec.Spec{
		Project:     spec.Project{Name: "hf-text-classifier"},
		DefaultNode: "run",
		Artifacts: map[string]spec.Artifact{
			"model":       {Kind: "dir", Source: &spec.ArtifactSource{Type: "hf", Ref: "hf:org/name@abc1234"}},
			"data":        {Kind: "file", Format: "parquet"},
			"predictions": {Kind: "file", Format: "parquet"},
		},
		Nodes: map[string]spec.Node{"run": {
			Inputs:  []string{"model", "data"},
			Outputs: []string{"predictions"},
			Bindings: map[string]spec.IOBinding{
				"data":        {Env: "DATA", Default: "/data/in/eval.parquet"},
				"predictions": {Env: "PREDICTIONS", Default: "/data/out/predictions.parquet"},
			},
		}},
	}
	n, problems, notes := parmaNodeFor(s, "run", parmaImage{Name: "hf_text_classifier", Version: "1"}, false)
	if len(problems) > 0 {
		t.Fatalf("a pinned input is part of the image, not a problem: %v", problems)
	}
	if n.Name != "hf_text_classifier" {
		t.Errorf("single-node project: name %q, want the project name alone", n.Name)
	}
	if _, ok := n.Input["model"]; ok || len(n.Input) != 1 || n.Input["data"].Path != "/data/in/eval.parquet" {
		t.Errorf("inputs %+v: the pinned model is no channel, data is", n.Input)
	}
	if !strings.Contains(strings.Join(notes, "\n"), "pinned (hf:org/name@abc1234)") {
		t.Errorf("notes %v", notes)
	}
}
