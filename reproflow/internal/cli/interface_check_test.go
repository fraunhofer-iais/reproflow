package cli

import (
	"strings"
	"testing"

	"reproflow/internal/spec"
)

func trainInterface(mode string) *spec.NodeInterface {
	return &spec.NodeInterface{Mode: mode,
		Args: []spec.InterfaceParam{
			{Name: "seed", Flag: "--seed", Type: "int", Role: "seed"},
			{Name: "epochs", Flag: "--epochs", Type: "int", Default: float64(200)},
			{Name: "verbose", Flag: "--verbose", Type: "bool"},
			{Name: "out_dir", Flag: "--out-dir", Type: "dir", Required: true},
		},
		Env: []spec.InterfaceParam{{Name: "OPENAI_API_KEY", Type: "str", Role: "secret"}},
	}
}

func noEnv(string) (string, bool) { return "", false }

func TestClosedInterfaceAcceptsADeclaredCall(t *testing.T) {
	env := func(k string) (string, bool) { return "sk-x", k == "OPENAI_API_KEY" }
	params, err := checkCall("train", trainInterface("closed"), []string{"--seed", "3", "--verbose", "--out-dir=out/t3"}, env)
	if err != nil {
		t.Fatal(err)
	}
	got := map[string]string{}
	for _, p := range params {
		got[p.Name] = p.Value + "/" + p.Source
		if p.Name == "OPENAI_API_KEY" && (!p.Masked || p.Value != "") {
			t.Errorf("secret recorded: %+v", p)
		}
	}
	for name, want := range map[string]string{"seed": "3/argument", "epochs": "200/default", "verbose": "true/argument", "out_dir": "out/t3/argument"} {
		if got[name] != want {
			t.Errorf("%s: got %s, want %s", name, got[name], want)
		}
	}
}

func TestClosedInterfaceRefusesWhatItDoesNotDeclare(t *testing.T) {
	_, err := checkCall("train", trainInterface("closed"), []string{"--epochs", "many", "--lr", "0.1"}, noEnv)
	if err == nil {
		t.Fatal("want an error")
	}
	for _, want := range []string{"--epochs many: not an int", "missing required --out-dir", "undeclared: --lr 0.1"} {
		if !strings.Contains(err.Error(), want) {
			t.Errorf("%q not in %v", want, err)
		}
	}
}

func TestOpenInterfaceRecordsExtraArguments(t *testing.T) {
	params, err := checkCall("train", trainInterface("open"), []string{"--out-dir", "o", "--lr", "0.1"}, noEnv)
	if err != nil {
		t.Fatal(err)
	}
	last := params[len(params)-1]
	if last.Name != "(extra)" || last.Value != "--lr 0.1" {
		t.Errorf("got %+v", last)
	}
	if params, err := checkCall("x", nil, []string{"anything"}, noEnv); err != nil || params != nil {
		t.Error("no interface: nothing to check")
	}
}
