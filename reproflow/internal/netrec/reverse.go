package netrec

import (
	"net"
	"net/http"
	"net/url"
	"strings"
	"time"
)

// ServiceScheme keys reverse-mode requests: service://NAME/path. A recording
// then doesn't depend on where the service ran (this machine, another
// provider), and a replay needs no endpoint at all.
const ServiceScheme = "service"

// StartReverse serves one service on 127.0.0.1: requests to the returned base
// URL are recorded, replayed or forwarded to upstream (its endpoint; nil in
// replay mode) with the request path appended to the endpoint's path.
func (p *Proxy) StartReverse(name string, upstream *url.URL) (string, error) {
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		return "", err
	}
	p.ln = ln
	p.srv = &http.Server{ReadHeaderTimeout: time.Minute, Handler: http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		key := &url.URL{Scheme: ServiceScheme, Host: name, Path: r.URL.Path, RawPath: r.URL.RawPath, RawQuery: r.URL.RawQuery}
		var up *url.URL
		if upstream != nil {
			u := *upstream
			u.Path = strings.TrimSuffix(upstream.Path, "/") + r.URL.Path
			u.RawPath = ""
			u.RawQuery = r.URL.RawQuery
			up = &u
		}
		p.handle(w, r, key, up)
	})}
	go func() { _ = p.srv.Serve(ln) }()
	return "http://" + ln.Addr().String(), nil
}
