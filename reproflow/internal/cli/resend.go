package cli

// `reproflow resend RUNLOG`: send a client run's recorded service requests
// again and compare the answers with the recording (docs/service_nodes.md).
// It measures a service's determinism without its client, and checks a
// recording against a service rebuilt from the published project.
// Fields the service declares volatile (identity document: volatile_fields)
// and those given with --ignore are left out of the comparison.

import (
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"os"
	"strings"
	"time"

	"reproflow/internal/netrec"
	"reproflow/internal/runlog"
	"reproflow/internal/service"
)

type resendResult struct {
	Service          string   `json:"service"`
	Endpoint         string   `json:"endpoint"`
	RecordedIdentity string   `json:"recorded_identity,omitempty"`
	CurrentIdentity  string   `json:"current_identity,omitempty"`
	Ignored          []string `json:"ignored_fields,omitempty"`
	Requests         int      `json:"requests"`
	Same             int      `json:"same"`
	Different        []string `json:"different,omitempty"`
	Failed           []string `json:"failed,omitempty"`
	// Per request (in recorded order): sha256 of the normalized answer.
	Answers []string `json:"answers"`
}

func cmdResend(target string, args []string) error {
	var only, to, reportOut string
	var ignore []string
	headers := http.Header{}
	noIdentity := false
	for i := 0; i < len(args); i++ {
		next := func() (string, error) {
			if i+1 >= len(args) {
				return "", fmt.Errorf("%s requires a value", args[i])
			}
			i++
			return args[i], nil
		}
		var err error
		switch args[i] {
		case "--service":
			only, err = next()
		case "--to":
			to, err = next()
		case "--ignore":
			var v string
			v, err = next()
			for _, f := range strings.Split(v, ",") {
				if f = strings.TrimSpace(f); f != "" {
					ignore = append(ignore, f)
				}
			}
		case "--header":
			var v string
			if v, err = next(); err == nil {
				k, val, ok := strings.Cut(v, ":")
				if !ok {
					return fmt.Errorf("--header needs 'Name: value'")
				}
				headers.Add(strings.TrimSpace(k), strings.TrimSpace(val))
			}
		case "--no-service-identity":
			noIdentity = true
		case "--report":
			reportOut, err = next()
		default:
			return fmt.Errorf("resend: unknown option %s", args[i])
		}
		if err != nil {
			return err
		}
	}
	if !isRunLogPath(target) {
		return fmt.Errorf("resend: give a runlog of a client run (reproflow resend RUNLOG)")
	}
	log, err := runlog.ReadRunLog(target)
	if err != nil {
		return err
	}
	var results []resendResult
	differs := false
	for _, name := range sortedServiceNames(log.Services) {
		if only != "" && name != only {
			continue
		}
		use := log.Services[name]
		if use.Traffic == nil || use.Traffic.Recording == "" {
			if only != "" {
				return fmt.Errorf("resend: service %s has no recording in this runlog (%s)", name, use.RecordingOff)
			}
			continue
		}
		r, err := resendService(name, use, to, ignore, headers, noIdentity)
		if err != nil {
			return fmt.Errorf("service %s: %w", name, err)
		}
		results = append(results, r)
		differs = differs || len(r.Different) > 0 || len(r.Failed) > 0
	}
	if len(results) == 0 {
		return fmt.Errorf("resend: the runlog has no recorded service traffic")
	}
	if reportOut != "" {
		data, _ := json.MarshalIndent(results, "", "  ")
		if err := os.WriteFile(reportOut, append(data, '\n'), 0o644); err != nil {
			return err
		}
	}
	if differs {
		return fmt.Errorf("resend: answers differ from the recording")
	}
	return nil
}

func sortedServiceNames(m map[string]*runlog.ServiceUse) []string {
	set := map[string]bool{}
	for k := range m {
		set[k] = true
	}
	return sortedSet(set)
}

