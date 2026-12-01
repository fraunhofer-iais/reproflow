package cli

// Network recording for compiled nodes (see internal/netrec): the node's HTTP(S)
// traffic goes through a proxy reproflow starts for the run. A node declares
// `network = "record"` (or "audit"); without a declaration the proxy only
// observes (tunnels HTTPS, notes the hosts); `network = "off"` or `--net off`
// opts out. `--net MODE` overrides it. Replaying a
// runlog with a recording answers from it (`--net record-missing`: also lets
// new requests through and records them; `--net off`: live, unrecorded).

import (
	"crypto/sha256"
	"encoding/hex"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strings"

	"reproflow/internal/netrec"
	"reproflow/internal/runlog"
	"reproflow/internal/spec"
)

type netSession struct {
	mode, source, dir string
	proxy             *netrec.Proxy
	bundle            string
}

// netMode decides the run's network mode: --net, else a replayed run's
// recording, else the node's declaration. "" is off.
func netMode(flag string, node spec.Node, replayed *runlog.Network) (mode, source string, err error) {
	if flag == "off" {
		return "", "", nil
	}
	if replayed != nil && replayed.Recording != "" {
		if _, err := os.Stat(replayed.Recording); err == nil {
			source = replayed.Recording
		}
	}
	switch {
	case flag != "":
		mode = flag
	case source != "":
		mode = netrec.Replay
	case node.Network != nil && node.Network.Mode == "off":
		mode = "" // the node opted out of observing
	case node.Network != nil:
		mode = node.Network.Mode
	default:
		// Nothing declared: observe (note the hosts, change nothing), so a run that depends
		// on the network says so. `network = "off"` or `--net off` opts out.
		mode = netrec.Observe
	}
	if (mode == netrec.Replay || mode == netrec.RecordMissing) && source == "" {
		if replayed != nil && replayed.Recording != "" {
			return "", "", fmt.Errorf("--net %s: the replayed run's recording %s is gone", mode, replayed.Recording)
		}
		return "", "", fmt.Errorf("--net %s answers from a recorded run: reproflow run RUNLOG --net %s", mode, mode)
	}
	return mode, source, nil
}

// startNet starts the proxy. dir: where this run's recording goes (next to its
// runlog). caBundle: the node's CA bundle, extended by the proxy's authority.
// Returns the env the node gets (through its env channel).
func startNet(mode, source, dir, caBundle string) (*netSession, map[string]string, error) {
	s := &netSession{mode: mode, source: source, dir: dir}
	var src, out *netrec.Recording
	var err error
	if source != "" {
		if src, err = netrec.Load(source); err != nil {
			return nil, nil, fmt.Errorf("recording %s: %w", source, err)
		}
	}
	switch mode {
	case netrec.Record:
		out = netrec.NewRecording(dir)
	case netrec.RecordMissing:
		// The new recording starts as a copy of the replayed one and grows.
		if b, err := exec.Command("cp", "-r", source, dir).CombinedOutput(); err != nil {
			return nil, nil, fmt.Errorf("copying recording %s: %v %s", source, err, b)
		}
		if out, err = netrec.Load(dir); err != nil {
			return nil, nil, err
		}
	}
	if s.proxy, err = netrec.New(mode, src, out); err != nil {
		return nil, nil, err
	}
	if mode == netrec.Observe { // no certificate of ours: HTTPS is tunnelled as it is
		proxyURL, err := s.proxy.Start()
		if err != nil {
			return nil, nil, err
		}
		local := "localhost,127.0.0.1,::1"
		return s, map[string]string{"HTTPS_PROXY": proxyURL, "HTTP_PROXY": proxyURL, "https_proxy": proxyURL,
			"http_proxy": proxyURL, "NO_PROXY": local, "no_proxy": local}, nil
	}
	base, _ := os.ReadFile(caBundle) // the node's pinned CAs: for clients that bypass the proxy
	f, err := os.CreateTemp("", "reproflow-net-ca-*.pem")
	if err != nil {
		return nil, nil, err
	}
	_, _ = f.Write(append(append(base, '\n'), s.proxy.CAPEM...))
	_ = f.Close()
	s.bundle = f.Name()
	proxyURL, err := s.proxy.Start()
	if err != nil {
		return nil, nil, err
	}
	env := map[string]string{
		"HTTPS_PROXY": proxyURL, "HTTP_PROXY": proxyURL, "https_proxy": proxyURL, "http_proxy": proxyURL,
		"ALL_PROXY": proxyURL, "NO_PROXY": "", "no_proxy": "",
		"SSL_CERT_FILE": s.bundle, "REQUESTS_CA_BUNDLE": s.bundle, "CURL_CA_BUNDLE": s.bundle, "NODE_EXTRA_CA_CERTS": s.bundle,
	}
	what := "recording into " + dir
	switch mode {
	case netrec.Audit:
		what = "noting what is contacted"
	case netrec.Replay:
		what = "answering from " + source + ", nothing goes out"
	case netrec.RecordMissing:
		what = "answering from " + source + ", recording what it lacks into " + dir
	}
	logf("Network: %s (%s)", mode, what)
	return s, env, nil
}

// stop ends the session and returns the runlog's network section and warnings.
func (s *netSession) stop() (*runlog.Network, []string) {
	defer os.Remove(s.bundle)
	sum, err := s.proxy.Stop()
	rec := &runlog.Network{Mode: s.mode, Source: s.source, Summary: sum}
	var warnings []string
	if err != nil {
		warnings = append(warnings, "network recording incomplete: "+err.Error())
	}
	if s.proxy.Out != nil {
		fp, err := s.proxy.Out.Save()
		if err != nil {
			warnings = append(warnings, "network recording not saved: "+err.Error())
		} else {
			rec.Recording, rec.Fingerprint = s.dir, fp
		}
	} else if s.source != "" {
		rec.Fingerprint = recordingFingerprint(s.source)
	}
	for _, m := range sum.Misses {
		warnings = append(warnings, "replay: no recorded response for "+m)
	}
	if s.mode == netrec.Observe {
		if len(sum.Hosts) > 0 {
			warnings = append(warnings, "the run contacted "+strings.Join(sum.Hosts, ", ")+", which the node doesn't "+
				"declare (undeclared network access): its results may depend on what these hosts answered. "+
				`Declare network = "record" to record the traffic (replays answer from it), pin downloads as artifacts, `+
				`or network = "off" to stop observing`)
		}
		return rec, warnings
	}
	msg := fmt.Sprintf("Network: %d requests", sum.Requests)
	if len(sum.Hosts) > 0 {
		msg += " to " + strings.Join(sum.Hosts, ", ")
	}
	if sum.Recorded > 0 {
		msg += fmt.Sprintf(", %d recorded", sum.Recorded)
	}
	if sum.Replayed > 0 {
		msg += fmt.Sprintf(", %d replayed", sum.Replayed)
	}
	if len(sum.Models) > 0 {
		msg += " (models: " + strings.Join(sum.Models, ", ") + ")"
	}
	logf("%s", msg)
	return rec, warnings
}

// recordingFingerprint is the sha256 of a recording's index (as Save computes it).
func recordingFingerprint(dir string) string {
	data, err := os.ReadFile(filepath.Join(dir, "index.jsonl"))
	if err != nil {
		return ""
	}
	sum := sha256.Sum256(data)
	return "sha256:" + hex.EncodeToString(sum[:])
}
