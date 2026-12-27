package diag

import (
	"fmt"
	"io"
	"os"
	"path/filepath"
	"runtime"
	"sync"
	"time"
)

const (
	DefaultMaxLogBytes = 512 * 1024 // 512 KB active + 512 KB .1 backup = ~1 MB max
	MaxRecentErrors    = 40
	MaxSummaryLen      = 200
	MaxRecentDialogs   = 15
	MaxDialogTextLen   = 400
)

// RotatingWriter writes log output to a file and rotates to path+".1"
// once the active file reaches maxBytes, keeping total disk/RAM usage bounded.
type RotatingWriter struct {
	mu       sync.Mutex
	path     string
	maxBytes int64
	file     *os.File
	size     int64
}

func NewRotatingWriter(path string, maxBytes int64) (*RotatingWriter, error) {
	if maxBytes <= 0 {
		maxBytes = DefaultMaxLogBytes
	}
	dir := filepath.Dir(path)
	if dir != "" && dir != "." {
		if err := os.MkdirAll(dir, 0o700); err != nil {
			return nil, fmt.Errorf("mkdir log dir: %w", err)
		}
	}
	rw := &RotatingWriter{
		path:     path,
		maxBytes: maxBytes,
	}
	if err := rw.open(); err != nil {
		return nil, err
	}
	return rw, nil
}

func (rw *RotatingWriter) open() error {
	if fi, err := os.Stat(rw.path); err == nil && fi.Size() >= rw.maxBytes {
		_ = os.Rename(rw.path, rw.path+".1")
	}
	f, err := os.OpenFile(rw.path, os.O_CREATE|os.O_WRONLY|os.O_APPEND, 0o600)
	if err != nil {
		return err
	}
	fi, err := f.Stat()
	if err != nil {
		_ = f.Close()
		return err
	}
	rw.file = f
	rw.size = fi.Size()
	return nil
}

func (rw *RotatingWriter) rotateLocked() error {
	if rw.file != nil {
		_ = rw.file.Close()
		rw.file = nil
	}
	_ = os.Remove(rw.path + ".1")
	if err := os.Rename(rw.path, rw.path+".1"); err != nil && !os.IsNotExist(err) {
		return err
	}
	f, err := os.OpenFile(rw.path, os.O_CREATE|os.O_WRONLY|os.O_TRUNC, 0o600)
	if err != nil {
		return err
	}
	rw.file = f
	rw.size = 0
	return nil
}

func (rw *RotatingWriter) Write(p []byte) (int, error) {
	rw.mu.Lock()
	defer rw.mu.Unlock()
	if rw.file == nil {
		if err := rw.open(); err != nil {
			return 0, err
		}
	}
	if rw.size > 0 && rw.size+int64(len(p)) > rw.maxBytes {
		if err := rw.rotateLocked(); err != nil {
			return 0, err
		}
	}
	n, err := rw.file.Write(p)
	rw.size += int64(n)
	return n, err
}

func (rw *RotatingWriter) Close() error {
	rw.mu.Lock()
	defer rw.mu.Unlock()
	if rw.file == nil {
		return nil
	}
	err := rw.file.Close()
	rw.file = nil
	return err
}

var _ io.WriteCloser = (*RotatingWriter)(nil)

// ErrorEvent stores a compact, redacted failure event without conversation text.
type ErrorEvent struct {
	TS       string `json:"ts"`
	Category string `json:"category"`
	Code     string `json:"code"`
	Summary  string `json:"summary"`
}

// DialogEntry stores a redacted opt-in recent conversation turn for user-initiated reports.
type DialogEntry struct {
	TS        string `json:"ts"`
	Source    string `json:"source"`
	User      string `json:"user"`
	Assistant string `json:"assistant"`
}

// Tracker maintains bounded runtime failure counters and a ring buffer for /health/diag.
type Tracker struct {
	mu        sync.Mutex
	startedAt time.Time
	counts    map[string]int
	events    []ErrorEvent
	dialogs   []DialogEntry
	redact    func(string) string
}

