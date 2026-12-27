package diag

import (
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestRotatingWriterBoundsSize(t *testing.T) {
	dir := t.TempDir()
	logPath := filepath.Join(dir, "zhora.log")
	const limit = 256

	rw, err := NewRotatingWriter(logPath, limit)
	if err != nil {
		t.Fatalf("NewRotatingWriter: %v", err)
	}
	defer rw.Close()

	chunk := strings.Repeat("A", 100) + "\n"
	for i := 0; i < 12; i++ {
		if _, err := rw.Write([]byte(chunk)); err != nil {
			t.Fatalf("Write #%d: %v", i, err)
		}
	}

	curInfo, err := os.Stat(logPath)
	if err != nil {
		t.Fatalf("stat active: %v", err)
	}
	bakInfo, err := os.Stat(logPath + ".1")
	if err != nil {
		t.Fatalf("stat backup: %v", err)
	}
	if curInfo.Size() > limit {
		t.Fatalf("active log exceeds limit: %d > %d", curInfo.Size(), limit)
	}
	if bakInfo.Size() > limit {
		t.Fatalf("backup log exceeds limit: %d > %d", bakInfo.Size(), limit)
	}
	if curInfo.Size()+bakInfo.Size() > 2*limit {
		t.Fatalf("total size exceeds 2*limit: %d", curInfo.Size()+bakInfo.Size())
	}
}

func TestTrackerRingBufferRedactAndSnapshot(t *testing.T) {
	tr := NewTracker(func(s string) string {
		return strings.ReplaceAll(s, "SECRET_KEY", "***")
	})

	for i := 0; i < MaxRecentErrors+15; i++ {
		tr.RecordError("llm", fmt.Sprintf("http_%d", i), "failed with SECRET_KEY")
	}
	tr.RecordError("vpn", "timeout", "handshake timeout")

	snap := tr.Snapshot("2.0.0-test", map[string]any{"enabled": true})
	if snap["version"] != "2.0.0-test" {
		t.Fatalf("unexpected version: %v", snap["version"])
	}
	if _, ok := snap["mem_alloc_kb"]; !ok {
		t.Fatalf("missing mem_alloc_kb")
	}
	if _, ok := snap["uptime_sec"]; !ok {
		t.Fatalf("missing uptime_sec")
	}
	counts := snap["error_counts"].(map[string]int)
	if counts["llm"] != MaxRecentErrors+15 {
		t.Fatalf("unexpected llm count: %d", counts["llm"])
	}
	if counts["vpn"] != 1 {
		t.Fatalf("unexpected vpn count: %d", counts["vpn"])
	}
	events := snap["recent_errors"].([]ErrorEvent)
	if len(events) != MaxRecentErrors {
		t.Fatalf("expected %d events, got %d", MaxRecentErrors, len(events))
	}
	if events[len(events)-1].Category != "vpn" {
		t.Fatalf("expected last event category vpn, got %s", events[len(events)-1].Category)
	}
	if strings.Contains(events[0].Summary, "SECRET_KEY") {
		t.Fatalf("secret leaked in event summary: %s", events[0].Summary)
	}
}

func TestTrackerDialogsOptInAndRedact(t *testing.T) {
	tr := NewTracker(func(s string) string {
		return strings.ReplaceAll(s, "SECRET_TOKEN", "***")
	})

	for i := 0; i < MaxRecentDialogs+5; i++ {
		tr.RecordDialog("voice", fmt.Sprintf("q%d SECRET_TOKEN", i), fmt.Sprintf("a%d", i))
	}
	tr.RecordDialog("telegram", "tg-q", "tg-a")

	defaultSnap := tr.Snapshot("1.0.0", nil)
	if _, exists := defaultSnap["recent_dialogs"]; exists {
		t.Fatalf("default Snapshot must omit recent_dialogs")
	}

	optInSnap := tr.SnapshotWithOptions("1.0.0", nil, true)
	dialogs, ok := optInSnap["recent_dialogs"].([]DialogEntry)
	if !ok {
		t.Fatalf("expected []DialogEntry, got %T", optInSnap["recent_dialogs"])
	}
	if len(dialogs) != MaxRecentDialogs {
		t.Fatalf("expected %d dialogs, got %d", MaxRecentDialogs, len(dialogs))
	}
	if strings.Contains(dialogs[0].User, "SECRET_TOKEN") {
		t.Fatalf("secret leaked in dialog user text: %s", dialogs[0].User)
	}
	last := dialogs[len(dialogs)-1]
	if last.Source != "telegram" || last.User != "tg-q" || last.Assistant != "tg-a" {
		t.Fatalf("unexpected last dialog entry: %+v", last)
	}
}
