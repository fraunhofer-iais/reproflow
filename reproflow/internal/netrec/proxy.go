package netrec

import (
	"bytes"
	"crypto/ecdsa"
	"crypto/elliptic"
	"crypto/rand"
	"crypto/tls"
	"crypto/x509"
	"crypto/x509/pkix"
	"encoding/pem"
	"fmt"
	"io"
	"math/big"
	"net"
	"net/http"
	"net/url"
	"strings"
	"sync"
	"time"
)

// Modes.
const (
	Audit = "audit" // pass everything through; record only what was contacted
	// Observe: the default for nodes that declare no network. HTTPS is tunnelled as it is (no
	// certificate of ours, nothing decrypted, nothing stored); the run only learns which hosts
	// the node contacted.
	Observe       = "observe"
	Record        = "record"         // pass through and record every request and response
	Replay        = "replay"         // answer from a recording; nothing goes out
	RecordMissing = "record-missing" // answer from a recording, record what it lacks
)

// Proxy is an HTTP(S) proxy that records or replays. HTTPS is intercepted with
// a certificate authority made for this proxy only; the node trusts it through
// its CA bundle (CAPEM), nothing else does.
type Proxy struct {
	Mode   string
	Source *Recording // replay / record-missing: where answers come from
	Out    *Recording // record / record-missing: what this run recorded
	// Upstream: how requests go out (tests set their own roots).
	Upstream *http.Transport

	caCert  *x509.Certificate
	caKey   *ecdsa.PrivateKey
	CAPEM   []byte
	ln      net.Listener
	srv     *http.Server
	mu      sync.Mutex
	leaves  map[string]*tls.Certificate
	seq     map[string]int
	hosts   map[string]bool
	models  map[string]bool
	summary Summary
	err     error
}

// New creates a proxy with a fresh certificate authority.
func New(mode string, source, out *Recording) (*Proxy, error) {
	switch mode {
	case Observe, Audit, Record, Replay, RecordMissing:
	default:
		return nil, fmt.Errorf("network mode %q: one of observe, audit, record, replay, record-missing", mode)
	}
	if (mode == Replay || mode == RecordMissing) && source == nil {
		return nil, fmt.Errorf("network mode %s needs a recording to answer from", mode)
	}
	key, err := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
	if err != nil {
		return nil, err
	}
	tmpl := &x509.Certificate{
		SerialNumber:          big.NewInt(time.Now().UnixNano()),
		Subject:               pkix.Name{CommonName: "reproflow network recorder (this run only)"},
		NotBefore:             time.Now().Add(-time.Hour),
		NotAfter:              time.Now().Add(7 * 24 * time.Hour),
		KeyUsage:              x509.KeyUsageCertSign | x509.KeyUsageDigitalSignature,
		BasicConstraintsValid: true,
		IsCA:                  true,
	}
	der, err := x509.CreateCertificate(rand.Reader, tmpl, tmpl, &key.PublicKey, key)
	if err != nil {
		return nil, err
	}
	cert, _ := x509.ParseCertificate(der)
	return &Proxy{
		Mode: mode, Source: source, Out: out,
		Upstream: &http.Transport{Proxy: http.ProxyFromEnvironment, ForceAttemptHTTP2: true},
		caCert:   cert, caKey: key,
		CAPEM:  pem.EncodeToMemory(&pem.Block{Type: "CERTIFICATE", Bytes: der}),
		leaves: map[string]*tls.Certificate{}, seq: map[string]int{},
		hosts: map[string]bool{}, models: map[string]bool{},
	}, nil
}

// Start listens on 127.0.0.1 and returns the proxy URL.
func (p *Proxy) Start() (string, error) {
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		return "", err
	}
	p.ln = ln
	p.srv = &http.Server{Handler: http.HandlerFunc(p.serveProxy), ReadHeaderTimeout: time.Minute}
	go func() { _ = p.srv.Serve(ln) }()
	return "http://" + ln.Addr().String(), nil
}

