package tools

import (
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"github.com/alexukenov/zhora_assistant/standalone/internal/config"
)

func TestParseSoloistLogAndSyncHistory(t *testing.T) {
	dir := t.TempDir()
	logFile := filepath.Join(dir, "soloist.log")
	content := strings.Join([]string{
		// Completed track (listened 90s >= 85s cap)
		`2026-12-23 05:00:00.100: playing spotify:track:5p4OjRDaSEDL9lNsSD67R9 "unforgettable memories" by "Øneheart" [0:00 / 2:30]`,
		`2026-12-23 05:00:30.100: playing spotify:track:5p4OjRDaSEDL9lNsSD67R9 "unforgettable memories" by "Øneheart" [0:30 / 2:30]`,
		`2026-12-23 05:01:00.100: playing spotify:track:5p4OjRDaSEDL9lNsSD67R9 "unforgettable memories" by "Øneheart" [1:00 / 2:30]`,
		`2026-12-23 05:01:30.100: playing spotify:track:5p4OjRDaSEDL9lNsSD67R9 "unforgettable memories" by "Øneheart" [1:30 / 2:30]`,
		// Skipped after 10s (ignored)
		`2026-12-23 05:02:00.100: playing spotify:track:0xFyqmaHX6IEE8PZ40Q4Ms "skipped" by "Artist X" [0:00 / 3:00]`,
		`2026-12-23 05:02:10.100: playing spotify:track:0xFyqmaHX6IEE8PZ40Q4Ms "skipped" by "Artist X" [0:10 / 3:00]`,
		// Seek jump must not count as listened duration (deltaAt=10 < deltaPos=120)
		`2026-12-23 05:03:00.100: playing spotify:track:3K4BvSwaEBJLD3oyqqmXxl "seeked" by "Antent" [0:00 / 3:00]`,
		`2026-12-23 05:03:10.100: playing spotify:track:3K4BvSwaEBJLD3oyqqmXxl "seeked" by "Antent" [2:00 / 3:00]`,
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
	if total != 1 {
		t.Fatalf("expected 1 completed play, got %d", total)
	}
	// Sync again -> deduplicated, still 1.
	total2, err := reg.SyncSpotifyHistory()
	if err != nil || total2 != 1 {
		t.Fatalf("expected idempotent sync=1, got %d err=%v", total2, err)
	}
	raw, err := os.ReadFile(filepath.Join(dir, spotifyHistoryFileName))
	if err != nil {
		t.Fatalf("history file missing: %v", err)
	}
	var store SpotifyHistoryStore
	if err := json.Unmarshal(raw, &store); err != nil {
		t.Fatalf("decode error: %v", err)
	}
	if len(store.Plays) != 1 || store.Plays[0].Artist != "Øneheart" || store.Plays[0].Seconds != 90 {
		t.Fatalf("unexpected plays: %+v", store.Plays)
	}
}

func TestSelectMixTracksWithHistoryAndColdStart(t *testing.T) {
	dir := t.TempDir()
	now := time.Now().Unix()

	spMock := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		q := r.URL.Query().Get("q")
		if strings.Contains(q, "Discovery One") {
			_ = json.NewEncoder(w).Encode(map[string]any{
				"tracks": map[string]any{
					"items": []map[string]any{{
						"name":    "Sunrise",
						"uri":     "spotify:track:1111111111111111111111",
						"artists": []map[string]any{{"name": "Discovery One"}},
						"album":   map[string]any{"release_date": "2026-10-01"},
					}},
				},
			})
			return
		}
		if strings.Contains(q, "genre:") {
			_ = json.NewEncoder(w).Encode(map[string]any{
				"tracks": map[string]any{
					"items": []map[string]any{
						{
							"name":    "Warm Beat",
							"uri":     "spotify:track:2222222222222222222222",
							"artists": []map[string]any{{"name": "Fresh Act"}},
							"album":   map[string]any{"release_date": "2026-09-01"},
						},
					},
				},
			})
			return
		}
		_ = json.NewEncoder(w).Encode(map[string]any{"tracks": map[string]any{"items": []any{}}})
	}))
	defer spMock.Close()

	dzMock := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		_ = json.NewEncoder(w).Encode(map[string]any{"data": []any{}})
	}))
	defer dzMock.Close()

	cfg := config.Default()
	cfg.DataDir = dir
	cfg.Spotify = config.SpotifyConfig{Enabled: true, ClientID: "id", ClientSecret: "sec"}
	reg := NewRegistry(cfg, func(time.Duration) *http.Client { return spMock.Client() }, func(time.Duration) *http.Client { return dzMock.Client() })
	reg.soloistLogPaths = []string{filepath.Join(dir, "missing.log")}
	reg.spotifyAPIBase = spMock.URL
	reg.deezerAPIBase = dzMock.URL
	reg.spToken = "tok"
	reg.spExpiry = time.Now().Add(time.Hour)

	// Seed history with Øneheart (2 days ago) and recently recommended artist to avoid.
	store := SpotifyHistoryStore{
		Plays: []ListeningRecord{
			{URI: "spotify:track:5p4OjRDaSEDL9lNsSD67R9", Started: now - 48*3600, Title: "unforgettable memories", Artist: "Øneheart", Seconds: 90},
			{URI: "spotify:track:3K4BvSwaEBJLD3oyqqmXxl", Started: now - 72*3600, Title: "hear your voice again", Artist: "Antent", Seconds: 95},
		},
		Recommended: []RecommendedRecord{
			{URI: "spotify:track:9999999999999999999999", Title: "old rec", Artist: "AvoidMe", RecommendedAt: now - 3600},
		},
	}
	if err := reg.saveHistoryLocked(store); err != nil {
		t.Fatal(err)
	}

	reg.SetCurator(func(ctx context.Context, sys, user string) (string, error) {
		if !strings.Contains(user, "Øneheart") || !strings.Contains(user, "AvoidMe") {
			t.Errorf("curator prompt missing history or avoid_artists: %s", user)
		}
		return `{"picks":[1],"similar":[["AvoidMe","old rec"],["Discovery One","Sunrise"]],"seed_artists":["Øneheart"],"genres":["electronic"]}`, nil
	})

	tracks, note, err := reg.selectMixTracks(context.Background(), MixIntent{Mode: "similar", Mood: "upbeat", Request: "для пробуждения"})
	if err != nil {
		t.Fatalf("selectMixTracks err: %v", err)
	}
	if len(tracks) < 2 {
		t.Fatalf("expected >=2 tracks (discovery + familiar), got %d (note=%s): %+v", len(tracks), note, tracks)
	}
	for _, tr := range tracks {
		if tr.Artist == "AvoidMe" {
			t.Fatalf("should filter avoid_artist, got %+v", tr)
		}
	}

	// Mode top returns real listened tracks sorted by days/count/seconds.
	top, _, err := reg.selectMixTracks(context.Background(), MixIntent{Mode: "top"})
	if err != nil || len(top) != 2 || top[0].Artist != "Antent" {
		t.Fatalf("unexpected top tracks: %+v err=%v", top, err)
	}

	// Cold start (empty history) still produces tracks via genre fallback.
	reg.music.historyMu.Lock()
	_ = reg.saveHistoryLocked(SpotifyHistoryStore{})
	reg.music.historyMu.Unlock()
	reg.SetCurator(nil)

	cold, coldNote, err := reg.selectMixTracks(context.Background(), MixIntent{Mode: "similar", Mood: "upbeat", Request: "включи бодрое"})
	if err != nil || len(cold) == 0 {
		t.Fatalf("cold start failed: tracks=%+v note=%s err=%v", cold, coldNote, err)
	}
}

func TestSpotifyPreflightAndFastPath(t *testing.T) {
	cfg := config.Default()
	cfg.DataDir = t.TempDir()
	cfg.Spotify = config.SpotifyConfig{Enabled: true, ClientID: "id", ClientSecret: "sec"}
	reg := NewRegistry(cfg, func(time.Duration) *http.Client { return http.DefaultClient }, func(time.Duration) *http.Client { return http.DefaultClient })

	var lastCmd atomic.Value
	reg.soloistExec = func(ctx context.Context, args ...string) (string, error) {
		lastCmd.Store(strings.Join(args, " "))
		if len(args) > 0 && args[0] == "now" {
			return `{"status":"playing","is_active":true}`, nil
		}
		return "ok", nil
	}

	// Control fast-path
	reply, ok := reg.TryLocalSpotifyFastPath(context.Background(), "стоп", "")
	if !ok || reply != "Остановил." {
		t.Fatalf("expected pause fast-path, got ok=%v reply=%q", ok, reply)
	}
	if lastCmd.Load() != "pause" {
		t.Fatalf("expected soloist pause, got %v", lastCmd.Load())
	}

	// Contextual "дальше" when playing
	reply, ok = reg.TryLocalSpotifyFastPath(context.Background(), "дальше", "")
	if !ok || reply != "Переключил." {
		t.Fatalf("expected next fast-path, got ok=%v reply=%q", ok, reply)
	}

	// Mix fast-path (should return immediately without calling LLM)
	reply, ok = reg.TryLocalSpotifyFastPath(context.Background(), "Включи что-нибудь для пробуждения весёленького", "")
	if !ok || reply != "Подбираю музыку." {
		t.Fatalf("expected mix fast-path, got ok=%v reply=%q", ok, reply)
	}

	// Duplicate mix suppressed while pending
	reply2, ok2 := reg.TryLocalSpotifyFastPath(context.Background(), "Включи что-нибудь для пробуждения весёленького", "")
	if !ok2 || (reply2 != "Ещё подбираю." && reply2 != "Подбираю музыку.") {
		t.Fatalf("unexpected duplicate mix response: ok=%v reply=%q", ok2, reply2)
	}

	// Explicit cancel works
	if !reg.CancelMusicJobs() {
		// Job might have already finished quickly with empty history/no token; just verify no panic.
	}

	// Not logged in preflight returns friendly instruction
	reg.markPreflightIssue("not_logged_in", "old")
	reg.soloistExec = func(ctx context.Context, args ...string) (string, error) {
		return "error: not logged in", os.ErrInvalid
	}
	pf := reg.SpotifyPreflight(context.Background(), true)
	if pf.OK || pf.Outcome != "not_logged_in" || !strings.Contains(pf.Error, "Spotify Connect") {
		t.Fatalf("unexpected preflight: %+v", pf)
	}
}

func TestShouldRedirectPlaylistToMix(t *testing.T) {
	if !ShouldRedirectPlaylistToMix("Включи что-нибудь для пробуждения", "playlist") {
		t.Fatal("expected generic wake request to redirect to mix")
	}
	if ShouldRedirectPlaylistToMix("Включи плейлист Lo-Fi Beats", "playlist") {
		t.Fatal("explicit playlist name must not redirect")
	}
	if ShouldRedirectPlaylistToMix("Включи Coldplay", "artist") {
		t.Fatal("artist search must not redirect")
	}
}

func TestParseSoloistLogImplicitFeedbackAndSkips(t *testing.T) {
	content := strings.Join([]string{
		`2026-12-23 09:00:00.000: volume changed to 50%`,
		// Super-like via volume boost (+20% while listening >=30s)
		`2026-12-23 09:00:10.000: playing spotify:track:1111111111111111111111 "vol song" by "Boost Artist" [0:00 / 3:00]`,
		`2026-12-23 09:00:25.000: volume changed to 70%`,
		`2026-12-23 09:00:40.000: playing spotify:track:1111111111111111111111 "vol song" by "Boost Artist" [0:30 / 3:00]`,
		`2026-12-23 09:01:10.000: playing spotify:track:1111111111111111111111 "vol song" by "Boost Artist" [1:00 / 3:00]`,
		`2026-12-23 09:01:40.000: playing spotify:track:1111111111111111111111 "vol song" by "Boost Artist" [1:30 / 3:00]`,
		// Fast skip (10s listened of 3:00 track)
		`2026-12-23 09:02:00.000: playing spotify:track:2222222222222222222222 "meh" by "Skip Artist" [0:00 / 3:00]`,
		`2026-12-23 09:02:10.000: playing spotify:track:2222222222222222222222 "meh" by "Skip Artist" [0:10 / 3:00]`,
		// Next track finishes >=90% -> super-like
		`2026-12-23 09:02:15.000: playing spotify:track:3333333333333333333333 "loved" by "Full Artist" [0:00 / 1:40]`,
		`2026-12-23 09:02:45.000: playing spotify:track:3333333333333333333333 "loved" by "Full Artist" [0:30 / 1:40]`,
		`2026-12-23 09:03:15.000: playing spotify:track:3333333333333333333333 "loved" by "Full Artist" [1:00 / 1:40]`,
		`2026-12-23 09:03:45.000: playing spotify:track:3333333333333333333333 "loved" by "Full Artist" [1:30 / 1:40]`,
	}, "\n")

	plays, skips := parseSoloistLog(strings.NewReader(content), time.UTC)
	if len(plays) != 2 {
		t.Fatalf("expected 2 plays, got %d: %+v", len(plays), plays)
	}
	for _, p := range plays {
		if p.Rating != 2 {
			t.Fatalf("expected super-like rating=2 for %q, got %+v", p.Title, p)
		}
		if p.TimeSlot != "morning" {
			t.Fatalf("expected morning slot for %q, got %s", p.Title, p.TimeSlot)
		}
	}
	if len(skips) != 1 || skips[0].Artist != "Skip Artist" {
		t.Fatalf("expected 1 skip for Skip Artist, got %+v", skips)
	}
}