func resendService(name string, use *runlog.ServiceUse, to string, ignore []string, headers http.Header, noIdentity bool) (resendResult, error) {
	endpoint := to
	if endpoint == "" {
		endpoint = use.Endpoint
	}
	if endpoint == "" {
		return resendResult{}, fmt.Errorf("no endpoint recorded; pass --to URL")
	}
	rec, err := netrec.Load(use.Traffic.Recording)
	if err != nil {
		return resendResult{}, err
	}
	r := resendResult{Service: name, Endpoint: endpoint, RecordedIdentity: use.Identity}
	volatile := append([]string{}, ignore...)
	if use.Document != nil {
		volatile = append(volatile, use.Document.What.VolatileFields...)
	}
	r.Ignored = volatile
	if !noIdentity {
		doc, err := fetchIdentity(endpoint)
		if err != nil {
			return r, err
		}
		r.CurrentIdentity = doc.Identity
		same := "the same identity as recorded"
		if use.Identity == "" {
			same = "the recording has no identity"
		} else if doc.Identity != use.Identity {
			same = "a DIFFERENT identity than recorded (" + use.Identity + ")"
		}
		logf("Resend %s to %s: identity %s, %s", name, endpoint, doc.Identity, same)
	}
	base, _ := url.Parse(endpoint)
	client := &http.Client{Timeout: 30 * time.Minute}
	for _, e := range rec.Entries {
		r.Requests++
		what := fmt.Sprintf("%s %s #%d", e.Method, strings.TrimPrefix(e.URL, netrec.ServiceScheme+"://"+name), e.Seq+1)
		recorded, err := rec.Blob(e.Body)
		if err != nil {
			r.Failed = append(r.Failed, what+": recorded answer missing")
			r.Answers = append(r.Answers, "")
			continue
		}
		answer, status, err := resendOne(client, base, e, rec, headers)
		if err != nil {
			r.Failed = append(r.Failed, what+": "+err.Error())
			r.Answers = append(r.Answers, "")
			continue
		}
		got := service.Normalize(answer, volatile)
		sum := sha256.Sum256(got)
		r.Answers = append(r.Answers, hex.EncodeToString(sum[:]))
		if status == e.Status && bytes.Equal(got, service.Normalize(recorded, volatile)) {
			r.Same++
			continue
		}
		r.Different = append(r.Different, fmt.Sprintf("%s: %s", what, firstDifference(service.Normalize(recorded, volatile), got, e.Status, status)))
	}
	logf("Resend %s: %d of %d answers the same as recorded", name, r.Same, r.Requests)
	for _, d := range r.Different {
		logf("  different: %s", d)
	}
	for _, f := range r.Failed {
		logf("  failed: %s", f)
	}
	return r, nil
}

func resendOne(client *http.Client, base *url.URL, e netrec.Entry, rec *netrec.Recording, headers http.Header) ([]byte, int, error) {
	key, err := url.Parse(e.URL)
	if err != nil {
		return nil, 0, err
	}
	u := *base
	u.Path = strings.TrimSuffix(base.Path, "/") + key.Path
	u.RawQuery = key.RawQuery
	var body []byte
	if e.RequestBody != "" {
		if body, err = rec.Blob(e.RequestBody); err != nil {
			return nil, 0, fmt.Errorf("recorded request body missing")
		}
	}
	req, err := http.NewRequest(e.Method, u.String(), bytes.NewReader(body))
	if err != nil {
		return nil, 0, err
	}
	for k, v := range headers {
		req.Header[k] = v
	}
	if len(body) > 0 && req.Header.Get("Content-Type") == "" && json.Valid(body) {
		req.Header.Set("Content-Type", "application/json")
	}
	resp, err := client.Do(req)
	if err != nil {
		return nil, 0, err
	}
	defer resp.Body.Close()
	data, err := io.ReadAll(resp.Body)
	return data, resp.StatusCode, err
}

// firstDifference describes where two normalized answers part.
func firstDifference(want, got []byte, wantStatus, gotStatus int) string {
	if wantStatus != gotStatus {
		return fmt.Sprintf("HTTP %d, recorded %d", gotStatus, wantStatus)
	}
	i := 0
	for i < len(want) && i < len(got) && want[i] == got[i] {
		i++
	}
	clip := func(b []byte) string {
		end := i + 60
		if end > len(b) {
			end = len(b)
		}
		start := i - 20
		if start < 0 {
			start = 0
		}
		return string(b[start:end])
	}
	return fmt.Sprintf("from byte %d: recorded …%s… now …%s…", i, clip(want), clip(got))
}