// Stop shuts the proxy down and returns what it saw.
func (p *Proxy) Stop() (Summary, error) {
	if p.srv != nil {
		_ = p.srv.Close()
	}
	p.mu.Lock()
	defer p.mu.Unlock()
	p.summary.Hosts = sortedKeys(p.hosts)
	p.summary.Models = sortedKeys(p.models)
	return p.summary, p.err
}

func (p *Proxy) serveProxy(w http.ResponseWriter, r *http.Request) {
	if r.Method == http.MethodConnect {
		if p.Mode == Observe {
			p.tunnel(w, r)
			return
		}
		p.intercept(w, r)
		return
	}
	// Plain HTTP through the proxy: the request line has the absolute URL.
	p.handle(w, r, r.URL, r.URL)
}

// tunnel answers a CONNECT by connecting the client to the host as it is
// (observe mode): only the host is noted.
func (p *Proxy) tunnel(w http.ResponseWriter, r *http.Request) {
	upstream, err := net.DialTimeout("tcp", r.Host, 30*time.Second)
	if err != nil {
		http.Error(w, err.Error(), http.StatusBadGateway)
		return
	}
	hj, ok := w.(http.Hijacker)
	if !ok {
		_ = upstream.Close()
		http.Error(w, "no hijacking", http.StatusInternalServerError)
		return
	}
	conn, _, err := hj.Hijack()
	if err != nil {
		_ = upstream.Close()
		return
	}
	p.mu.Lock()
	p.summary.Requests++
	p.hosts[r.Host] = true
	p.mu.Unlock()
	_, _ = conn.Write([]byte("HTTP/1.1 200 Connection established\r\n\r\n"))
	done := make(chan struct{}, 2)
	pipe := func(dst, src net.Conn) {
		_, _ = io.Copy(dst, src)
		if c, ok := dst.(*net.TCPConn); ok {
			_ = c.CloseWrite()
		}
		done <- struct{}{}
	}
	go pipe(upstream, conn)
	go pipe(conn, upstream)
	<-done
	<-done
	_ = conn.Close()
	_ = upstream.Close()
}

// intercept answers a CONNECT, then speaks TLS to the client with a
// certificate for the requested host and serves the requests inside.
func (p *Proxy) intercept(w http.ResponseWriter, r *http.Request) {
	hj, ok := w.(http.Hijacker)
	if !ok {
		http.Error(w, "no hijacking", http.StatusInternalServerError)
		return
	}
	conn, _, err := hj.Hijack()
	if err != nil {
		return
	}
	_, _ = conn.Write([]byte("HTTP/1.1 200 Connection established\r\n\r\n"))
	host := r.Host
	tlsConn := tls.Server(conn, &tls.Config{
		NextProtos: []string{"http/1.1"},
		GetCertificate: func(hello *tls.ClientHelloInfo) (*tls.Certificate, error) {
			name := hello.ServerName
			if name == "" {
				name, _, _ = net.SplitHostPort(host)
			}
			return p.leaf(name)
		},
	})
	if err := tlsConn.Handshake(); err != nil {
		_ = conn.Close()
		return
	}
	srv := &http.Server{Handler: http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		u := *r.URL
		u.Scheme, u.Host = "https", host
		u.Host = strings.TrimSuffix(u.Host, ":443")
		p.handle(w, r, &u, &u)
	})}
	_ = srv.Serve(&oneConn{conn: tlsConn})
}