func TestSyncSpotifyLibraryAndColdStartTaste(t *testing.T) {
	dir := t.TempDir()
	authMock := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		_ = json.NewEncoder(w).Encode(map[string]any{"access_token": "user_tok", "expires_in": 3600})
	}))
	defer authMock.Close()

	spMock := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/v1/me/top/artists":
			_ = json.NewEncoder(w).Encode(map[string]any{"items": []map[string]any{{"name": "Bonobo"}}})
		case "/v1/me/top/tracks":
			_ = json.NewEncoder(w).Encode(map[string]any{
				"items": []map[string]any{{
					"name":    "Kerala",
					"uri":     "spotify:track:4444444444444444444444",
					"artists": []map[string]any{{"name": "Bonobo"}},
				}},
			})
		case "/v1/me/tracks":
			_ = json.NewEncoder(w).Encode(map[string]any{
				"items": []map[string]any{{
					"track": map[string]any{
						"name":    "Cirrus",
						"uri":     "spotify:track:5555555555555555555555",
						"artists": []map[string]any{{"name": "Bonobo"}},
					},
				}},
			})
		default:
			_ = json.NewEncoder(w).Encode(map[string]any{"tracks": map[string]any{"items": []any{}}})
		}
	}))
	defer spMock.Close()

	cfg := config.Default()
	cfg.DataDir = dir
	cfg.Spotify = config.SpotifyConfig{Enabled: true, ClientID: "id", ClientSecret: "sec", RefreshToken: "rt"}
	reg := NewRegistry(cfg, func(time.Duration) *http.Client { return spMock.Client() }, func(time.Duration) *http.Client { return spMock.Client() })
	reg.spotifyAuthURL = authMock.URL
	reg.spotifyAPIBase = spMock.URL
	reg.soloistLogPaths = []string{filepath.Join(dir, "missing.log")}

	if err := reg.SyncSpotifyLibrary(context.Background()); err != nil {
		t.Fatalf("SyncSpotifyLibrary err: %v", err)
	}
	reg.music.historyMu.Lock()
	store := reg.loadHistoryLocked()
	reg.music.historyMu.Unlock()
	if store.Library == nil || len(store.Library.TopShortArt) == 0 || len(store.Library.LikedTracks) != 1 {
		t.Fatalf("unexpected library snapshot: %+v", store.Library)
	}

	// Empty local plays -> candidates and top still populated from OAuth Library!
	cands, _, _, _, _ := buildHistoryCandidates(store, 10)
	if len(cands) == 0 || cands[0].Artist != "Bonobo" {
		t.Fatalf("expected OAuth library candidate Bonobo, got %+v", cands)
	}
	top := pickTopTracksFromStore(store, 0, 5)
	if len(top) == 0 || top[0].Artist != "Bonobo" {
		t.Fatalf("expected top from OAuth library, got %+v", top)
	}
}

func TestRefreshTasteDNAAndDayContext(t *testing.T) {
	dir := t.TempDir()
	now := time.Now().Unix()
	cfg := config.Default()
	cfg.DataDir = dir
	cfg.Assistant.City = ""
	cfg.Spotify = config.SpotifyConfig{Enabled: true, ClientID: "id", ClientSecret: "sec"}
	reg := NewRegistry(cfg, func(time.Duration) *http.Client { return http.DefaultClient }, func(time.Duration) *http.Client { return http.DefaultClient })

	store := SpotifyHistoryStore{
		Plays: []ListeningRecord{
			{URI: "spotify:track:1111111111111111111111", Started: now - 3600, Title: "A", Artist: "Øneheart", Seconds: 90, TimeSlot: "morning", Rating: 2},
			{URI: "spotify:track:2222222222222222222222", Started: now - 7200, Title: "B", Artist: "Antent", Seconds: 90, TimeSlot: "morning"},
			{URI: "spotify:track:3333333333333333333333", Started: now - 10800, Title: "C", Artist: "Bonjr", Seconds: 90, TimeSlot: "day"},
			{URI: "spotify:track:4444444444444444444444", Started: now - 14400, Title: "D", Artist: "Nuages", Seconds: 90, TimeSlot: "evening"},
			{URI: "spotify:track:5555555555555555555555", Started: now - 18000, Title: "E", Artist: "Tycho", Seconds: 90, TimeSlot: "morning"},
		},
	}
	if err := reg.saveHistoryLocked(store); err != nil {
		t.Fatal(err)
	}

	reg.SetCurator(func(ctx context.Context, sys, user string) (string, error) {
		return `{"clusters":[{"name":"Ambient Focus","mood":"calm","time_slots":["day"],"artists":["Bonjr"],"genres":["ambient"]},{"name":"Morning Electronic","mood":"upbeat","time_slots":["morning"],"artists":["Tycho"],"genres":["electronic"]}],"evergreen_artists":["Øneheart"],"disliked_artists":[],"summary":"ambient & electronic"}`, nil
	})
	if err := reg.RefreshTasteDNA(context.Background(), true); err != nil {
		t.Fatalf("RefreshTasteDNA err: %v", err)
	}
	dna := reg.loadTasteDNA()
	if dna == nil || len(dna.Clusters) != 2 {
		t.Fatalf("unexpected taste DNA: %+v", dna)
	}
	dc := reg.buildDayContext(context.Background())
	if dc.TimeSlot == "" || dc.DayOfWeek == "" {
		t.Fatalf("unexpected day context: %+v", dc)
	}

	// Fresh Taste DNA must still regenerate when OAuth Library is newer than existing DNA.
	store.Library = &SpotifyLibrarySnapshot{
		SyncedAt:    dna.UpdatedAt + 10,
		TopShortArt: []string{"Tycho", "Bonobo"},
	}
	if err := reg.saveHistoryLocked(store); err != nil {
		t.Fatal(err)
	}
	var refreshed atomic.Bool
	reg.SetCurator(func(ctx context.Context, sys, user string) (string, error) {
		refreshed.Store(true)
		return `{"clusters":[{"name":"Updated Cluster","mood":"upbeat","time_slots":["morning"],"artists":["Bonobo"],"genres":["electronic"]}],"evergreen_artists":["Bonobo"],"disliked_artists":[],"summary":"updated"}`, nil
	})
	if err := reg.RefreshTasteDNA(context.Background(), false); err != nil {
		t.Fatalf("RefreshTasteDNA libNewer err: %v", err)
	}
	if !refreshed.Load() {
		t.Fatal("expected Taste DNA to refresh when OAuth library is newer")
	}
	dna2 := reg.loadTasteDNA()
	if dna2 == nil || dna2.Clusters[0].Name != "Updated Cluster" {
		t.Fatalf("expected updated DNA cluster, got %+v", dna2)
	}
}

func TestOrderByEnergyArc(t *testing.T) {
	tracks := []musicTrack{
		{URI: "1", Title: "Fast", BPM: 132},
		{URI: "2", Title: "Slow", BPM: 90},
		{URI: "3", Title: "Mid", BPM: 112},
	}
	up := orderByEnergyArc(tracks, MixIntent{Mood: "upbeat"})
	if up[0].BPM != 90 || up[2].BPM != 132 {
		t.Fatalf("expected ascending BPM for upbeat, got %+v", up)
	}
	calm := orderByEnergyArc(tracks, MixIntent{Mood: "calm"})
	if calm[0].BPM != 132 || calm[2].BPM != 90 {
		t.Fatalf("expected descending BPM for calm, got %+v", calm)
	}
}

func TestAutoPivotOnTwoConsecutiveSkips(t *testing.T) {
	cfg := config.Default()
	cfg.DataDir = t.TempDir()
	cfg.Spotify = config.SpotifyConfig{Enabled: true, ClientID: "id", ClientSecret: "sec"}
	reg := NewRegistry(cfg, func(time.Duration) *http.Client { return http.DefaultClient }, func(time.Duration) *http.Client { return http.DefaultClient })
	reg.soloistExec = func(ctx context.Context, args ...string) (string, error) {
		return `{"status":"playing","is_active":true}`, nil
	}

	reg.setActiveSession(MixIntent{Mode: "similar", Mood: "upbeat", Request: "бодрое"}, musicTrack{URI: "spotify:track:1111111111111111111111", Title: "T1", Artist: "BadOne"})
	reg.onSpotifyNextControl(context.Background())
	reg.music.mu.Lock()
	if reg.music.consecutiveSkips != 1 {
		t.Fatalf("expected 1 skip, got %d", reg.music.consecutiveSkips)
	}
	reg.music.sessionCurrent = musicTrack{URI: "spotify:track:2222222222222222222222", Title: "T2", Artist: "BadTwo"}
	reg.music.sessionStartedAt = time.Now()
	reg.music.mu.Unlock()

	reg.onSpotifyNextControl(context.Background())
	reg.music.mu.Lock()
	skips := reg.music.consecutiveSkips
	skipped := append([]string(nil), reg.music.sessionSkippedArtists...)
	reg.music.mu.Unlock()
	if skips != 0 {
		t.Fatalf("expected counter reset after auto-pivot, got %d", skips)
	}
	if len(skipped) != 2 {
		t.Fatalf("expected 2 skipped artists tracked, got %v", skipped)
	}
	reg.CancelMusicJobs()
}

func TestFastPathDoesNotHijackSpecificFavoriteSongOrLyrics(t *testing.T) {
	cfg := config.Default()
	cfg.DataDir = t.TempDir()
	cfg.Spotify = config.SpotifyConfig{Enabled: true, ClientID: "id", ClientSecret: "sec"}
	reg := NewRegistry(cfg, func(time.Duration) *http.Client { return http.DefaultClient }, func(time.Duration) *http.Client { return http.DefaultClient })
	reg.soloistExec = func(ctx context.Context, args ...string) (string, error) {
		return `{"status":"playing","is_active":true}`, nil
	}

	shouldSkip := []string{
		"Включи мою любимую песню where is my love",
		"Включи мне новые песни billie eilish",
		"Найди песню где поётся тихие дни зовут меня до луны",
	}
	for _, phrase := range shouldSkip {
		if reply, ok := reg.TryLocalSpotifyFastPath(context.Background(), phrase, ""); ok {
			t.Fatalf("fast-path should NOT hijack %q, got reply=%q", phrase, reply)
		}
	}

	shouldHit := []string{
		"Включи мою любимую музыку",
		"Давай что я часто слушаю",
	}
	for _, phrase := range shouldHit {
		if _, ok := reg.TryLocalSpotifyFastPath(context.Background(), phrase, ""); !ok {
			t.Fatalf("expected fast-path hit for %q", phrase)
		}
		reg.CancelMusicJobs()
	}
}

func TestSpotifySearchRejectsUnrelatedRemixAndPicksOriginal(t *testing.T) {
	var mode atomic.Int32
	spMock := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if mode.Load() == 0 {
			_ = json.NewEncoder(w).Encode(map[string]any{
				"tracks": map[string]any{
					"items": []map[string]any{
						{
							"name":       "Люби меня долго - Remix",
							"uri":        "spotify:track:1111111111111111111111",
							"artists":    []map[string]any{{"name": "DJ X"}},
							"popularity": 80,
						},
						{
							"name":       "Конь",
							"uri":        "spotify:track:2222222222222222222222",
							"artists":    []map[string]any{{"name": "Любэ"}},
							"popularity": 60,
						},
					},
				},
			})
			return
		}
		_ = json.NewEncoder(w).Encode(map[string]any{
			"tracks": map[string]any{
				"items": []map[string]any{
					{
						"name":       "Люби меня долго - Remix",
						"uri":        "spotify:track:1111111111111111111111",
						"artists":    []map[string]any{{"name": "DJ X"}},
						"popularity": 80,
					},
				},
			},
		})
	}))
	defer spMock.Close()

	cfg := config.Default()
	cfg.DataDir = t.TempDir()
	cfg.Spotify = config.SpotifyConfig{Enabled: true, ClientID: "id", ClientSecret: "sec"}
	reg := NewRegistry(cfg, func(time.Duration) *http.Client { return spMock.Client() }, func(time.Duration) *http.Client { return spMock.Client() })
	reg.spotifyAPIBase = spMock.URL
	reg.spToken = "tok"
	reg.spExpiry = time.Now().Add(time.Hour)

	var played atomic.Value
	reg.soloistExec = func(ctx context.Context, args ...string) (string, error) {
		if len(args) >= 2 && args[0] == "play" {
			played.Store(args[1])
		}
		return `{"status":"playing","is_active":true}`, nil
	}

	res := reg.spotifyPlaySearchWithContext(context.Background(), "Любэ Конь оригинал", "track", "", "Любэ Конь оригинал")
	if ok, _ := res["ok"].(bool); !ok || played.Load() != "spotify:track:2222222222222222222222" {
		t.Fatalf("expected original Любэ Конь, got res=%v played=%v", res, played.Load())
	}

	mode.Store(1)
	played.Store("")
	res2 := reg.spotifyPlaySearchWithContext(context.Background(), "Любэ Конь", "track", "", "Любэ Конь")
	if ok, _ := res2["ok"].(bool); ok || played.Load() != "" {
		t.Fatalf("expected unrelated remix rejected, got res=%v played=%v", res2, played.Load())
	}
}

