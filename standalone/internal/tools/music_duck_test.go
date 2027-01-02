package tools

import (
	"context"
	"encoding/json"
	"net/http"
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/alexukenov/zhora_assistant/standalone/internal/config"
)

func newTestDuckRegistry(t *testing.T) *Registry {
	t.Helper()
	cfg := config.Default()
	cfg.DataDir = t.TempDir()
	cfg.Spotify.Enabled = true
	reg := NewRegistry(cfg, func(time.Duration) *http.Client { return http.DefaultClient }, func(time.Duration) *http.Client { return http.DefaultClient })
	reg.soloistLogPaths = []string{filepath.Join(cfg.DataDir, "missing.log")}
	reg.duck.minHold = 25 * time.Millisecond
	reg.duck.maxHold = 150 * time.Millisecond
	reg.duck.ttsLatency = 10 * time.Millisecond
	reg.duck.ttsTail = 10 * time.Millisecond
	reg.duck.fadeStepDelay = 15 * time.Millisecond
	reg.duck.cancelHold = 15 * time.Millisecond
	reg.duck.shortMaxHold = 30 * time.Millisecond
	return reg
}

func waitForVolumes(t *testing.T, get func() []string, wantLen int, timeout time.Duration) []string {
	t.Helper()
	deadline := time.Now().Add(timeout)
	for time.Now().Before(deadline) {
		got := get()
		if len(got) >= wantLen {
			return got
		}
		time.Sleep(5 * time.Millisecond)
	}
	return get()
}

func TestVoiceDuckLowersAndSmoothlyRestores(t *testing.T) {
	reg := newTestDuckRegistry(t)
	var mu sync.Mutex
	var volCalls []string
	reg.soloistExec = func(_ context.Context, args ...string) (string, error) {
		if len(args) >= 2 && args[0] == "now" {
			return `{"status":"playing","volume":80}`, nil
		}
		if len(args) == 2 && args[0] == "volume" {
			mu.Lock()
			volCalls = append(volCalls, args[1])
			mu.Unlock()
			return "ok", nil
		}
		return "", nil
	}
	getCalls := func() []string {
		mu.Lock()
		defer mu.Unlock()
		out := make([]string, len(volCalls))
		copy(out, volCalls)
		return out
	}

	gen := reg.BeginVoiceDuck(context.Background())
	if gen == 0 {
		t.Fatal("expected non-zero duck generation")
	}
	got := waitForVolumes(t, getCalls, 1, time.Second)
	if !reflect.DeepEqual(got, []string{"40"}) {
		t.Fatalf("expected duck to 40%%, got %v", got)
	}

	reg.EndVoiceDuck(gen, `<speaker voice="ermil">Привет!`, false, false)
	got = waitForVolumes(t, getCalls, 3, time.Second)
	want := []string{"40", "60", "80"}
	if !reflect.DeepEqual(got, want) {
		t.Fatalf("expected smooth restore %v, got %v", want, got)
	}
}

func TestVoiceDuckSkipsWhenNotPlaying(t *testing.T) {
	reg := newTestDuckRegistry(t)
	var mu sync.Mutex
	var volCalls []string
	reg.soloistExec = func(_ context.Context, args ...string) (string, error) {
		if len(args) >= 2 && args[0] == "now" {
			return `{"status":"paused","volume":80}`, nil
		}
		if len(args) >= 1 && args[0] == "volume" {
			mu.Lock()
			volCalls = append(volCalls, strings.Join(args, " "))
			mu.Unlock()
		}
		return "", nil
	}

	gen := reg.BeginVoiceDuck(context.Background())
	time.Sleep(40 * time.Millisecond)
	reg.EndVoiceDuck(gen, "Привет", false, false)
	time.Sleep(60 * time.Millisecond)

	mu.Lock()
	defer mu.Unlock()
	if len(volCalls) != 0 {
		t.Fatalf("expected no volume calls when paused, got %v", volCalls)
	}
}