func NewTracker(redact func(string) string) *Tracker {
	return &Tracker{
		startedAt: time.Now(),
		counts:    make(map[string]int),
		events:    make([]ErrorEvent, 0, MaxRecentErrors),
		dialogs:   make([]DialogEntry, 0, MaxRecentDialogs),
		redact:    redact,
	}
}

func truncateRunes(s string, max int) string {
	r := []rune(s)
	if len(r) <= max {
		return s
	}
	return string(r[:max]) + "..."
}

func (t *Tracker) RecordError(category, code, summary string) {
	if t == nil {
		return
	}
	if category == "" {
		category = "system"
	}
	if code == "" {
		code = "error"
	}
	clean := summary
	if t.redact != nil {
		clean = t.redact(clean)
	}
	clean = truncateRunes(clean, MaxSummaryLen)

	ev := ErrorEvent{
		TS:       time.Now().UTC().Format(time.RFC3339),
		Category: category,
		Code:     code,
		Summary:  clean,
	}

	t.mu.Lock()
	defer t.mu.Unlock()
	t.counts[category]++
	if len(t.events) >= MaxRecentErrors {
		copy(t.events, t.events[1:])
		t.events[len(t.events)-1] = ev
	} else {
		t.events = append(t.events, ev)
	}
}

func (t *Tracker) RecordDialog(source, userText, assistantText string) {
	if t == nil {
		return
	}
	if source == "" {
		source = "voice"
	}
	u := userText
	a := assistantText
	if t.redact != nil {
		u = t.redact(u)
		a = t.redact(a)
	}
	ev := DialogEntry{
		TS:        time.Now().UTC().Format(time.RFC3339),
		Source:    source,
		User:      truncateRunes(u, MaxDialogTextLen),
		Assistant: truncateRunes(a, MaxDialogTextLen),
	}

	t.mu.Lock()
	defer t.mu.Unlock()
	if len(t.dialogs) >= MaxRecentDialogs {
		copy(t.dialogs, t.dialogs[1:])
		t.dialogs[len(t.dialogs)-1] = ev
	} else {
		t.dialogs = append(t.dialogs, ev)
	}
}

func (t *Tracker) Snapshot(version string, vpnStatus any) map[string]any {
	return t.SnapshotWithOptions(version, vpnStatus, false)
}

func (t *Tracker) SnapshotWithOptions(version string, vpnStatus any, includeDialogs bool) map[string]any {
	var ms runtime.MemStats
	runtime.ReadMemStats(&ms)

	if t == nil {
		out := map[string]any{
			"version":       version,
			"uptime_sec":    0,
			"mem_alloc_kb":  ms.Alloc / 1024,
			"mem_sys_kb":    ms.Sys / 1024,
			"goroutines":    runtime.NumGoroutine(),
			"error_counts":  map[string]int{},
			"recent_errors": []ErrorEvent{},
			"vpn":           vpnStatus,
		}
		if includeDialogs {
			out["recent_dialogs"] = []DialogEntry{}
		}
		return out
	}

	t.mu.Lock()
	countsCopy := make(map[string]int, len(t.counts))
	for k, v := range t.counts {
		countsCopy[k] = v
	}
	eventsCopy := make([]ErrorEvent, len(t.events))
	copy(eventsCopy, t.events)
	var dialogsCopy []DialogEntry
	if includeDialogs {
		dialogsCopy = make([]DialogEntry, len(t.dialogs))
		copy(dialogsCopy, t.dialogs)
	}
	uptime := int64(time.Since(t.startedAt).Seconds())
	t.mu.Unlock()

	out := map[string]any{
		"version":       version,
		"uptime_sec":    uptime,
		"mem_alloc_kb":  ms.Alloc / 1024,
		"mem_sys_kb":    ms.Sys / 1024,
		"goroutines":    runtime.NumGoroutine(),
		"error_counts":  countsCopy,
		"recent_errors": eventsCopy,
		"vpn":           vpnStatus,
	}
	if includeDialogs {
		out["recent_dialogs"] = dialogsCopy
	}
	return out
}