func TestSpotifySearchASRTypoRewrite(t *testing.T) {
	spMock := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		q := r.URL.Query().Get("q")
		if strings.Contains(q, "Dove Ellis") && strings.Contains(q, "Pale Song") {
			_ = json.NewEncoder(w).Encode(map[string]any{
				"tracks": map[string]any{
					"items": []map[string]any{{
						"name":    "Pale Song",
						"uri":     "spotify:track:3333333333333333333333",
						"artists": []map[string]any{{"name": "Dove Ellis"}},
					}},
				},
			})
			return
		}
		_ = json.NewEncoder(w).Encode(map[string]any{
			"tracks": map[string]any{
				"items": []map[string]any{{
					"name":    "Crystal Palace",
					"uri":     "spotify:track:4444444444444444444444",
					"artists": []map[string]any{{"name": "Other Band"}},
				}},
			},
		})
	}))
	defer spMock.Close()

	cfg := config.Default()
	cfg.DataDir = t.TempDir()
	cfg.Spotify = config.SpotifyConfig{Enabled: true, ClientID: "id", ClientSecret: "sec"}
	reg := NewRegistry(cfg, func(time.Duration) *http.Client { return spMock.Client() }, func(time.Duration) *http.Client { return spMock.Client() })
	reg.spotifyAPIBase = spMock.URL
	reg.spToken = "tok"
	reg.spExpiry = time.Now().Add(time.Hour)
	reg.SetCurator(func(ctx context.Context, sys, user string) (string, error) {
		return `{"candidates":[{"artist":"Dove Ellis","title":"Pale Song","query":"Dove Ellis Pale Song","kind":"track"}]}`, nil
	})
	var played atomic.Value
	reg.soloistExec = func(ctx context.Context, args ...string) (string, error) {
		if len(args) >= 2 && args[0] == "play" {
			played.Store(args[1])
		}
		return `{"status":"playing","is_active":true}`, nil
	}

	res := reg.spotifyPlaySearchWithContext(context.Background(), "Dove Eivals Palace Song", "track", "", "Включи Dove Eivals Palace Song")
	if ok, _ := res["ok"].(bool); !ok || played.Load() != "spotify:track:3333333333333333333333" {
		t.Fatalf("expected ASR rewrite to play Pale Song, got res=%v played=%v", res, played.Load())
	}
}

func TestSpotifySearchNewestByArtist(t *testing.T) {
	spMock := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		typ := r.URL.Query().Get("type")
		if typ == "artist" {
			_ = json.NewEncoder(w).Encode(map[string]any{
				"artists": map[string]any{
					"items": []map[string]any{{"name": "Billie Eilish", "uri": "spotify:artist:1"}},
				},
			})
			return
		}
		_ = json.NewEncoder(w).Encode(map[string]any{
			"tracks": map[string]any{
				"items": []map[string]any{
					{
						"name":    "BILLIE EILLISH",
						"uri":     "spotify:track:5555555555555555555555",
						"artists": []map[string]any{{"name": "Armani White"}},
						"album":   map[string]any{"release_date": "2022-05-01"},
					},
					{
						"name":    "Older Track",
						"uri":     "spotify:track:6666666666666666666666",
						"artists": []map[string]any{{"name": "Billie Eilish"}},
						"album":   map[string]any{"release_date": "2021-07-30"},
					},
					{
						"name":    "Newest Track",
						"uri":     "spotify:track:7777777777777777777777",
						"artists": []map[string]any{{"name": "Billie Eilish"}},
						"album":   map[string]any{"release_date": "2024-05-17"},
					},
				},
			},
		})
	}))
	defer spMock.Close()

	cfg := config.Default()
	cfg.DataDir = t.TempDir()
	cfg.Spotify = config.SpotifyConfig{Enabled: true, ClientID: "id", ClientSecret: "sec"}
	reg := NewRegistry(cfg, func(time.Duration) *http.Client { return spMock.Client() }, func(time.Duration) *http.Client { return spMock.Client() })
	reg.spotifyAPIBase = spMock.URL
	reg.spToken = "tok"
	reg.spExpiry = time.Now().Add(time.Hour)
	var played atomic.Value
	reg.soloistExec = func(ctx context.Context, args ...string) (string, error) {
		if len(args) >= 2 && args[0] == "play" {
			played.Store(args[1])
		}
		return `{"status":"playing","is_active":true}`, nil
	}

	res := reg.spotifyPlaySearchWithContext(context.Background(), "Billie Eilish new songs", "track", "newest", "включи мне новые песни billie eilish")
	if ok, _ := res["ok"].(bool); !ok || played.Load() != "spotify:track:7777777777777777777777" {
		t.Fatalf("expected 2024 Billie Eilish track, got res=%v played=%v", res, played.Load())
	}
	reg.CancelMusicJobs()
}

func TestSpotifyFindByLyricsMultiSource(t *testing.T) {
	lrcMock := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		_ = json.NewEncoder(w).Encode([]any{})
	}))
	defer lrcMock.Close()

	ytMock := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		_, _ = w.Write([]byte(`{"videoRenderer":{"title":{"runs":[{"text":"Dove Ellis - PALE SONG (Lyrics)"}]},"detailedMetadataSnippets":[{"snippetText":{"runs":[{"text":"a shadow and a fire, the night has many fingers"}]}}]}}`))
	}))
	defer ytMock.Close()

	ddgMock := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.WriteHeader(http.StatusAccepted)
	}))
	defer ddgMock.Close()

	itunesMock := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		_ = json.NewEncoder(w).Encode(map[string]any{"results": []any{}})
	}))
	defer itunesMock.Close()

	spMock := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		_ = json.NewEncoder(w).Encode(map[string]any{
			"tracks": map[string]any{
				"items": []map[string]any{{
					"name":    "Pale Song",
					"uri":     "spotify:track:8888888888888888888888",
					"artists": []map[string]any{{"name": "Dove Ellis"}},
				}},
			},
		})
	}))
	defer spMock.Close()

	cfg := config.Default()
	cfg.DataDir = t.TempDir()
	cfg.Spotify = config.SpotifyConfig{Enabled: true, ClientID: "id", ClientSecret: "sec"}
	reg := NewRegistry(cfg, func(time.Duration) *http.Client { return spMock.Client() }, func(time.Duration) *http.Client { return spMock.Client() })
	reg.lrclibBaseURL = lrcMock.URL
	reg.youtubeBaseURL = ytMock.URL
	reg.ddgBaseURL = ddgMock.URL
	reg.itunesBaseURL = itunesMock.URL
	reg.spotifyAPIBase = spMock.URL
	reg.spToken = "tok"
	reg.spExpiry = time.Now().Add(time.Hour)

	var sawYTHit atomic.Bool
	reg.SetCurator(func(ctx context.Context, sys, user string) (string, error) {
		if strings.Contains(sys, "помог") {
			return `{"cleaned_lyrics":"a shadow and a fire the night has many fingers","direct_guesses":[],"search_queries":["night has many fingers"],"possible_titles":["pale song"]}`, nil
		}
		if strings.Contains(user, "Dove Ellis - PALE SONG (Lyrics)") {
			sawYTHit.Store(true)
		}
		return `{"candidates":[{"artist":"Dove Ellis","title":"Pale Song","reason":"youtube lyrics"}]}`, nil
	})
	var played atomic.Value
	reg.soloistExec = func(ctx context.Context, args ...string) (string, error) {
		if len(args) >= 2 && args[0] == "play" {
			played.Store(args[1])
		}
		return `{"status":"playing","is_active":true}`, nil
	}

	res := reg.findSongByLyrics(context.Background(), LyricsRequest{Lyrics: "a shallow and a fire the night has many fingers"}, true)
	if !sawYTHit.Load() {
		t.Fatal("expected resolver to receive YouTube lyrics hit")
	}
	if ok, _ := res["ok"].(bool); !ok || played.Load() != "spotify:track:8888888888888888888888" {
		t.Fatalf("expected Dove Ellis - Pale Song played, got res=%v played=%v", res, played.Load())
	}
}

func TestLyricsFastPathImmediatePlayAndNotInSpotify(t *testing.T) {
	spMock := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		q := r.URL.Query().Get("q")
		if strings.Contains(q, "Dove Ellis") {
			_ = json.NewEncoder(w).Encode(map[string]any{
				"tracks": map[string]any{
					"items": []map[string]any{{
						"name":    "Pale Song",
						"uri":     "spotify:track:8888888888888888888888",
						"artists": []map[string]any{{"name": "Dove Ellis"}},
					}},
				},
			})
			return
		}
		if strings.Contains(q, "Не валяй дурака") {
			_ = json.NewEncoder(w).Encode(map[string]any{
				"tracks": map[string]any{
					"items": []map[string]any{{
						"name":    "Не валяй дурака",
						"uri":     "spotify:track:9999999999999999999999",
						"artists": []map[string]any{{"name": "Драгни"}},
					}},
				},
			})
			return
		}
		_ = json.NewEncoder(w).Encode(map[string]any{"tracks": map[string]any{"items": []any{}}})
	}))
	defer spMock.Close()

	emptyMock := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if strings.HasPrefix(r.URL.Path, "/api/search") {
			_, _ = w.Write([]byte(`[]`))
			return
		}
		if strings.HasPrefix(r.URL.Path, "/search") {
			_, _ = w.Write([]byte(`{"results":[]}`))
			return
		}
		w.WriteHeader(http.StatusOK)
	}))
	defer emptyMock.Close()

	cfg := config.Default()
	cfg.DataDir = t.TempDir()
	cfg.Spotify = config.SpotifyConfig{Enabled: true, ClientID: "id", ClientSecret: "sec"}
	reg := NewRegistry(cfg, func(time.Duration) *http.Client { return spMock.Client() }, func(time.Duration) *http.Client { return spMock.Client() })
	reg.spotifyAPIBase = spMock.URL
	reg.lrclibBaseURL = emptyMock.URL
	reg.youtubeBaseURL = emptyMock.URL
	reg.ddgBaseURL = emptyMock.URL
	reg.itunesBaseURL = emptyMock.URL
	reg.spToken = "tok"
	reg.spExpiry = time.Now().Add(time.Hour)

	var curatorCalls atomic.Int32
	reg.SetCurator(func(ctx context.Context, sys, user string) (string, error) {
		curatorCalls.Add(1)
		return `{}`, nil
	})
	var played atomic.Value
	reg.soloistExec = func(ctx context.Context, args ...string) (string, error) {
		if len(args) >= 2 && args[0] == "play" {
			played.Store(args[1])
		}
		return `{"status":"playing","is_active":true}`, nil
	}

	// Case 1: High-confidence song present in Spotify -> immediate play with 0 curator calls.
	ok, outcome, msg := reg.StartSpotifyLyricsVoice(context.Background(), LyricsRequest{
		Lyrics:            "a shadow and a fire",
		GuessedArtist:     "Dove Ellis",
		GuessedTitle:      "Pale Song",
		GuessedConfidence: "high",
	}, 2*time.Second)
	if !ok || outcome != "confirmed" || !strings.Contains(msg, "Включил Dove Ellis — Pale Song") {
		t.Fatalf("expected immediate lyrics play, got ok=%v outcome=%s msg=%q", ok, outcome, msg)
	}
	if curatorCalls.Load() != 0 {
		t.Fatalf("expected 0 curator calls on fast-path A, got %d", curatorCalls.Load())
	}

	// Case 2: High-confidence song NOT in Spotify -> returns exact explanation quickly and rejects partial title match (Драгни).
	played.Store("")
	ok2, outcome2, msg2 := reg.StartSpotifyLyricsVoice(context.Background(), LyricsRequest{
		Lyrics:            "не валяй дурака америка",
		GuessedArtist:     "Любэ",
		GuessedTitle:      "Не валяй дурака, Америка",
		GuessedConfidence: "high",
	}, 2*time.Second)
	if ok2 || outcome2 != "not_in_spotify" || !strings.Contains(msg2, "Любэ") || !strings.Contains(msg2, "нет в Spotify") {
		t.Fatalf("expected not_in_spotify, got ok=%v outcome=%s msg=%q", ok2, outcome2, msg2)
	}
	if played.Load() != "" {
		t.Fatalf("must not play partial wrong track (Драгни), got %v", played.Load())
	}

	// Case 3: Follow-up "Так ты нашёл" answers directly from lastJobStatus.
	reply, handled := reg.TryLocalSpotifyFastPath(context.Background(), "Так ты нашёл", "")
	if !handled || !strings.Contains(reply, "Любэ") || !strings.Contains(reply, "нет в Spotify") {
		t.Fatalf("expected status fast-path reply, got handled=%v reply=%q", handled, reply)
	}
}

