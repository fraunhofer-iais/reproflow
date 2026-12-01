package service

import (
	"strings"
	"testing"
)

func TestDigestStableAndSensitive(t *testing.T) {
	w := What{Project: "p", Node: "llm", SpecDigest: "sha256:1", Artifacts: map[string]string{"b": "2", "a": "1"}}
	d := Digest(w)
	if d != Digest(What{Project: "p", Node: "llm", SpecDigest: "sha256:1", Artifacts: map[string]string{"a": "1", "b": "2"}}) {
		t.Fatal("digest depends on map order")
	}
	w.Artifacts["a"] = "changed"
	if Digest(w) == d {
		t.Fatal("digest ignores an artifact change")
	}
	doc := NewDocument(What{Project: "p"}, Instance{RunID: "r1"})
	if doc.What.Determinism != "unknown" || doc.Identity != Digest(doc.What) || doc.Attestations == nil {
		t.Fatalf("document: %+v", doc)
	}
	// The instance (run id, times) is not part of the identity.
	if NewDocument(What{Project: "p"}, Instance{RunID: "r2"}).Identity != doc.Identity {
		t.Fatal("identity depends on the instance")
	}
}

func TestNormalize(t *testing.T) {
	vol := []string{"id", "created"}
	a := Normalize([]byte(`{"id":"x1","created":1,"choices":[{"message":{"content":"hi"},"id":"n"}]}`), vol)
	b := Normalize([]byte(`{"choices":[{"id":"m","message":{"content":"hi"}}], "created":2, "id":"x2"}`), vol)
	if string(a) != string(b) {
		t.Fatalf("volatile fields not dropped: %s vs %s", a, b)
	}
	if string(Normalize([]byte(`{"choices":[{"message":{"content":"ho"}}]}`), vol)) == string(a) {
		t.Fatal("content difference lost")
	}
	sa := Normalize([]byte("data: {\"id\":\"1\",\"t\":\"a\"}\n\ndata: [DONE]\n"), vol)
	sb := Normalize([]byte("data: {\"t\":\"a\",\"id\":\"2\"}\n\ndata: [DONE]\n"), vol)
	if string(sa) != string(sb) || !strings.Contains(string(sa), "[DONE]") {
		t.Fatalf("event stream: %q vs %q", sa, sb)
	}
	if string(Normalize([]byte("plain"), vol)) != "plain" {
		t.Fatal("non-JSON changed")
	}
}