// leaf returns a certificate for host, signed by the proxy's authority.
func (p *Proxy) leaf(host string) (*tls.Certificate, error) {
	p.mu.Lock()
	defer p.mu.Unlock()
	if c, ok := p.leaves[host]; ok {
		return c, nil
	}
	key, err := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
	if err != nil {
		return nil, err
	}
	tmpl := &x509.Certificate{
		SerialNumber: big.NewInt(time.Now().UnixNano()),
		Subject:      pkix.Name{CommonName: host},
		NotBefore:    time.Now().Add(-time.Hour),
		NotAfter:     time.Now().Add(7 * 24 * time.Hour),
		KeyUsage:     x509.KeyUsageDigitalSignature,
		ExtKeyUsage:  []x509.ExtKeyUsage{x509.ExtKeyUsageServerAuth},
	}
	if ip := net.ParseIP(host); ip != nil {
		tmpl.IPAddresses = []net.IP{ip}
	} else {
		tmpl.DNSNames = []string{host}
	}
	der, err := x509.CreateCertificate(rand.Reader, tmpl, p.caCert, &key.PublicKey, p.caKey)
	if err != nil {
		return nil, err
	}
	c := &tls.Certificate{Certificate: [][]byte{der}, PrivateKey: key}
	p.leaves[host] = c
	return c, nil
}

// handle answers one request according to the mode. u identifies the request
// (its key and recorded URL); upstream is where it goes when forwarded (the
// same URL for the forward proxy, the service's endpoint in reverse mode).
func (p *Proxy) handle(w http.ResponseWriter, r *http.Request, u, upstream *url.URL) {
	body, err := io.ReadAll(r.Body)
	if err != nil {
		http.Error(w, err.Error(), http.StatusBadRequest)
		return
	}
	key := RequestKey(r.Method, u, r.Header, body)
	p.mu.Lock()
	seq := p.seq[key]
	p.seq[key]++
	p.summary.Requests++
	p.hosts[u.Host] = true
	p.mu.Unlock()

	if p.Mode == Replay || p.Mode == RecordMissing {
		if e, ok := p.Source.Lookup(key, seq); ok {
			if data, err := p.Source.Blob(e.Body); err == nil {
				p.replay(w, e, data)
				return
			}
		}
		if p.Mode == Replay {
			p.miss(w, r.Method, u, key, seq)
			return
		}
	}
	if upstream == nil {
		http.Error(w, "reproflow network recorder: no endpoint to forward to", http.StatusBadGateway)
		return
	}
	p.forward(w, r, u, upstream, body, key, seq)
}

func (p *Proxy) replay(w http.ResponseWriter, e Entry, data []byte) {
	for k, v := range e.Header {
		w.Header().Set(k, v)
	}
	w.Header().Set("Content-Length", fmt.Sprint(len(data)))
	w.WriteHeader(e.Status)
	_, _ = w.Write(data)
	p.mu.Lock()
	p.summary.Replayed++
	if e.Model != "" {
		p.models[e.Model] = true
	}
	p.mu.Unlock()
}

func (p *Proxy) miss(w http.ResponseWriter, method string, u *url.URL, key string, seq int) {
	clean := *u
	clean.RawQuery = ""
	what := fmt.Sprintf("%s %s", method, clean.String())
	reason := "not in the recording"
	if times := p.Source.Times(key); times > 0 {
		reason = fmt.Sprintf("this request was recorded %d time(s), the run asks it again (time %d)", times, seq+1)
	} else if n := p.Source.Recorded(method, u.String()); n > 0 {
		reason = fmt.Sprintf("the recording has %d request(s) to this URL, none with this body (the request changed)", n)
	}
	p.mu.Lock()
	p.summary.Misses = append(p.summary.Misses, what+": "+reason)
	p.mu.Unlock()
	w.Header().Set("Content-Type", "application/json")
	// 424, not 5xx: clients retry server errors, and a miss doesn't go away.
	w.WriteHeader(http.StatusFailedDependency)
	_, _ = fmt.Fprintf(w, `{"error": {"message": "reproflow replay: %s: %s", "type": "reproflow_replay_miss"}}`, what, reason)
}