func TestLyricsFastPathWrongHighConfGuessFallsThroughToSearch(t *testing.T) {
	spMock := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		q := r.URL.Query().Get("q")
		if strings.Contains(q, "опавший") {
			_ = json.NewEncoder(w).Encode(map[string]any{
				"tracks": map[string]any{
					"items": []map[string]any{{
						"name":    "Клён ты мой опавший",
						"uri":     "spotify:track:2222222222222222222222",
						"artists": []map[string]any{{"name": "Романс"}},
					}},
				},
			})
			return
		}
		if strings.Contains(q, "Синяя птица") || strings.Contains(q, "Клён") {
			_ = json.NewEncoder(w).Encode(map[string]any{
				"tracks": map[string]any{
					"items": []map[string]any{{
						"name":    "Клён",
						"uri":     "spotify:track:1111111111111111111111",
						"artists": []map[string]any{{"name": "ВИА «Синяя птица»"}},
					}},
				},
			})
			return
		}
		_ = json.NewEncoder(w).Encode(map[string]any{"tracks": map[string]any{"items": []any{}}})
	}))
	defer spMock.Close()

	ytMock := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		_, _ = w.Write([]byte(`{"videoRenderer":{"title":{"runs":[{"text":"ВИА Синяя птица - Клён (Текст песни)"}]},"detailedMetadataSnippets":[{"snippetText":{"runs":[{"text":"там где клён шумит над речной волной"}]}}]}}`))
	}))
	defer ytMock.Close()

	emptyMock := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if strings.HasPrefix(r.URL.Path, "/api/search") {
			_, _ = w.Write([]byte(`[]`))
			return
		}
		if strings.HasPrefix(r.URL.Path, "/search") {
			_, _ = w.Write([]byte(`{"results":[]}`))
			return
		}
		w.WriteHeader(http.StatusOK)
	}))
	defer emptyMock.Close()

	cfg := config.Default()
	cfg.DataDir = t.TempDir()
	cfg.Spotify = config.SpotifyConfig{Enabled: true, ClientID: "id", ClientSecret: "sec"}
	reg := NewRegistry(cfg, func(time.Duration) *http.Client { return spMock.Client() }, func(time.Duration) *http.Client { return spMock.Client() })
	reg.spotifyAPIBase = spMock.URL
	reg.youtubeBaseURL = ytMock.URL
	reg.lrclibBaseURL = emptyMock.URL
	reg.ddgBaseURL = emptyMock.URL
	reg.itunesBaseURL = emptyMock.URL
	reg.spToken = "tok"
	reg.spExpiry = time.Now().Add(time.Hour)

	var sawCatalogMiss, sawYouTubeHit atomic.Bool
	reg.SetCurator(func(ctx context.Context, sys, user string) (string, error) {
		if strings.Contains(sys, "музыкальный эксперт") {
			return `{"cleaned_lyrics":"там где клён шумит над речной волной","direct_guesses":[],"search_queries":["там где клён шумит"],"possible_titles":["клён"]}`, nil
		}
		if strings.Contains(user, `"catalog_miss":true`) {
			sawCatalogMiss.Store(true)
		}
		if strings.Contains(user, "ВИА Синяя птица - Клён (Текст песни)") {
			sawYouTubeHit.Store(true)
		}
		return `{"candidates":[{"artist":"Синяя птица","title":"Клён","reason":"youtube exact match"}]}`, nil
	})

	var played atomic.Value
	reg.soloistExec = func(ctx context.Context, args ...string) (string, error) {
		if len(args) >= 2 && args[0] == "play" {
			played.Store(args[1])
		}
		return `{"status":"playing","is_active":true}`, nil
	}

	ok, outcome, msg := reg.StartSpotifyLyricsVoice(context.Background(), LyricsRequest{
		Lyrics:            "там где клен шумит под речной волной говорили мы о любви с тобой",
		GuessedArtist:     "Синяя птица",
		GuessedTitle:      "Клён ты мой опавший",
		GuessedConfidence: "high",
	}, 3*time.Second)
	if !ok || outcome != "confirmed" {
		t.Fatalf("expected fallthrough search to confirm real song, got ok=%v outcome=%s msg=%q", ok, outcome, msg)
	}
	if !sawCatalogMiss.Load() {
		t.Fatal("expected resolver payload to include catalog_miss:true for failed fast-path guess")
	}
	if !sawYouTubeHit.Load() {
		t.Fatal("expected fallthrough search to query YouTube and pass hit to resolver")
	}
	if played.Load() != "spotify:track:1111111111111111111111" {
		t.Fatalf("expected real track ВИА «Синяя птица» - Клён to play (not distractor alt-artist), got %v", played.Load())
	}
}

func TestCancelLyricsSearchFastPath(t *testing.T) {
	cfg := config.Default()
	cfg.DataDir = t.TempDir()
	cfg.Spotify = config.SpotifyConfig{Enabled: true, ClientID: "id", ClientSecret: "sec"}
	reg := NewRegistry(cfg, func(time.Duration) *http.Client { return http.DefaultClient }, func(time.Duration) *http.Client { return http.DefaultClient })
	reg.setMusicJobStatus(MusicJobStatus{Tool: "spotify_find_by_lyrics", Request: "мы идем с конем", State: "running"})

	reply, handled := reg.TryLocalSpotifyFastPath(context.Background(), "Ничего не ищи", "")
	if !handled || reply != "Хорошо, остановил поиск." {
		t.Fatalf("expected cancel search reply, got handled=%v reply=%q", handled, reply)
	}
	st := reg.getRecentMusicJobStatus(time.Minute)
	if st == nil || st.State != "canceled" {
		t.Fatalf("expected canceled status, got %+v", st)
	}
}

func TestRecentMusicStatusPromptReflectsPlayedAndNotFound(t *testing.T) {
	cfg := config.Default()
	cfg.DataDir = t.TempDir()
	cfg.Spotify = config.SpotifyConfig{Enabled: true, ClientID: "id", ClientSecret: "sec"}
	reg := NewRegistry(cfg, func(time.Duration) *http.Client { return http.DefaultClient }, func(time.Duration) *http.Client { return http.DefaultClient })

	reg.setMusicJobStatus(MusicJobStatus{Tool: "spotify_find_by_lyrics", Request: "мы идем с конем", State: "played", Artist: "Хор Сретенского монастыря", Title: "Конь"})
	p1 := reg.RecentMusicStatusPrompt()
	if !strings.Contains(p1, "Хор Сретенского монастыря") || !strings.Contains(p1, "НЕ вызывай повторно") {
		t.Fatalf("unexpected played prompt: %s", p1)
	}

	reg.setMusicJobStatus(MusicJobStatus{Tool: "spotify_find_by_lyrics", Request: "не валяй дурака", State: "not_in_spotify", Artist: "Любэ", Title: "Не валяй дурака, Америка"})
	p2 := reg.RecentMusicStatusPrompt()
	if !strings.Contains(p2, "Любэ") || !strings.Contains(p2, "нет в Spotify") {
		t.Fatalf("unexpected not_in_spotify prompt: %s", p2)
	}
}

func TestArtistMatchesCyrillicLatinTransliteration(t *testing.T) {
	positives := [][2]string{
		{"Ленинград", "Leningrad"},
		{"Король и Шут", "Korol i Shut"},
		{"Мумий Тролль", "Mumiy Troll"},
		{"Кино", "Kino"},
		{"Земфира", "Zemfira"},
		{"Сплин", "Splean"},
		{"Макс Корж", "Max Korzh"},
		{"Молчат Дома", "Molchat Doma"},
		{"Виктор Цой", "Viktor Tsoi"},
		{"Любэ", "Lyube"},
		{"Руки Вверх", "Ruki Vverh"},
		{"Ария", "Aria"},
		{"Наутилус Помпилиус", "Nautilus Pompilius"},
		{"ДДТ", "DDT"},
		{"Би-2", "Bi-2"},
	}
	for _, p := range positives {
		if !artistMatches(p[0], []string{p[1]}) {
			t.Errorf("expected artistMatches(%q, [%q]) == true (ph=%q vs %q)", p[0], p[1], phoneticKey(p[0]), phoneticKey(p[1]))
		}
		if !artistMatches(p[1], []string{p[0]}) {
			t.Errorf("expected reverse artistMatches(%q, [%q]) == true", p[1], p[0])
		}
	}
	negatives := [][2]string{
		{"Любэ", "Драгни"},
		{"Ленинград", "Лехай"},
		{"Кино", "Кислота"},
	}
	for _, n := range negatives {
		if artistMatches(n[0], []string{n[1]}) {
			t.Errorf("expected artistMatches(%q, [%q]) == false", n[0], n[1])
		}
	}
}

func TestLyricsSearchMatchesLeningradAndKorolIShutAsOriginals(t *testing.T) {
	spMock := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		q := r.URL.Query().Get("q")
		if strings.Contains(q, "Папайя") || strings.Contains(q, "Ленинград") {
			_ = json.NewEncoder(w).Encode(map[string]any{
				"tracks": map[string]any{
					"items": []map[string]any{{
						"name":    "Папайя",
						"uri":     "spotify:track:6dKFaF8utXcIz9OVzeBqxG",
						"artists": []map[string]any{{"name": "Leningrad"}},
					}},
				},
			})
			return
		}
		if strings.Contains(q, "Прыгну со скалы") || strings.Contains(q, "Король и Шут") {
			_ = json.NewEncoder(w).Encode(map[string]any{
				"tracks": map[string]any{
					"items": []map[string]any{{
						"name":    "Прыгну со скалы",
						"uri":     "spotify:track:4ciLLvGOnY1kJtQFmbk5hO",
						"artists": []map[string]any{{"name": "Korol i Shut"}},
					}},
				},
			})
			return
		}
		_ = json.NewEncoder(w).Encode(map[string]any{"tracks": map[string]any{"items": []any{}}})
	}))
	defer spMock.Close()

	cfg := config.Default()
	cfg.DataDir = t.TempDir()
	cfg.Spotify = config.SpotifyConfig{Enabled: true, ClientID: "id", ClientSecret: "sec"}
	reg := NewRegistry(cfg, func(time.Duration) *http.Client { return spMock.Client() }, func(time.Duration) *http.Client { return spMock.Client() })
	reg.spotifyAPIBase = spMock.URL
	reg.spToken = "tok"
	reg.spExpiry = time.Now().Add(time.Hour)
	var played atomic.Value
	reg.soloistExec = func(ctx context.Context, args ...string) (string, error) {
		if len(args) >= 2 && args[0] == "play" {
			played.Store(args[1])
		}
		return `{"status":"playing","is_active":true}`, nil
	}

	ok1, out1, msg1 := reg.StartSpotifyLyricsVoice(context.Background(), LyricsRequest{
		Lyrics:            "тупая как папайя",
		GuessedArtist:     "Ленинград",
		GuessedTitle:      "Папайя",
		GuessedConfidence: "high",
	}, 2*time.Second)
	if !ok1 || out1 != "confirmed" || !strings.HasPrefix(msg1, "Включил ") || played.Load() != "spotify:track:6dKFaF8utXcIz9OVzeBqxG" {
		t.Fatalf("expected original Leningrad match, got ok=%v out=%s msg=%q played=%v", ok1, out1, msg1, played.Load())
	}

	played.Store("")
	ok2, out2, msg2 := reg.StartSpotifyLyricsVoice(context.Background(), LyricsRequest{
		Lyrics:            "прыгну со скалы",
		GuessedArtist:     "Король и Шут",
		GuessedTitle:      "Прыгну со скалы",
		GuessedConfidence: "high",
	}, 2*time.Second)
	if !ok2 || out2 != "confirmed" || !strings.HasPrefix(msg2, "Включил ") || played.Load() != "spotify:track:4ciLLvGOnY1kJtQFmbk5hO" {
		t.Fatalf("expected original Korol i Shut match, got ok=%v out=%s msg=%q played=%v", ok2, out2, msg2, played.Load())
	}
}

