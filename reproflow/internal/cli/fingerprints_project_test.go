package cli

import (
	"os/exec"
	"path/filepath"
	"testing"
)

func TestSQLiteContent(t *testing.T) {
	bin, err := exec.LookPath("sqlite3")
	if err != nil {
		t.Skip("no sqlite3 on PATH")
	}
	dir := t.TempDir()
	make := func(name, sql string) string {
		db := filepath.Join(dir, name)
		if out, err := exec.Command(bin, db, sql).CombinedOutput(); err != nil {
			t.Fatalf("%v %s", err, out)
		}
		return db
	}
	schema := "CREATE TABLE notes (id INTEGER PRIMARY KEY, text TEXT, created_at REAL, data BLOB);"
	a := make("a.db", schema+"INSERT INTO notes VALUES (1, 'x', 1.5, x'00ff'); INSERT INTO notes VALUES (2, 'y', 2.5, NULL);")
	b := make("b.db", schema+"INSERT INTO notes VALUES (2, 'y', 9.5, NULL); INSERT INTO notes VALUES (1, 'x', 8.5, x'00ff');")
	c := make("c.db", schema+"INSERT INTO notes VALUES (1, 'x', 1.5, x'00ff'); INSERT INTO notes VALUES (2, 'z', 2.5, NULL);")
	fp := func(db string, ignore ...string) string {
		v, err := sqliteContent(bin, db, ignore)
		if err != nil {
			t.Fatal(err)
		}
		return v
	}
	if fp(a, "notes.created_at") != fp(b, "notes.created_at") {
		t.Error("same content in another order, other timestamps: should match when created_at is ignored")
	}
	if fp(a) == fp(b) {
		t.Error("different timestamps: should differ when nothing is ignored")
	}
	if fp(a, "notes.created_at") == fp(c, "notes.created_at") {
		t.Error("different text: should differ")
	}
}