// Hop-by-hop headers, and Accept-Encoding: the upstream transport negotiates
// compression itself and hands over decoded bodies, which is what is stored.
var dropRequestHeaders = []string{"Accept-Encoding", "Connection", "Keep-Alive", "Proxy-Authorization",
	"Proxy-Connection", "Te", "Trailer", "Transfer-Encoding", "Upgrade"}

func (p *Proxy) forward(w http.ResponseWriter, r *http.Request, u, upstream *url.URL, body []byte, key string, seq int) {
	req, err := http.NewRequestWithContext(r.Context(), r.Method, upstream.String(), bytes.NewReader(body))
	if err != nil {
		http.Error(w, err.Error(), http.StatusBadRequest)
		return
	}
	req.Header = r.Header.Clone()
	for _, h := range dropRequestHeaders {
		req.Header.Del(h)
	}
	resp, err := p.Upstream.RoundTrip(req)
	if err != nil {
		http.Error(w, "reproflow network recorder: "+err.Error(), http.StatusBadGateway)
		return
	}
	defer resp.Body.Close()
	for k, vs := range resp.Header {
		switch k {
		case "Connection", "Keep-Alive", "Transfer-Encoding", "Content-Length", "Content-Encoding":
			continue
		}
		for _, v := range vs {
			w.Header().Add(k, v)
		}
	}
	w.WriteHeader(resp.StatusCode)
	// Pass the body on as it arrives (event streams), keeping a copy.
	var copyBuf bytes.Buffer
	flusher, _ := w.(http.Flusher)
	buf := make([]byte, 32<<10)
	for {
		n, err := resp.Body.Read(buf)
		if n > 0 {
			if p.Mode != Audit && p.Mode != Observe {
				copyBuf.Write(buf[:n])
			}
			_, _ = w.Write(buf[:n])
			if flusher != nil {
				flusher.Flush()
			}
		}
		if err != nil {
			break
		}
	}
	if p.Mode == Audit || p.Mode == Observe {
		return
	}
	p.store(r, u, body, key, seq, resp, copyBuf.Bytes())
}

func (p *Proxy) store(r *http.Request, u *url.URL, reqBody []byte, key string, seq int, resp *http.Response, data []byte) {
	e := Entry{Key: key, Seq: seq, Method: r.Method, URL: u.String(), Status: resp.StatusCode, Bytes: len(data),
		Header: map[string]string{}}
	for _, h := range replayHeaders {
		if v := resp.Header.Get(h); v != "" {
			e.Header[h] = v
		}
	}
	e.Model, e.Fingerprint = modelOf(resp.Header.Get("Content-Type"), data)
	e.ServiceIdentity = resp.Header.Get("Reproflow-Service-Identity")
	e.ServiceInstance = resp.Header.Get("Reproflow-Service-Instance")
	p.mu.Lock()
	defer p.mu.Unlock()
	var err error
	if e.Body, err = p.Out.putBlob(data); err == nil && len(reqBody) > 0 {
		e.RequestBody, err = p.Out.putBlob(reqBody)
	}
	if err != nil {
		p.err = err
		return
	}
	p.Out.add(e)
	p.summary.Recorded++
	if e.Model != "" {
		p.models[e.Model] = true
	}
}

// oneConn serves exactly one connection to an http.Server.
type oneConn struct {
	conn net.Conn
	once sync.Once
	done chan struct{}
}

func (l *oneConn) Accept() (net.Conn, error) {
	var c net.Conn
	l.once.Do(func() {
		l.done = make(chan struct{})
		c = &closeNotify{Conn: l.conn, done: l.done}
	})
	if c != nil {
		return c, nil
	}
	<-l.done
	return nil, net.ErrClosed
}
func (l *oneConn) Close() error   { return nil }
func (l *oneConn) Addr() net.Addr { return l.conn.LocalAddr() }

type closeNotify struct {
	net.Conn
	done chan struct{}
	once sync.Once
}

func (c *closeNotify) Close() error {
	c.once.Do(func() { close(c.done) })
	return c.Conn.Close()
}