func TestVoiceDuckContinuousDialogueKeepsOriginalVolume(t *testing.T) {
	reg := newTestDuckRegistry(t)
	reg.duck.minHold = 70 * time.Millisecond
	var mu sync.Mutex
	var volCalls []string
	reg.soloistExec = func(_ context.Context, args ...string) (string, error) {
		if len(args) >= 2 && args[0] == "now" {
			return `{"status":"playing","volume":100}`, nil
		}
		if len(args) == 2 && args[0] == "volume" {
			mu.Lock()
			volCalls = append(volCalls, args[1])
			mu.Unlock()
			return "ok", nil
		}
		return "", nil
	}
	getCalls := func() []string {
		mu.Lock()
		defer mu.Unlock()
		out := make([]string, len(volCalls))
		copy(out, volCalls)
		return out
	}

	gen1 := reg.BeginVoiceDuck(context.Background())
	waitForVolumes(t, getCalls, 1, time.Second)
	reg.EndVoiceDuck(gen1, "Первый ответ", false, false)

	// Start a second turn before restore timer fires.
	time.Sleep(25 * time.Millisecond)
	gen2 := reg.BeginVoiceDuck(context.Background())
	if gen2 == 0 || gen2 == gen1 {
		t.Fatalf("expected new generation, got gen1=%d gen2=%d", gen1, gen2)
	}
	time.Sleep(70 * time.Millisecond)
	if got := getCalls(); !reflect.DeepEqual(got, []string{"50"}) {
		t.Fatalf("expected volume to stay ducked at 50%% during continuous dialogue, got %v", got)
	}

	reg.EndVoiceDuck(gen2, "Второй ответ", false, false)
	got := waitForVolumes(t, getCalls, 3, time.Second)
	want := []string{"50", "75", "100"}
	if !reflect.DeepEqual(got, want) {
		t.Fatalf("expected restore to original 100%% %v, got %v", want, got)
	}
}

func TestVoiceDuckCancelRestoresQuickly(t *testing.T) {
	reg := newTestDuckRegistry(t)
	reg.duck.minHold = 500 * time.Millisecond
	reg.duck.cancelHold = 15 * time.Millisecond
	var mu sync.Mutex
	var volCalls []string
	reg.soloistExec = func(_ context.Context, args ...string) (string, error) {
		if len(args) >= 2 && args[0] == "now" {
			return `{"status":"playing","volume":100}`, nil
		}
		if len(args) == 2 && args[0] == "volume" {
			mu.Lock()
			volCalls = append(volCalls, args[1])
			mu.Unlock()
			return "ok", nil
		}
		return "", nil
	}
	getCalls := func() []string {
		mu.Lock()
		defer mu.Unlock()
		out := make([]string, len(volCalls))
		copy(out, volCalls)
		return out
	}

	gen := reg.BeginVoiceDuck(context.Background())
	waitForVolumes(t, getCalls, 1, time.Second)
	start := time.Now()
	reg.EndVoiceDuck(gen, "Очень длинный ответ который отменился", true, false)
	got := waitForVolumes(t, getCalls, 3, 250*time.Millisecond)
	if time.Since(start) >= 250*time.Millisecond {
		t.Fatalf("expected quick restore on cancel, took %v", time.Since(start))
	}
	want := []string{"50", "75", "100"}
	if !reflect.DeepEqual(got, want) {
		t.Fatalf("expected restore %v, got %v", want, got)
	}
}

func TestSyncSpotifyHistoryIgnoresDuckRestoreVolBoost(t *testing.T) {
	dir := t.TempDir()
	logFile := filepath.Join(dir, "soloist.log")
	content := strings.Join([]string{
		`2026-12-27 10:00:00.100: volume changed to 100%`,
		// Track 1: ducked 100 -> 50 -> 75 -> 100 within 10s (must NOT become rating=2)
		`2026-12-27 10:00:01.100: playing spotify:track:5p4OjRDaSEDL9lNsSD67R9 "ducked track" by "Artist A" [0:00 / 3:00]`,
		`2026-12-27 10:00:05.100: volume changed to 50%`,
		`2026-12-27 10:00:11.100: volume changed to 75%`,
		`2026-12-27 10:00:12.100: volume changed to 100%`,
		`2026-12-27 10:00:31.100: playing spotify:track:5p4OjRDaSEDL9lNsSD67R9 "ducked track" by "Artist A" [0:30 / 3:00]`,
		`2026-12-27 10:01:01.100: playing spotify:track:5p4OjRDaSEDL9lNsSD67R9 "ducked track" by "Artist A" [1:00 / 3:00]`,
		`2026-12-27 10:01:31.100: playing spotify:track:5p4OjRDaSEDL9lNsSD67R9 "ducked track" by "Artist A" [1:30 / 3:00]`,
		// Track 2: genuine user volume boost 60 -> 80 (MUST become rating=2)
		`2026-12-27 10:05:00.100: volume changed to 60%`,
		`2026-12-27 10:05:01.100: playing spotify:track:3K4BvSwaEBJLD3oyqqmXxl "boosted track" by "Artist B" [0:00 / 3:00]`,
		`2026-12-27 10:05:20.100: volume changed to 80%`,
		`2026-12-27 10:05:31.100: playing spotify:track:3K4BvSwaEBJLD3oyqqmXxl "boosted track" by "Artist B" [0:30 / 3:00]`,
		`2026-12-27 10:06:01.100: playing spotify:track:3K4BvSwaEBJLD3oyqqmXxl "boosted track" by "Artist B" [1:00 / 3:00]`,
		`2026-12-27 10:06:31.100: playing spotify:track:3K4BvSwaEBJLD3oyqqmXxl "boosted track" by "Artist B" [1:30 / 3:00]`,
	}, "\n")
	if err := os.WriteFile(logFile, []byte(content), 0o600); err != nil {
		t.Fatal(err)
	}

	cfg := config.Default()
	cfg.DataDir = dir
	cfg.Spotify.Enabled = true
	reg := NewRegistry(cfg, func(time.Duration) *http.Client { return http.DefaultClient }, func(time.Duration) *http.Client { return http.DefaultClient })
	reg.soloistLogPaths = []string{logFile}

	total, err := reg.SyncSpotifyHistory()
	if err != nil {
		t.Fatalf("sync failed: %v", err)
	}
	if total != 2 {
		t.Fatalf("expected 2 completed plays, got %d", total)
	}

	raw, err := os.ReadFile(filepath.Join(dir, spotifyHistoryFileName))
	if err != nil {
		t.Fatalf("history file missing: %v", err)
	}
	var store SpotifyHistoryStore
	if err := json.Unmarshal(raw, &store); err != nil {
		t.Fatalf("decode error: %v", err)
	}
	ratings := map[string]int{}
	for _, p := range store.Plays {
		ratings[p.Title] = p.Rating
	}
	if ratings["ducked track"] != 1 {
		t.Fatalf("expected ducked track rating=1, got %d (ratings=%v)", ratings["ducked track"], ratings)
	}
	if ratings["boosted track"] != 2 {
		t.Fatalf("expected boosted track rating=2, got %d (ratings=%v)", ratings["boosted track"], ratings)
	}
}

