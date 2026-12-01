package netrec

import (
	"io"
	"net"
	"net/http"
	"net/url"
	"testing"
)

// Observe tunnels a CONNECT as it is (no certificate of ours) and notes the host.
func TestObserveTunnelsAndNotesTheHost(t *testing.T) {
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer ln.Close()
	go func() {
		c, err := ln.Accept()
		if err != nil {
			return
		}
		_, _ = c.Write([]byte("raw bytes, not HTTP"))
		_ = c.Close()
	}()
	p, err := New(Observe, nil, nil)
	if err != nil {
		t.Fatal(err)
	}
	proxyURL, err := p.Start()
	if err != nil {
		t.Fatal(err)
	}
	u, _ := url.Parse(proxyURL)
	conn, err := net.Dial("tcp", u.Host)
	if err != nil {
		t.Fatal(err)
	}
	target := ln.Addr().String()
	_, _ = conn.Write([]byte("CONNECT " + target + " HTTP/1.1\r\nHost: " + target + "\r\n\r\n"))
	data, _ := io.ReadAll(conn)
	_ = conn.Close()
	if want := "HTTP/1.1 200 Connection established\r\n\r\nraw bytes, not HTTP"; string(data) != want {
		t.Fatalf("got %q", data)
	}
	sum, err := p.Stop()
	if err != nil || len(sum.Hosts) != 1 || sum.Hosts[0] != target {
		t.Fatalf("summary %+v, %v", sum, err)
	}
	_ = http.StatusOK
}