func TestSpotifySearchScoresCyrillicQueryForLatinArtist(t *testing.T) {
	spMock := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		_ = json.NewEncoder(w).Encode(map[string]any{
			"tracks": map[string]any{
				"items": []map[string]any{
					{
						"name":    "Группа крови",
						"uri":     "spotify:track:4iRg9tHDgmRPvv56IC46Pl",
						"artists": []map[string]any{{"name": "Kino"}},
					},
				},
			},
		})
	}))
	defer spMock.Close()

	cfg := config.Default()
	cfg.DataDir = t.TempDir()
	cfg.Spotify = config.SpotifyConfig{Enabled: true, ClientID: "id", ClientSecret: "sec"}
	reg := NewRegistry(cfg, func(time.Duration) *http.Client { return spMock.Client() }, func(time.Duration) *http.Client { return spMock.Client() })
	reg.spotifyAPIBase = spMock.URL
	reg.spToken = "tok"
	reg.spExpiry = time.Now().Add(time.Hour)
	var curatorCalls atomic.Int32
	reg.SetCurator(func(ctx context.Context, sys, user string) (string, error) {
		curatorCalls.Add(1)
		return `{}`, nil
	})
	var played atomic.Value
	reg.soloistExec = func(ctx context.Context, args ...string) (string, error) {
		if len(args) >= 2 && args[0] == "play" {
			played.Store(args[1])
		}
		return `{"status":"playing","is_active":true}`, nil
	}

	res := reg.spotifyPlaySearchWithContext(context.Background(), "Кино Группа крови", "track", "", "Включи Кино Группа крови")
	if ok, _ := res["ok"].(bool); !ok || played.Load() != "spotify:track:4iRg9tHDgmRPvv56IC46Pl" {
		t.Fatalf("expected Kino - Группа крови played, got res=%v played=%v", res, played.Load())
	}
	if curatorCalls.Load() != 0 {
		t.Fatalf("expected 0 ASR rewrite calls, got %d", curatorCalls.Load())
	}
}

func TestSearchStatusFastPathHandlesSkazhiKakNaydesh(t *testing.T) {
	cfg := config.Default()
	cfg.DataDir = t.TempDir()
	cfg.Spotify = config.SpotifyConfig{Enabled: true, ClientID: "id", ClientSecret: "sec"}
	reg := NewRegistry(cfg, func(time.Duration) *http.Client { return http.DefaultClient }, func(time.Duration) *http.Client { return http.DefaultClient })

	reg.setMusicJobStatus(MusicJobStatus{Tool: "spotify_find_by_lyrics", Request: "тону тону", State: "running"})
	reply, ok := reg.TryLocalSpotifyFastPath(context.Background(), "Скажи как найдешь", "")
	if !ok || reply != "Ещё ищу, пару секунд." {
		t.Fatalf("expected running status reply, got ok=%v reply=%q", ok, reply)
	}

	reg.setMusicJobStatus(MusicJobStatus{Tool: "spotify_find_by_lyrics", Request: "тону тону", State: "not_in_spotify", Artist: "Miyagi & Эндшпиль", Title: "Тону"})
	reply2, ok2 := reg.TryLocalSpotifyFastPath(context.Background(), "Ну как там", "")
	if !ok2 || !strings.Contains(reply2, "нет в Spotify") {
		t.Fatalf("expected not_in_spotify status reply, got ok=%v reply=%q", ok2, reply2)
	}
}

func TestSpotifySearchRejectsTikTokRemixAndMatchesGreedRenIzyan(t *testing.T) {
	var mode atomic.Int32
	spMock := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if mode.Load() == 0 {
			_ = json.NewEncoder(w).Encode(map[string]any{
				"tracks": map[string]any{
					"items": []map[string]any{{
						"name":       "greedy - TikTok Remix",
						"uri":        "spotify:track:1111111111111111111111",
						"artists":    []map[string]any{{"name": "Ren"}},
						"popularity": 85,
					}},
				},
			})
			return
		}
		_ = json.NewEncoder(w).Encode(map[string]any{
			"tracks": map[string]any{
				"items": []map[string]any{{
					"name":    "Изъян",
					"uri":     "spotify:track:2222222222222222222222",
					"artists": []map[string]any{{"name": "GritRen"}},
				}},
			},
		})
	}))
	defer spMock.Close()

	cfg := config.Default()
	cfg.DataDir = t.TempDir()
	cfg.Spotify = config.SpotifyConfig{Enabled: true, ClientID: "id", ClientSecret: "sec"}
	reg := NewRegistry(cfg, func(time.Duration) *http.Client { return spMock.Client() }, func(time.Duration) *http.Client { return spMock.Client() })
	reg.spotifyAPIBase = spMock.URL
	reg.spToken = "tok"
	reg.spExpiry = time.Now().Add(time.Hour)
	var played atomic.Value
	reg.soloistExec = func(ctx context.Context, args ...string) (string, error) {
		if len(args) >= 2 && args[0] == "play" {
			played.Store(args[1])
		}
		return `{"status":"playing","is_active":true}`, nil
	}

	// Case 1: Derivative remix rejected even when artist matches and title is prefix-similar.
	played.Store("")
	res := reg.spotifyPlaySearchWithContext(context.Background(), "Ren - Greed", "track", "", "Ren - Greed")
	if ok, _ := res["ok"].(bool); ok || played.Load() != "" {
		t.Fatalf("expected TikTok Remix rejected, got res=%v played=%v", res, played.Load())
	}

	// Case 2: Concatenated phonetic artist "greed ren" + exact title "изъян" matches GritRen — Изъян.
	mode.Store(1)
	played.Store("")
	res2 := reg.spotifyPlaySearchWithContext(context.Background(), "greed ren изъян", "track", "", "Нет это песня изъян greed ren")
	if ok, _ := res2["ok"].(bool); !ok || played.Load() != "spotify:track:2222222222222222222222" {
		t.Fatalf("expected GritRen — Изъян matched via concat phonetic check, got res=%v played=%v", res2, played.Load())
	}

	// Case 3: Cyrillic drop guard rejects "Ren - Greed" hallucination for "greed ren изъян".
	if keepsCyrillicQueryToken("greed ren изъян", "Ren Greed") {
		t.Fatal("expected keepsCyrillicQueryToken to reject dropped Cyrillic title")
	}
	if !keepsCyrillicQueryToken("greed ren изъян", "GritRen Изъян") {
		t.Fatal("expected keepsCyrillicQueryToken to accept preserved Cyrillic title")
	}
}

func TestSpotifyPrevDoublePressAndHistoryFallback(t *testing.T) {
	const (
		trackA = "spotify:track:1111111111111111111111"
		trackB = "spotify:track:2222222222222222222222"
	)

	// Case 1: position > 3s -> 1st prev rewinds to 0:00, 2nd prev steps back to trackA.
	t.Run("double_press_when_mid_track", func(t *testing.T) {
		cfg := config.Default()
		cfg.DataDir = t.TempDir()
		cfg.Spotify = config.SpotifyConfig{Enabled: true, ClientID: "id", ClientSecret: "sec"}
		reg := NewRegistry(cfg, func(time.Duration) *http.Client { return http.DefaultClient }, func(time.Duration) *http.Client { return http.DefaultClient })
		reg.music.prevCheckDelay = 5 * time.Millisecond

		var prevCalls atomic.Int32
		var playCalls atomic.Int32
		reg.soloistExec = func(ctx context.Context, args ...string) (string, error) {
			if len(args) > 0 && args[0] == "prev" {
				prevCalls.Add(1)
				return "ok", nil
			}
			if len(args) > 0 && args[0] == "play" {
				playCalls.Add(1)
				return "ok", nil
			}
			switch prevCalls.Load() {
			case 0:
				return `{"status":"playing","is_active":true,"item":{"uri":"` + trackB + `"},"position":{"position_ms":45000}}`, nil
			case 1:
				return `{"status":"playing","is_active":true,"item":{"uri":"` + trackB + `"},"position":{"position_ms":200}}`, nil
			default:
				return `{"status":"playing","is_active":true,"item":{"uri":"` + trackA + `"},"position":{"position_ms":0}}`, nil
			}
		}

		res := reg.spotifyControl(context.Background(), "prev")
		if ok, _ := res["ok"].(bool); !ok {
			t.Fatalf("expected ok=true, got %v", res)
		}
		if prevCalls.Load() != 2 || playCalls.Load() != 0 {
			t.Fatalf("expected 2 prev calls and 0 play fallback calls, got prev=%d play=%d", prevCalls.Load(), playCalls.Load())
		}
	})

	// Case 2: position <= 3s -> 1st prev already switches to trackA (no double-jump).
	t.Run("single_press_when_near_start", func(t *testing.T) {
		cfg := config.Default()
		cfg.DataDir = t.TempDir()
		cfg.Spotify = config.SpotifyConfig{Enabled: true, ClientID: "id", ClientSecret: "sec"}
		reg := NewRegistry(cfg, func(time.Duration) *http.Client { return http.DefaultClient }, func(time.Duration) *http.Client { return http.DefaultClient })
		reg.music.prevCheckDelay = 5 * time.Millisecond

		var prevCalls atomic.Int32
		reg.soloistExec = func(ctx context.Context, args ...string) (string, error) {
			if len(args) > 0 && args[0] == "prev" {
				prevCalls.Add(1)
				return "ok", nil
			}
			if prevCalls.Load() == 0 {
				return `{"status":"playing","is_active":true,"item":{"uri":"` + trackB + `"},"position":{"position_ms":1200}}`, nil
			}
			return `{"status":"playing","is_active":true,"item":{"uri":"` + trackA + `"},"position":{"position_ms":0}}`, nil
		}

		res := reg.spotifyControl(context.Background(), "prev")
		if ok, _ := res["ok"].(bool); !ok || prevCalls.Load() != 1 {
			t.Fatalf("expected 1 prev call, got res=%v prev=%d", res, prevCalls.Load())
		}
	})

	// Case 3: single-track context where even 2 prev stay on trackB -> falls back to history URI.
	t.Run("history_fallback_when_single_track_context", func(t *testing.T) {
		cfg := config.Default()
		cfg.DataDir = t.TempDir()
		cfg.Spotify = config.SpotifyConfig{Enabled: true, ClientID: "id", ClientSecret: "sec"}
		reg := NewRegistry(cfg, func(time.Duration) *http.Client { return http.DefaultClient }, func(time.Duration) *http.Client { return http.DefaultClient })
		reg.music.prevCheckDelay = 5 * time.Millisecond
		reg.recordPlayedURI(trackA)
		reg.recordPlayedURI(trackB)

		var prevCalls atomic.Int32
		var playedURI atomic.Value
		reg.soloistExec = func(ctx context.Context, args ...string) (string, error) {
			if len(args) > 0 && args[0] == "prev" {
				prevCalls.Add(1)
				return "ok", nil
			}
			if len(args) >= 2 && args[0] == "play" {
				playedURI.Store(args[1])
				return "ok", nil
			}
			return `{"status":"playing","is_active":true,"item":{"uri":"` + trackB + `"},"position":{"position_ms":30000}}`, nil
		}

		res := reg.spotifyControl(context.Background(), "prev")
		if ok, _ := res["ok"].(bool); !ok {
			t.Fatalf("expected ok=true, got %v", res)
		}
		if prevCalls.Load() != 2 || playedURI.Load() != trackA {
			t.Fatalf("expected 2 prev calls then play %s, got prev=%d play=%v", trackA, prevCalls.Load(), playedURI.Load())
		}
	})

	// Case 4: fast-path handles "Включи предыдущую" without requiring noun "песню/трек".
	t.Run("fast_path_without_noun", func(t *testing.T) {
		cfg := config.Default()
		cfg.DataDir = t.TempDir()
		cfg.Spotify = config.SpotifyConfig{Enabled: true, ClientID: "id", ClientSecret: "sec"}
		reg := NewRegistry(cfg, func(time.Duration) *http.Client { return http.DefaultClient }, func(time.Duration) *http.Client { return http.DefaultClient })
		reg.music.prevCheckDelay = 5 * time.Millisecond
		var prevCalls atomic.Int32
		reg.soloistExec = func(ctx context.Context, args ...string) (string, error) {
			if len(args) > 0 && args[0] == "prev" {
				prevCalls.Add(1)
				return "ok", nil
			}
			return `{"status":"playing","is_active":true,"item":{"uri":"` + trackA + `"},"position":{"position_ms":1000}}`, nil
		}
		reply, ok := reg.TryLocalSpotifyFastPath(context.Background(), "Включи предыдущую", "")
		if !ok || reply != "Включил предыдущий." || prevCalls.Load() < 1 {
			t.Fatalf("expected prev fast-path, got ok=%v reply=%q prev=%d", ok, reply, prevCalls.Load())
		}
	})
}