func TestVoiceDuckCustomPercentAndDisabled(t *testing.T) {
	// Custom 65%
	p65 := 65
	cfg := config.Default()
	cfg.DataDir = t.TempDir()
	cfg.Spotify.Enabled = true
	cfg.Spotify.DuckVolumePct = &p65
	reg := NewRegistry(cfg, func(time.Duration) *http.Client { return http.DefaultClient }, func(time.Duration) *http.Client { return http.DefaultClient })
	reg.soloistLogPaths = []string{filepath.Join(cfg.DataDir, "missing.log")}
	reg.duck.minHold = 25 * time.Millisecond
	reg.duck.ttsLatency = 10 * time.Millisecond
	reg.duck.ttsTail = 10 * time.Millisecond
	reg.duck.fadeStepDelay = 15 * time.Millisecond

	var mu sync.Mutex
	var volCalls []string
	reg.soloistExec = func(_ context.Context, args ...string) (string, error) {
		if len(args) >= 2 && args[0] == "now" {
			return `{"status":"playing","volume":100}`, nil
		}
		if len(args) == 2 && args[0] == "volume" {
			mu.Lock()
			volCalls = append(volCalls, args[1])
			mu.Unlock()
			return "ok", nil
		}
		return "", nil
	}
	getCalls := func() []string {
		mu.Lock()
		defer mu.Unlock()
		out := make([]string, len(volCalls))
		copy(out, volCalls)
		return out
	}

	gen := reg.BeginVoiceDuck(context.Background())
	if gen == 0 {
		t.Fatal("expected non-zero gen for 65%")
	}
	waitForVolumes(t, getCalls, 1, time.Second)
	reg.EndVoiceDuck(gen, "Ок", false, false)
	got := waitForVolumes(t, getCalls, 3, time.Second)
	want := []string{"65", "82", "100"}
	if !reflect.DeepEqual(got, want) {
		t.Fatalf("expected custom 65%% restore %v, got %v", want, got)
	}

	// Disabled (100%)
	p100 := 100
	cfgDis := config.Default()
	cfgDis.DataDir = t.TempDir()
	cfgDis.Spotify.Enabled = true
	cfgDis.Spotify.DuckVolumePct = &p100
	regDis := NewRegistry(cfgDis, func(time.Duration) *http.Client { return http.DefaultClient }, func(time.Duration) *http.Client { return http.DefaultClient })
	var called bool
	regDis.soloistExec = func(_ context.Context, args ...string) (string, error) {
		called = true
		return "", nil
	}
	if g := regDis.BeginVoiceDuck(context.Background()); g != 0 {
		t.Fatalf("expected gen=0 when duck disabled (100%%), got %d", g)
	}
	time.Sleep(20 * time.Millisecond)
	if called {
		t.Fatal("expected no soloist calls when duck disabled")
	}
}

