package cli

// A call checked against the node's interface (docs/node_interface.md): every
// flag declared, required ones given, values of the declared type. A closed
// interface refuses a call that doesn't match; an open one records the extra
// arguments. Either way the runlog gets every parameter's value.

import (
	"fmt"
	"strconv"
	"strings"

	"reproflow/internal/runlog"
	"reproflow/internal/spec"
)

// checkCall returns the parameters of a call (for the runlog), or an error if
// a closed interface refuses it. env: the node's environment as it will see it.
func checkCall(node string, iface *spec.NodeInterface, args []string, env func(string) (string, bool)) ([]runlog.Parameter, error) {
	if iface == nil {
		return nil, nil
	}
	byFlag := map[string]spec.InterfaceParam{}
	for _, p := range iface.Args {
		if p.Flag != "" {
			byFlag[p.Flag] = p
		}
	}
	given := map[string]string{}
	var problems, extra []string
	for i := 0; i < len(args); i++ {
		a := args[i]
		if a == "--" {
			extra = append(extra, args[i+1:]...)
			break
		}
		if !strings.HasPrefix(a, "-") || a == "-" {
			extra = append(extra, a)
			continue
		}
		flag, value, inline := strings.Cut(a, "=")
		p, ok := byFlag[flag]
		if !ok {
			extra = append(extra, a)
			continue
		}
		if !inline {
			if p.Type == "bool" {
				value = "true"
			} else if i+1 < len(args) {
				i++
				value = args[i]
			} else {
				problems = append(problems, flag+" needs a value")
				continue
			}
		}
		if err := checkType(p.Type, value); err != nil {
			problems = append(problems, fmt.Sprintf("%s %s: %v", flag, value, err))
		}
		given[p.Name] = value
	}
	var params []runlog.Parameter
	for _, p := range iface.Args {
		par := runlog.Parameter{Name: p.Name, Channel: "arg", Flag: p.Flag, Type: p.Type, Role: p.Role}
		if v, ok := given[p.Name]; ok {
			par.Value, par.Source = v, "argument"
		} else if p.Default != nil {
			par.Value, par.Source = fmt.Sprint(p.Default), "default"
		} else {
			par.Source = "unset"
			if p.Required {
				problems = append(problems, "missing required "+p.Flag)
			}
		}
		params = append(params, maskParam(par))
	}
	for _, p := range iface.Env {
		par := runlog.Parameter{Name: p.Name, Channel: "env", Type: p.Type, Role: p.Role}
		if v, ok := env(p.Name); ok {
			par.Value, par.Source = v, "environment"
			if err := checkType(p.Type, v); err != nil {
				problems = append(problems, fmt.Sprintf("%s=%s: %v", p.Name, v, err))
			}
		} else if p.Default != nil {
			par.Value, par.Source = fmt.Sprint(p.Default), "default"
		} else {
			par.Source = "unset"
			if p.Required {
				problems = append(problems, "missing required variable "+p.Name)
			}
		}
		params = append(params, maskParam(par))
	}
	if len(extra) > 0 {
		if iface.Mode == "closed" {
			problems = append(problems, "undeclared: "+strings.Join(extra, " "))
		} else {
			params = append(params, runlog.Parameter{Name: "(extra)", Channel: "arg", Value: strings.Join(extra, " "), Source: "argument"})
		}
	}
	if len(problems) > 0 {
		return params, fmt.Errorf("the call doesn't match node %s's interface (%s): %s. Declare what's missing "+
			"(`rfpy node arg %s FLAG`), or allow extra arguments (interface = \"open\")",
			node, iface.Mode, strings.Join(problems, "; "), node)
	}
	return params, nil
}

func checkType(t, v string) error {
	switch t {
	case "int":
		if _, err := strconv.ParseInt(v, 10, 64); err != nil {
			return fmt.Errorf("not an int")
		}
	case "float":
		if _, err := strconv.ParseFloat(v, 64); err != nil {
			return fmt.Errorf("not a float")
		}
	case "bool":
		if _, err := strconv.ParseBool(v); err != nil {
			return fmt.Errorf("not a bool")
		}
	}
	return nil
}

func maskParam(p runlog.Parameter) runlog.Parameter {
	if p.Role == "secret" && p.Value != "" {
		p.Value, p.Masked = "", true
	}
	return p
}