func TestLyricsSkipsRestartWhenAlreadyPlayingUnlessRequested(t *testing.T) {
	const trackA = "spotify:track:6Q0XxeglijhhQFhugdOhJb"
	spMock := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		_ = json.NewEncoder(w).Encode(map[string]any{
			"tracks": map[string]any{
				"items": []map[string]any{{
					"name":    "Мой дом",
					"uri":     trackA,
					"artists": []map[string]any{{"name": "Лирида"}},
				}},
			},
		})
	}))
	defer spMock.Close()

	cfg := config.Default()
	cfg.DataDir = t.TempDir()
	cfg.Spotify = config.SpotifyConfig{Enabled: true, ClientID: "id", ClientSecret: "sec"}
	reg := NewRegistry(cfg, func(time.Duration) *http.Client { return spMock.Client() }, func(time.Duration) *http.Client { return spMock.Client() })
	reg.spotifyAPIBase = spMock.URL
	reg.spToken = "tok"
	reg.spExpiry = time.Now().Add(time.Hour)

	var playCalls atomic.Int32
	reg.soloistExec = func(ctx context.Context, args ...string) (string, error) {
		if len(args) > 0 && args[0] == "play" {
			playCalls.Add(1)
			return "ok", nil
		}
		return `{"status":"playing","is_active":true,"item":{"uri":"` + trackA + `","decorations":{"identity":{"name":"Мой дом"},"playback":{"duration_ms":200000},"creators":[{"entity":{"decorations":{"identity":{"name":"Лирида"}}}}]}},"position":{"position_ms":45000}}`, nil
	}

	ok, out, msg := reg.StartSpotifyLyricsVoice(context.Background(), LyricsRequest{
		Lyrics:            "я тебя знаю ровно тысячу лет",
		GuessedArtist:     "Лирида",
		GuessedTitle:      "Мой дом",
		GuessedConfidence: "high",
		RestartIfPlaying:  false,
	}, 2*time.Second)
	if !ok || out != "confirmed" || !strings.Contains(msg, "сейчас и играет") {
		t.Fatalf("expected already_playing reply, got ok=%v out=%s msg=%q", ok, out, msg)
	}
	if playCalls.Load() != 0 {
		t.Fatalf("must not restart already playing track, got playCalls=%d", playCalls.Load())
	}

	ok2, out2, _ := reg.StartSpotifyLyricsVoice(context.Background(), LyricsRequest{
		Lyrics:            "включи мой дом с начала",
		GuessedArtist:     "Лирида",
		GuessedTitle:      "Мой дом",
		GuessedConfidence: "high",
		RestartIfPlaying:  true,
	}, 2*time.Second)
	if !ok2 || out2 != "confirmed" || playCalls.Load() != 1 {
		t.Fatalf("expected explicit restart to play track, got ok=%v out=%s playCalls=%d", ok2, out2, playCalls.Load())
	}
}

func TestSpotifyControlRestartAndCancel(t *testing.T) {
	cfg := config.Default()
	cfg.DataDir = t.TempDir()
	cfg.Spotify = config.SpotifyConfig{Enabled: true, ClientID: "id", ClientSecret: "sec"}
	reg := NewRegistry(cfg, func(time.Duration) *http.Client { return http.DefaultClient }, func(time.Duration) *http.Client { return http.DefaultClient })

	var sawSeek atomic.Bool
	var pauseCalls atomic.Int32
	reg.soloistExec = func(ctx context.Context, args ...string) (string, error) {
		cmd := strings.Join(args, " ")
		if cmd == "seek 0" {
			sawSeek.Store(true)
		}
		if len(args) > 0 && args[0] == "pause" {
			pauseCalls.Add(1)
		}
		if len(args) > 0 && args[0] == "now" {
			return `{"status":"playing","is_active":true}`, nil
		}
		return "ok", nil
	}

	res := reg.spotifyControl(context.Background(), "restart")
	if ok, _ := res["ok"].(bool); !ok || !sawSeek.Load() {
		t.Fatalf("expected seek 0 on restart, got res=%v sawSeek=%v", res, sawSeek.Load())
	}

	reg.setMusicJobStatus(MusicJobStatus{Tool: "spotify_find_by_lyrics", Request: "test", State: "running"})
	res2 := reg.spotifyControl(context.Background(), "cancel")
	if ok, _ := res2["ok"].(bool); !ok {
		t.Fatalf("expected ok=true on cancel, got %v", res2)
	}
	if pauseCalls.Load() != 0 {
		t.Fatalf("cancel must NOT pause music, got pauseCalls=%d", pauseCalls.Load())
	}
	st := reg.getRecentMusicJobStatus(time.Minute)
	if st == nil || st.State != "canceled" {
		t.Fatalf("expected canceled status, got %+v", st)
	}
}

func TestLivePlaybackPromptFormatsPlayingPausedIdle(t *testing.T) {
	cfg := config.Default()
	cfg.DataDir = t.TempDir()
	cfg.Spotify = config.SpotifyConfig{Enabled: true, ClientID: "id", ClientSecret: "sec"}
	reg := NewRegistry(cfg, func(time.Duration) *http.Client { return http.DefaultClient }, func(time.Duration) *http.Client { return http.DefaultClient })

	reg.soloistExec = func(ctx context.Context, args ...string) (string, error) {
		return `{"status":"playing","is_active":true,"item":{"uri":"spotify:track:1111111111111111111111","decorations":{"identity":{"name":"Мой дом"},"playback":{"duration_ms":205000},"creators":[{"entity":{"decorations":{"identity":{"name":"Лирида"}}}}]}},"position":{"position_ms":72000}}`, nil
	}
	pPlay := reg.LivePlaybackPrompt(context.Background())
	if !strings.Contains(pPlay, "ИГРАЕТ") || !strings.Contains(pPlay, "Лирида — Мой дом") || !strings.Contains(pPlay, "1:12 из 3:25") {
		t.Fatalf("unexpected playing prompt: %q", pPlay)
	}

	reg.invalidateNowCache()
	reg.soloistExec = func(ctx context.Context, args ...string) (string, error) {
		return `{"status":"paused","is_active":true,"item":{"uri":"spotify:track:1111111111111111111111","decorations":{"identity":{"name":"Мой дом"},"playback":{"duration_ms":205000},"creators":[{"entity":{"decorations":{"identity":{"name":"Лирида"}}}}]}},"position":{"position_ms":72000}}`, nil
	}
	pPause := reg.LivePlaybackPrompt(context.Background())
	if !strings.Contains(pPause, "на паузе") || !strings.Contains(pPause, "Лирида — Мой дом") {
		t.Fatalf("unexpected paused prompt: %q", pPause)
	}

	reg.invalidateNowCache()
	reg.soloistExec = func(ctx context.Context, args ...string) (string, error) {
		return `{"status":"stopped","is_active":false}`, nil
	}
	pIdle := reg.LivePlaybackPrompt(context.Background())
	if !strings.Contains(pIdle, "не играет") {
		t.Fatalf("unexpected idle prompt: %q", pIdle)
	}
}

func TestPreviousPlayedURIPrefersSoloistLogOverStaleRecent(t *testing.T) {
	const (
		trackOld      = "spotify:track:1111111111111111111111"
		trackAutoplay = "spotify:track:2222222222222222222222"
		trackCurrent  = "spotify:track:3333333333333333333333"
	)
	cfg := config.Default()
	cfg.DataDir = t.TempDir()
	cfg.Spotify = config.SpotifyConfig{Enabled: true, ClientID: "id", ClientSecret: "sec"}
	reg := NewRegistry(cfg, func(time.Duration) *http.Client { return http.DefaultClient }, func(time.Duration) *http.Client { return http.DefaultClient })

	reg.recordPlayedURI(trackOld)
	reg.recordPlayedURI(trackCurrent)

	logPath := filepath.Join(cfg.DataDir, "soloist.log")
	logData := strings.Join([]string{
		`2026-12-23 16:02:03.000: playing ` + trackOld + ` "Old" by "A" [0:00 / 3:00]`,
		`2026-12-23 16:08:33.000: playing ` + trackAutoplay + ` "Autoplay" by "B" [0:00 / 2:45]`,
		`2026-12-23 16:10:19.000: playing ` + trackCurrent + ` "Current" by "C" [0:00 / 3:42]`,
	}, "\n") + "\n"
	if err := os.WriteFile(logPath, []byte(logData), 0o600); err != nil {
		t.Fatalf("write soloist.log: %v", err)
	}
	reg.soloistLogPaths = []string{logPath}

	if got := reg.previousPlayedURI(trackCurrent); got != trackAutoplay {
		t.Fatalf("expected soloist.log autoplay URI %s, got %s", trackAutoplay, got)
	}

	reg.soloistLogPaths = []string{filepath.Join(cfg.DataDir, "missing.log")}
	if got := reg.previousPlayedURI(trackCurrent); got != trackOld {
		t.Fatalf("expected fallback to recentPlayedURIs %s when log missing, got %s", trackOld, got)
	}
}

func TestRecentMusicStatusPromptUrgentCancelWhenRunning(t *testing.T) {
	cfg := config.Default()
	cfg.DataDir = t.TempDir()
	cfg.Spotify = config.SpotifyConfig{Enabled: true, ClientID: "id", ClientSecret: "sec"}
	reg := NewRegistry(cfg, func(time.Duration) *http.Client { return http.DefaultClient }, func(time.Duration) *http.Client { return http.DefaultClient })

	reg.setMusicJobStatus(MusicJobStatus{Tool: "spotify_play_mix", Request: "С твоей музыкой оно появляется", State: "running"})
	p := reg.RecentMusicStatusPrompt()
	if !strings.Contains(p, "подбор новой музыки") || !strings.Contains(p, `spotify_control(action="cancel")`) {
		t.Fatalf("expected urgent cancel warning for running mix, got: %s", p)
	}
}

func TestOnSpotifyNextIgnoresStaleSessionTrack(t *testing.T) {
	const (
		trackMix   = "spotify:track:1111111111111111111111"
		trackOther = "spotify:track:2222222222222222222222"
	)
	cfg := config.Default()
	cfg.DataDir = t.TempDir()
	cfg.Spotify = config.SpotifyConfig{Enabled: true, ClientID: "id", ClientSecret: "sec"}
	reg := NewRegistry(cfg, func(time.Duration) *http.Client { return http.DefaultClient }, func(time.Duration) *http.Client { return http.DefaultClient })

	reg.setActiveSession(MixIntent{Mode: "similar", Request: "test"}, musicTrack{URI: trackMix, Artist: "Lana Del Rey", Title: "Diet Mountain Dew"})
	reg.onSpotifyNextControlForURI(context.Background(), trackOther)

	if reg.hasActiveMusicSession() {
		t.Fatalf("expected stale active music session to be cleared")
	}
	reg.music.mu.Lock()
	store := reg.loadHistoryLocked()
	consec := reg.music.consecutiveSkips
	skippedArtists := append([]string(nil), reg.music.sessionSkippedArtists...)
	reg.music.mu.Unlock()
	if consec != 0 || len(skippedArtists) != 0 || len(store.Skips) != 0 {
		t.Fatalf("expected no false skip recorded for stale track, got consec=%d skippedArtists=%v skips=%+v", consec, skippedArtists, store.Skips)
	}
}

func TestShouldRedirectSearchToMix(t *testing.T) {
	positives := []struct {
		user  string
		query string
		kind  string
	}{
		{"Включи советские новогодние песни", "советские новогодние песни", "track"},
		{"Не детские советские песни", "советские песни", "track"},
		{"Что-то типа как снег падает над ленинградом в таком же стиле", "Снег падает над Ленинградом", "track"},
		{"Включи что-нибудь для пробуждения", "утренняя музыка", "playlist"},
	}
	for _, tc := range positives {
		if !ShouldRedirectSearchToMix(tc.user, tc.query, tc.kind) {
			t.Errorf("expected redirect=true for user=%q query=%q kind=%q", tc.user, tc.query, tc.kind)
		}
	}

	negatives := []struct {
		user  string
		query string
		kind  string
	}{
		{"Включи песню про зайцев", "Песня про зайцев", "track"},
		{"Включи Иронию судьбы", "Ирония судьбы", "album"},
		{"Включи Coldplay", "Coldplay", "artist"},
		{"Включи плейлист Lo-Fi Beats", "Lo-Fi Beats", "playlist"},
	}
	for _, tc := range negatives {
		if ShouldRedirectSearchToMix(tc.user, tc.query, tc.kind) {
			t.Errorf("expected redirect=false for user=%q query=%q kind=%q", tc.user, tc.query, tc.kind)
		}
	}
}