func TestQuasarWatcherIgnoresEmptyTextInput(t *testing.T) {
	reg := newTestDuckRegistry(t)
	var mu sync.Mutex
	var volCalls []string
	reg.soloistExec = func(_ context.Context, args ...string) (string, error) {
		if len(args) >= 2 && args[0] == "now" {
			return `{"status":"playing","volume":100}`, nil
		}
		if len(args) == 2 && args[0] == "volume" {
			mu.Lock()
			volCalls = append(volCalls, args[1])
			mu.Unlock()
			return "ok", nil
		}
		return "", nil
	}

	reg.handleQuasarConvEvent(context.Background(), quasarConvEvent{
		Event: "request",
		Kind:  "TextInput",
	})
	time.Sleep(40 * time.Millisecond)

	mu.Lock()
	defer mu.Unlock()
	if len(volCalls) != 0 {
		t.Fatalf("expected empty TextInput not to duck, got volCalls=%v", volCalls)
	}
}

func TestQuasarWatcherEmptyASRRestoresImmediatelyOnYandexRoute(t *testing.T) {
	reg := newTestDuckRegistry(t)
	reg.duck.minHold = 400 * time.Millisecond
	reg.duck.cancelHold = 15 * time.Millisecond
	var mu sync.Mutex
	var volCalls []string
	reg.soloistExec = func(_ context.Context, args ...string) (string, error) {
		if len(args) >= 2 && args[0] == "now" {
			return `{"status":"playing","volume":100}`, nil
		}
		if len(args) == 2 && args[0] == "volume" {
			mu.Lock()
			volCalls = append(volCalls, args[1])
			mu.Unlock()
			return "ok", nil
		}
		return "", nil
	}
	getCalls := func() []string {
		mu.Lock()
		defer mu.Unlock()
		out := make([]string, len(volCalls))
		copy(out, volCalls)
		return out
	}

	ctx := context.Background()
	reg.handleQuasarConvEvent(ctx, quasarConvEvent{Event: "request", Kind: "VoiceInput"})
	waitForVolumes(t, getCalls, 1, time.Second)

	start := time.Now()
	reg.handleQuasarConvEvent(ctx, quasarConvEvent{Event: "transcript", Kind: "AsrResult", Text: ""})
	reg.handleQuasarConvEvent(ctx, quasarConvEvent{Event: "route", Route: "yandex"})

	got := waitForVolumes(t, getCalls, 3, 250*time.Millisecond)
	if time.Since(start) >= 250*time.Millisecond {
		t.Fatalf("expected immediate restore on empty ASR + yandex route, took %v", time.Since(start))
	}
	want := []string{"50", "75", "100"}
	if !reflect.DeepEqual(got, want) {
		t.Fatalf("expected restore %v, got %v", want, got)
	}
}

func TestQuasarWatcherNonEmptyASRStillHoldsForYandexRoute(t *testing.T) {
	reg := newTestDuckRegistry(t)
	reg.duck.minHold = 120 * time.Millisecond
	reg.duck.cancelHold = 15 * time.Millisecond
	var mu sync.Mutex
	var volCalls []string
	reg.soloistExec = func(_ context.Context, args ...string) (string, error) {
		if len(args) >= 2 && args[0] == "now" {
			return `{"status":"playing","volume":100}`, nil
		}
		if len(args) == 2 && args[0] == "volume" {
			mu.Lock()
			volCalls = append(volCalls, args[1])
			mu.Unlock()
			return "ok", nil
		}
		return "", nil
	}
	getCalls := func() []string {
		mu.Lock()
		defer mu.Unlock()
		out := make([]string, len(volCalls))
		copy(out, volCalls)
		return out
	}

	ctx := context.Background()
	reg.handleQuasarConvEvent(ctx, quasarConvEvent{Event: "request", Kind: "VoiceInput"})
	waitForVolumes(t, getCalls, 1, time.Second)
	reg.handleQuasarConvEvent(ctx, quasarConvEvent{Event: "transcript", Kind: "AsrResult", Text: "Сделай тише"})
	reg.handleQuasarConvEvent(ctx, quasarConvEvent{Event: "route", Route: "yandex"})

	time.Sleep(55 * time.Millisecond)
	if got := getCalls(); !reflect.DeepEqual(got, []string{"50"}) {
		t.Fatalf("expected duck to hold for non-empty ASR yandex route, got %v", got)
	}
	got := waitForVolumes(t, getCalls, 3, time.Second)
	want := []string{"50", "75", "100"}
	if !reflect.DeepEqual(got, want) {
		t.Fatalf("expected restore %v, got %v", want, got)
	}
}
