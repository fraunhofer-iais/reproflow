package cli

import (
	"encoding/json"
	"strings"
	"testing"

	"reproflow/internal/spec"
)

func TestParmaExportReadsTheInterface(t *testing.T) {
	s := &spec.Spec{
		Project:     spec.Project{Name: "metrics"},
		DefaultNode: "run",
		Container:   spec.Container{Workdir: "/work"},
		Artifacts:   map[string]spec.Artifact{"predictions": {Kind: "file", Format: "parquet"}},
		Nodes: map[string]spec.Node{"run": {
			Inputs:   []string{"predictions"},
			Bindings: map[string]spec.IOBinding{"predictions": {Env: "PREDICTIONS", Default: "/data/in/predictions.parquet"}},
			Interface: &spec.NodeInterface{Mode: "closed",
				Env: []spec.InterfaceParam{
					{Name: "RF_SEED", Type: "int", Role: "seed"},
					{Name: "THRESHOLDS", Type: "str"},
					{Name: "PREDICTIONS", Type: "file", Reads: []spec.DataRef{{Artifact: "predictions"}}},
				},
				Args:    []spec.InterfaceParam{{Name: "bootstrap", Flag: "--bootstrap", Type: "int", Default: float64(1000)}},
				Streams: map[string]json.RawMessage{"stdout": json.RawMessage(`"log"`)},
			},
		}},
	}
	n, problems, notes := parmaNodeFor(s, "run", parmaImage{Name: "metrics", Version: "1"}, false)
	if len(problems) > 0 {
		t.Fatalf("problems: %v", problems)
	}
	if _, ok := n.Input["predictions_"]; ok || n.Input["predictions"].Path != "/data/in/predictions.parquet" {
		t.Errorf("file channel: %+v", n.Input)
	}
	if _, ok := n.Input["predictions"]; !ok || n.Input["seed"].EnvVar != "RF_SEED" || n.Input["thresholds"].EnvVar != "THRESHOLDS" {
		t.Errorf("value channels: %+v", n.Input)
	}
	// PREDICTIONS only locates a file (no value channel); --bootstrap is a value flag, passed as a
	// command-line parameter (PARMA-light 2.1)
	if len(n.Input) != 4 || n.Input["bootstrap"] != (parmaChannel{Type: "int", Format: "any", Param: "--bootstrap"}) {
		t.Errorf("channels: %+v", n.Input)
	}
	if len(notes) != 0 {
		t.Errorf("notes: %v", notes)
	}

	node := s.Nodes["run"]
	node.Interface.Args[0].Required = true
	node.Interface.Streams["stdout"] = json.RawMessage(`{"writes": "predictions"}`)
	s.Nodes["run"] = node
	_, problems, _ = parmaNodeFor(s, "run", parmaImage{Name: "metrics", Version: "1"}, false)
	if len(problems) != 1 || !strings.Contains(problems[0], "stdout carries an artifact") {
		t.Errorf("a data stream can't be exported (a required value flag can): %v", problems)
	}
}

func TestParmaExportFlagsForPARMALight21(t *testing.T) {
	s := &spec.Spec{
		Project:     spec.Project{Name: "clf"},
		DefaultNode: "train",
		Container:   spec.Container{Workdir: "/work"},
		Artifacts: map[string]spec.Artifact{
			"config": {Kind: "file", Format: "json"},
			"model":  {Kind: "file", Format: "npy"},
		},
		Nodes: map[string]spec.Node{"train": {
			Seed:    &spec.SeedBinding{Arg: "--seed"},
			Inputs:  []string{"config"},
			Outputs: []string{"model"},
			Bindings: map[string]spec.IOBinding{
				"config": {Arg: "--config", Default: "configs/train.json"},
				"model":  {Arg: "--out-dir", File: "model.npy", Default: "out"},
			},
			Interface: &spec.NodeInterface{Mode: "closed", Args: []spec.InterfaceParam{
				{Name: "seed", Flag: "--seed", Type: "int", Role: "seed"},
				{Name: "epochs", Flag: "--epochs", Type: "int", Required: true},
				{Name: "config", Flag: "--config", Type: "file", Reads: []spec.DataRef{{Artifact: "config"}}},
				{Name: "out_dir", Flag: "--out-dir", Type: "dir", Writes: []spec.DataRef{{Artifact: "model", File: "model.npy"}}},
			}},
		}},
	}
	n, problems, _ := parmaNodeFor(s, "train", parmaImage{Name: "clf", Version: "1"}, false)
	if len(problems) > 0 {
		t.Fatalf("problems: %v", problems)
	}
	want := map[string]parmaChannel{
		"seed":   {Type: "int", Format: "any", Param: "--seed"},
		"epochs": {Type: "int", Format: "any", Param: "--epochs"},
		"config": {Type: "file", Format: "json", Path: "/work/configs/train.json"},
	}
	for k, w := range want {
		if n.Input[k] != w {
			t.Errorf("input %s: got %+v, want %+v", k, n.Input[k], w)
		}
	}
	if n.Output["model"] != (parmaChannel{Type: "file", Format: "any", Path: "/work/out/model.npy"}) {
		t.Errorf("output model: %+v", n.Output["model"])
	}
}