func TestSelectMixRespectsCuratorEmptyPicksForThematicRequest(t *testing.T) {
	catalog := map[string]struct {
		artist string
		title  string
		uri    string
	}{
		"Таривердиев": {artist: "Mikael Tariverdiev", title: "Увертюра", uri: "spotify:track:5vhOQC8pX5XPiACciJBZEX"},
		"Герман":      {artist: "Anna German", title: "Город влюблённых", uri: "spotify:track:32kMIlZQqt1nrOKgs2bw3O"},
		"Хиль":        {artist: "Эдуард Хиль", title: "Зима", uri: "spotify:track:1111111111111111111111"},
		"Гурченко":    {artist: "Людмила Гурченко", title: "Пять минут", uri: "spotify:track:2222222222222222222222"},
		"Антонов":     {artist: "Юрий Антонов", title: "Летящей походкой", uri: "spotify:track:3333333333333333333333"},
		"Магомаев":    {artist: "Муслим Магомаев", title: "Синяя вечность", uri: "spotify:track:4444444444444444444444"},
	}
	spMock := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		q := r.URL.Query().Get("q")
		var items []map[string]any
		for key, tr := range catalog {
			if strings.Contains(q, key) || strings.Contains(strings.ToLower(q), strings.ToLower(tr.title)) {
				items = append(items, map[string]any{
					"name":    tr.title,
					"uri":     tr.uri,
					"artists": []map[string]any{{"name": tr.artist}},
					"album":   map[string]any{"release_date": "1975-01-01"},
				})
			}
		}
		_ = json.NewEncoder(w).Encode(map[string]any{"tracks": map[string]any{"items": items}})
	}))
	defer spMock.Close()

	cfg := config.Default()
	cfg.DataDir = t.TempDir()
	cfg.Spotify = config.SpotifyConfig{Enabled: true, ClientID: "id", ClientSecret: "sec"}
	reg := NewRegistry(cfg, func(time.Duration) *http.Client { return spMock.Client() }, func(time.Duration) *http.Client { return spMock.Client() })
	reg.spotifyAPIBase = spMock.URL
	reg.spToken = "tok"
	reg.spExpiry = time.Now().Add(time.Hour)
	reg.SetCurator(func(ctx context.Context, systemPrompt, userPrompt string) (string, error) {
		return `{
			"picks": [],
			"similar": [
				["Mikael Tariverdiev", "Увертюра"],
				["Anna German", "Город влюблённых"],
				["Эдуард Хиль", "Зима"],
				["Людмила Гурченко", "Пять минут"],
				["Юрий Антонов", "Летящей походкой"],
				["Муслим Магомаев", "Синяя вечность"]
			],
			"seed_artists": [],
			"genres": []
		}`, nil
	})

	now := time.Now().Unix()
	reg.music.historyMu.Lock()
	_ = reg.saveHistoryLocked(SpotifyHistoryStore{
		Plays: []ListeningRecord{
			{URI: "spotify:track:9999999999999999999991", Started: now - 3600, Title: "unforgettable memories", Artist: "Øneheart", Seconds: 180},
			{URI: "spotify:track:9999999999999999999992", Started: now - 3000, Title: "she heals everything", Artist: "Antent", Seconds: 180},
		},
	})
	reg.music.historyMu.Unlock()

	tracks, _, err := reg.selectMixTracks(context.Background(), MixIntent{
		Mode:    "similar",
		Request: "советские новогодние песни, не детские",
	})
	if err != nil {
		t.Fatalf("selectMixTracks error: %v", err)
	}
	if len(tracks) == 0 {
		t.Fatalf("expected thematic tracks, got empty slice")
	}
	for _, tr := range tracks {
		if tr.Artist == "Øneheart" || tr.Artist == "Antent" {
			t.Fatalf("unrelated ambient history leaked into thematic mix: %+v", tracks)
		}
	}
}

func TestCleanLyricsTitleAndSoundtrackFallback(t *testing.T) {
	if got := cleanLyricsTitle(`05. "Если у вас нету тёти"`); got != "Если у вас нету тёти" {
		t.Fatalf("unexpected cleaned title: %q", got)
	}
	if got := cleanLyricsTitle(`Track 12 - «Песня» (1975)`); got != "Песня" {
		t.Fatalf("unexpected cleaned title with prefix/year: %q", got)
	}
	art, tit, ok := parseArtistTitleFromYT(`Ирония судьбы... (1975) - 05. "Если у вас нету тёти" (Official Audio)`)
	if !ok || tit != "Если у вас нету тёти" || art == "" {
		t.Fatalf("unexpected YT parse: ok=%v art=%q tit=%q", ok, art, tit)
	}

	spMock := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		q := r.URL.Query().Get("q")
		if strings.Contains(q, "Если у вас нету тёти") && !strings.Contains(q, "artist:") {
			_ = json.NewEncoder(w).Encode(map[string]any{
				"tracks": map[string]any{
					"items": []map[string]any{
						{
							"name":       "Если у вас нету тети",
							"uri":        "spotify:track:7n2O0e4lxrM9CVqfJWAcml",
							"artists":    []map[string]any{{"name": "Sergey Nikitin"}},
							"popularity": 55,
						},
						{
							"name":       "Если у вас нету тети (Karaoke)",
							"uri":        "spotify:track:7n2O0e4lxrM9CVqfJWAcm2",
							"artists":    []map[string]any{{"name": "Karaoke Stars"}},
							"popularity": 90,
						},
					},
				},
			})
			return
		}
		if strings.Contains(q, "Не валяй дурака") {
			_ = json.NewEncoder(w).Encode(map[string]any{
				"tracks": map[string]any{
					"items": []map[string]any{{
						"name":       "Не валяй дурака, Америка",
						"uri":        "spotify:track:1111111111111111111111",
						"artists":    []map[string]any{{"name": "Cover Band"}},
						"popularity": 50,
					}},
				},
			})
			return
		}
		_ = json.NewEncoder(w).Encode(map[string]any{"tracks": map[string]any{"items": []any{}}})
	}))
	defer spMock.Close()

	cfg := config.Default()
	cfg.DataDir = t.TempDir()
	cfg.Spotify = config.SpotifyConfig{Enabled: true, ClientID: "id", ClientSecret: "sec"}
	reg := NewRegistry(cfg, func(time.Duration) *http.Client { return spMock.Client() }, func(time.Duration) *http.Client { return spMock.Client() })
	reg.spotifyAPIBase = spMock.URL

	tr, found := reg.matchSpotifyTrackStrict(context.Background(), "tok", "Ирония судьбы... (1975)", `05. "Если у вас нету тёти"`)
	if !found || tr.URI != "spotify:track:7n2O0e4lxrM9CVqfJWAcml" || tr.Artist != "Sergey Nikitin" {
		t.Fatalf("expected soundtrack fallback to match Sergey Nikitin original, got found=%v tr=%+v", found, tr)
	}

	if tr2, found2 := reg.matchSpotifyTrackStrict(context.Background(), "tok", "Любэ", "Не валяй дурака, Америка"); found2 {
		t.Fatalf("expected real artist miss NOT to trigger title-only cover fallback, got %+v", tr2)
	}
}

func TestModeTopDowngradedForThematicAndMoodRequests(t *testing.T) {
	thematicCases := []MixIntent{
		{Mode: "top", Request: "новогоднее русское веселое"},
		{Mode: "top", Mood: "upbeat", Request: "включи что-нибудь повеселее"},
		{Mode: "top", Genre: "electronic", Request: "электроника"},
		{Mode: "top", NewOnly: true, Request: "свеженькое"},
	}
	for _, it := range thematicCases {
		if isExplicitPersonalTopIntent(it) {
			t.Fatalf("expected thematic/mood intent NOT to be treated as personal top: %+v", it)
		}
	}

	personalCases := []MixIntent{
		{Mode: "top", Request: "мой топ треков"},
		{Mode: "top", TopYear: 2025, Request: "лучшее за год"},
		{Mode: "top", Request: ""},
	}
	for _, it := range personalCases {
		if !isExplicitPersonalTopIntent(it) {
			t.Fatalf("expected personal top intent to stay mode=top: %+v", it)
		}
	}

	// Verify selectMixTracks actually bypasses history_top on thematic mode=top requests.
	spMock := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if strings.Contains(r.URL.Path, "/api/token") {
			_ = json.NewEncoder(w).Encode(map[string]any{"access_token": "tok", "expires_in": 3600})
			return
		}
		_ = json.NewEncoder(w).Encode(map[string]any{
			"tracks": map[string]any{
				"items": []map[string]any{{
					"name":       "Пять минут",
					"uri":        "spotify:track:9999999999999999999999",
					"artists":    []map[string]any{{"name": "Людмила Гурченко"}},
					"popularity": 80,
				}},
			},
		})
	}))
	defer spMock.Close()

	cfg := config.Default()
	cfg.DataDir = t.TempDir()
	cfg.Spotify = config.SpotifyConfig{Enabled: true, ClientID: "id", ClientSecret: "sec"}
	reg := NewRegistry(cfg, func(time.Duration) *http.Client { return spMock.Client() }, func(time.Duration) *http.Client { return spMock.Client() })
	reg.spotifyAPIBase = spMock.URL
	reg.spotifyAuthURL = spMock.URL + "/api/token"
	reg.deezerAPIBase = spMock.URL
	reg.SetCurator(func(ctx context.Context, sys, usr string) (string, error) {
		return `{"picks":[],"similar":[["Людмила Гурченко","Пять минут"]],"seed_artists":[],"genres":["pop"]}`, nil
	})
	// Seed listening history with an unrelated sad song.
	hist := SpotifyHistoryStore{
		Plays: []ListeningRecord{{
			URI:     "spotify:track:1111111111111111111111",
			Started: time.Now().Add(-2 * time.Hour).Unix(),
			Title:   "Sad Song",
			Artist:  "Sad Artist",
			Seconds: 200,
			Rating:  2,
		}},
	}
	b, _ := json.Marshal(hist)
	_ = os.WriteFile(filepath.Join(cfg.DataDir, spotifyHistoryFileName), b, 0o600)

	tracks, note, err := reg.selectMixTracks(context.Background(), MixIntent{
		Mode:    "top",
		Mood:    "upbeat",
		Request: "новогоднее русское веселое",
	})
	if err != nil {
		t.Fatalf("selectMixTracks failed: %v", err)
	}
	if note == "history_top" {
		t.Fatalf("expected history_top to be bypassed for thematic/mood request, got note=%s tracks=%+v", note, tracks)
	}
	if len(tracks) == 0 || tracks[0].URI != "spotify:track:9999999999999999999999" {
		t.Fatalf("expected curator holiday track, got %+v", tracks)
	}
}

func TestSpotifyPlaySearchArtistResolvesToTrackURI(t *testing.T) {
	var playedURIs []string
	spMock := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if strings.Contains(r.URL.Path, "/api/token") {
			_ = json.NewEncoder(w).Encode(map[string]any{"access_token": "tok", "expires_in": 3600})
			return
		}
		typ := r.URL.Query().Get("type")
		if typ == "artist" {
			_ = json.NewEncoder(w).Encode(map[string]any{
				"artists": map[string]any{
					"items": []map[string]any{{
						"name":       "Алсу",
						"uri":        "spotify:artist:5555555555555555555555",
						"popularity": 70,
					}},
				},
			})
			return
		}
		_ = json.NewEncoder(w).Encode(map[string]any{
			"tracks": map[string]any{
				"items": []map[string]any{
					{
						"name":       "Зимний сон",
						"uri":        "spotify:track:5ndI7xtuu5IAxixD0rNB0f",
						"artists":    []map[string]any{{"name": "Алсу"}},
						"popularity": 85,
						"album":      map[string]any{"release_date": "1999-01-01"},
					},
					{
						"name":       "Иногда",
						"uri":        "spotify:track:6ndI7xtuu5IAxixD0rNB0g",
						"artists":    []map[string]any{{"name": "Алсу"}},
						"popularity": 75,
						"album":      map[string]any{"release_date": "1999-02-01"},
					},
				},
			},
		})
	}))
	defer spMock.Close()

	cfg := config.Default()
	cfg.DataDir = t.TempDir()
	cfg.Spotify = config.SpotifyConfig{Enabled: true, ClientID: "id", ClientSecret: "sec"}
	reg := NewRegistry(cfg, func(time.Duration) *http.Client { return spMock.Client() }, func(time.Duration) *http.Client { return spMock.Client() })
	reg.spotifyAPIBase = spMock.URL
	reg.spotifyAuthURL = spMock.URL + "/api/token"
	reg.SetSoloistExec(func(ctx context.Context, args ...string) (string, error) {
		if len(args) >= 2 && args[0] == "play" {
			playedURIs = append(playedURIs, args[1])
			return "ok", nil
		}
		if len(args) >= 1 && args[0] == "now" {
			return `{"status":"idle","is_active":true}`, nil
		}
		return "ok", nil
	})

	res := reg.spotifyPlaySearchWithContext(context.Background(), "Алсу", "artist", "", "Включи Алсу")
	reg.CancelMusicJobs()
	if ok, _ := res["ok"].(bool); !ok {
		t.Fatalf("expected ok=true, got %+v", res)
	}
	if len(playedURIs) != 1 || !strings.HasPrefix(playedURIs[0], "spotify:track:") {
		t.Fatalf("expected real spotify:track URI played instead of artist URI, got %v", playedURIs)
	}
}

func TestFastPathPlayAndPausedContinueAndSessionNext(t *testing.T) {
	cfg := config.Default()
	cfg.DataDir = t.TempDir()
	cfg.Spotify = config.SpotifyConfig{Enabled: true, ClientID: "id", ClientSecret: "sec"}
	reg := NewRegistry(cfg, func(time.Duration) *http.Client { return &http.Client{} }, func(time.Duration) *http.Client { return &http.Client{} })

	var status string
	var itemURI string
	var cmds []string
	reg.SetSoloistExec(func(ctx context.Context, args ...string) (string, error) {
		if len(args) >= 1 && args[0] == "now" {
			if status == "err" {
				return "", fmt.Errorf("timeout")
			}
			return fmt.Sprintf(`{"status":%q,"is_active":true,"item":{"uri":%q}}`, status, itemURI), nil
		}
		cmds = append(cmds, strings.Join(args, " "))
		return "ok", nil
	})

	status = "paused"
	itemURI = "spotify:track:1111111111111111111111"
	for _, phrase := range []string{"play", "играй", "Плохие новости жор давай дальше музыку"} {
		cmds = nil
		reply, ok := reg.TryLocalSpotifyFastPath(context.Background(), phrase, "")
		if !ok || reply != "Продолжил." || len(cmds) != 1 || cmds[0] != "play" {
			t.Fatalf("phrase %q expected fast-path resume, got ok=%v reply=%q cmds=%v", phrase, ok, reply, cmds)
		}
	}

	// Active music session allows "дальше" even if soloist now temporarily fails.
	status = "err"
	reg.setActiveSession(MixIntent{Mode: "similar"}, musicTrack{URI: itemURI, Title: "T", Artist: "A"})
	cmds = nil
	reply, ok := reg.TryLocalSpotifyFastPath(context.Background(), "дальше", "")
	if !ok || reply != "Переключил." || len(cmds) != 1 || cmds[0] != "next" {
		t.Fatalf("expected active session fast-path next, got ok=%v reply=%q cmds=%v", ok, reply, cmds)
	}
}

func TestPlayTracksAndFollowRetriesOnceAndMarksFailed(t *testing.T) {
	cfg := config.Default()
	cfg.DataDir = t.TempDir()
	cfg.Spotify = config.SpotifyConfig{Enabled: true, ClientID: "id", ClientSecret: "sec"}
	reg := NewRegistry(cfg, func(time.Duration) *http.Client { return &http.Client{} }, func(time.Duration) *http.Client { return &http.Client{} })

	// 1. First play killed -> retry succeeds
	var attempts int
	reg.SetSoloistExec(func(ctx context.Context, args ...string) (string, error) {
		if len(args) >= 1 && args[0] == "now" {
			return `{"status":"idle","is_active":true}`, nil
		}
		if len(args) >= 1 && args[0] == "play" {
			attempts++
			if attempts == 1 {
				return "", fmt.Errorf("signal: killed")
			}
			return "ok", nil
		}
		return "ok", nil
	})
	tr := musicTrack{URI: "spotify:track:2222222222222222222222", Title: "Song", Artist: "Art"}
	reg.setMusicJobStatus(MusicJobStatus{Tool: "spotify_play_mix", Request: "test", State: "running"})
	reg.playTracksAndFollow(context.Background(), []musicTrack{tr}, MixIntent{Request: "test"}, 0)
	if attempts != 2 {
		t.Fatalf("expected 2 play attempts (retry on signal: killed), got %d", attempts)
	}
	if st := reg.getRecentMusicJobStatus(time.Minute); st == nil || st.State != "played" {
		t.Fatalf("expected state=played after retry success, got %+v", st)
	}

	// 2. Both play attempts fail -> status becomes failed (never stuck running)
	attempts = 0
	reg.SetSoloistExec(func(ctx context.Context, args ...string) (string, error) {
		if len(args) >= 1 && args[0] == "now" {
			return `{"status":"idle","is_active":true}`, nil
		}
		if len(args) >= 1 && args[0] == "play" {
			attempts++
			return "", fmt.Errorf("signal: killed")
		}
		return "ok", nil
	})
	reg.setMusicJobStatus(MusicJobStatus{Tool: "spotify_play_mix", Request: "test2", State: "running"})
	reg.playTracksAndFollow(context.Background(), []musicTrack{tr}, MixIntent{Request: "test2"}, 0)
	if attempts != 2 {
		t.Fatalf("expected 2 attempts before failing, got %d", attempts)
	}
	if st := reg.getRecentMusicJobStatus(time.Minute); st == nil || st.State != "failed" {
		t.Fatalf("expected state=failed (not stuck running), got %+v", st)
	}
}

func TestKidsModeLyricsAndMixIsolation(t *testing.T) {
	spMock := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		q := r.URL.Query().Get("q")
		if strings.Contains(q, "Bad Song") || strings.Contains(q, "BadArtist") {
			_ = json.NewEncoder(w).Encode(map[string]any{
				"tracks": map[string]any{
					"items": []map[string]any{{
						"name":     "Bad Song",
						"uri":      "spotify:track:1111111111111111111111",
						"artists":  []map[string]any{{"name": "BadArtist"}},
						"explicit": true,
					}},
				},
			})
			return
		}
		if strings.Contains(q, "Clean Song") || strings.Contains(q, "GoodArtist") {
			_ = json.NewEncoder(w).Encode(map[string]any{
				"tracks": map[string]any{
					"items": []map[string]any{{
						"name":     "Clean Song",
						"uri":      "spotify:track:2222222222222222222222",
						"artists":  []map[string]any{{"name": "GoodArtist"}},
						"explicit": false,
					}},
				},
			})
			return
		}
		if strings.Contains(q, "ExplicitDZ") {
			_ = json.NewEncoder(w).Encode(map[string]any{
				"tracks": map[string]any{
					"items": []map[string]any{{
						"name":     "ExplicitDZ Track",
						"uri":      "spotify:track:3333333333333333333333",
						"artists":  []map[string]any{{"name": "ExplicitDZ"}},
						"explicit": false,
					}},
				},
			})
			return
		}
		_ = json.NewEncoder(w).Encode(map[string]any{"tracks": map[string]any{"items": []any{}}})
	}))
	defer spMock.Close()

	var dzHits atomic.Int32
	dzMock := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		dzHits.Add(1)
		switch {
		case strings.HasPrefix(r.URL.Path, "/search/artist"):
			_ = json.NewEncoder(w).Encode(map[string]any{"data": []map[string]any{{"id": 1, "name": "GoodArtist"}}})
		case strings.HasPrefix(r.URL.Path, "/artist/1/related"):
			_ = json.NewEncoder(w).Encode(map[string]any{"data": []map[string]any{{"id": 2, "name": "ExplicitDZ"}}})
		case strings.HasPrefix(r.URL.Path, "/artist/2/top"):
			_ = json.NewEncoder(w).Encode(map[string]any{"data": []map[string]any{{"title": "ExplicitDZ Track", "explicit_lyrics": true, "artist": map[string]any{"name": "ExplicitDZ"}}}})
		default:
			_ = json.NewEncoder(w).Encode(map[string]any{"data": []any{}})
		}
	}))
	defer dzMock.Close()

	cfg := config.Default()
	cfg.DataDir = t.TempDir()
	cfg.Assistant.KidsMode = true
	cfg.Spotify = config.SpotifyConfig{Enabled: true, ClientID: "id", ClientSecret: "sec"}
	reg := NewRegistry(cfg, func(time.Duration) *http.Client { return spMock.Client() }, func(time.Duration) *http.Client { return spMock.Client() })
	reg.spotifyAPIBase = spMock.URL
	reg.deezerAPIBase = dzMock.URL
	reg.spToken = "tok"
	reg.spExpiry = time.Now().Add(time.Hour)

	// Seed adult library and Taste DNA to verify Kids Mode completely ignores them.
	reg.music.historyMu.Lock()
	_ = reg.saveHistoryLocked(SpotifyHistoryStore{
		Plays: []ListeningRecord{
			{URI: "spotify:track:9999999999999999999999", Title: "Adult Hit", Artist: "AdultRapper", Seconds: 200, Started: time.Now().Unix()},
		},
		Library: &SpotifyLibrarySnapshot{
			SyncedAt:    time.Now().Unix(),
			TopShortArt: []string{"AdultRapper"},
			LikedTracks: []LibraryTrack{{URI: "spotify:track:9999999999999999999999", Title: "Adult Hit", Artist: "AdultRapper"}},
		},
	})
	reg.music.historyMu.Unlock()
	_ = reg.saveTasteDNA(TasteDNA{
		UpdatedAt: time.Now().Unix(),
		Evergreen: []string{"AdultRapper"},
	})

	var played atomic.Value
	played.Store("")
	reg.soloistExec = func(ctx context.Context, args ...string) (string, error) {
		if len(args) >= 2 && args[0] == "play" {
			played.Store(args[1])
		}
		return `{"status":"playing","is_active":true}`, nil
	}

	// 1. Explicit track found by lyrics fast-path must be blocked with kids_blocked.
	okL, outL, msgL := reg.StartSpotifyLyricsVoice(context.Background(), LyricsRequest{
		Lyrics:            "bad lyrics here",
		GuessedArtist:     "BadArtist",
		GuessedTitle:      "Bad Song",
		GuessedConfidence: "high",
	}, 2*time.Second)
	if okL || outL != "kids_blocked" || !strings.Contains(msgL, "детском режиме") {
		t.Fatalf("expected lyrics kids_blocked, got ok=%v out=%q msg=%q", okL, outL, msgL)
	}
	if played.Load() != "" {
		t.Fatalf("must not play explicit lyrics track, got %v", played.Load())
	}

	// 2. Mix must NOT expose adult library/history/DNA to curator and must filter explicit curator & Deezer tracks.
	var sawKidsMode, sawAdult bool
	reg.SetCurator(func(ctx context.Context, sys, user string) (string, error) {
		if strings.Contains(user, `"kids_mode":true`) {
			sawKidsMode = true
		}
		if strings.Contains(user, "AdultRapper") || strings.Contains(user, "Adult Hit") {
			sawAdult = true
		}
		if strings.Contains(user, "pharaoh") {
			return `{"refused":true,"similar":[],"picks":[],"seed_artists":[],"genres":[]}`, nil
		}
		return `{"similar":[["BadArtist","Bad Song"],["GoodArtist","Clean Song"]],"picks":[1],"seed_artists":["GoodArtist"],"genres":[]}`, nil
	})
	tracks, note, err := reg.selectMixTracks(context.Background(), MixIntent{Mode: "similar", Request: "весёлая музыка"})
	if err != nil {
		t.Fatalf("unexpected mix err: %v", err)
	}
	if !sawKidsMode {
		t.Fatal("expected kids_mode:true in curator payload")
	}
	if sawAdult {
		t.Fatal("adult history/library/DNA leaked into Kids Mode curator payload")
	}
	if len(tracks) != 1 || tracks[0].URI != "spotify:track:2222222222222222222222" {
		t.Fatalf("expected only clean track in Kids Mode mix (note=%s), got %+v", note, tracks)
	}
	if dzHits.Load() != 0 {
		t.Fatalf("expected Kids Mode mix to skip Deezer related/radio, got %d requests", dzHits.Load())
	}

	// 3. Curator refusal must return kids_blocked immediately without fallback.
	refusedTracks, refusedNote, err := reg.selectMixTracks(context.Background(), MixIntent{Mode: "similar", Request: "pharaoh"})
	if err != nil || len(refusedTracks) != 0 || refusedNote != "kids_blocked" {
		t.Fatalf("expected kids_blocked on curator refusal, got tracks=%v note=%q err=%v", refusedTracks, refusedNote, err)
	}
}
