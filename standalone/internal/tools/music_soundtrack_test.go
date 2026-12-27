package tools

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"reflect"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/alexukenov/zhora_assistant/standalone/internal/config"
)

func TestIsSoundtrackRequestAndFastPath(t *testing.T) {
	yes := []string{
		"Включи саундтреки из фильма Сумерки",
		"Поставь саундтрек из фильма Ирония судьбы или с легким паром",
		"Включи музыку из фильма Главный герой",
		"Запусти песни из сериала Ведьмак",
		"Подбери музыку из игры Cyberpunk",
		"Давай OST Интерстеллар",
		"Включи ост к фильму Брат 2",
		"Включи песни из мультфильма Бременские музыканты",
	}
	for _, phrase := range yes {
		if !isSoundtrackRequest(phrase) {
			t.Fatalf("expected isSoundtrackRequest=true for %q", phrase)
		}
		if !isSoundtrackFastPath(normalizeForFastPath(phrase)) {
			t.Fatalf("expected isSoundtrackFastPath=true for %q", phrase)
		}
	}

	no := []string{
		"Включи весёлую музыку для пробуждения",
		"Не включай саундтреки из фильма Сумерки",
		"Что за песня где поётся про дождь из фильма",
		"Включи саундтрек в Яндекс Музыке",
		"Расскажи про саундтрек фильма Интерстеллар",
	}
	for _, phrase := range no {
		if isSoundtrackFastPath(normalizeForFastPath(phrase)) {
			t.Fatalf("expected isSoundtrackFastPath=false for %q", phrase)
		}
	}
}

func TestSoundtrackAllowsSameComposerAndMergesOfficialAlbum(t *testing.T) {
	spMock := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch {
		case r.URL.Path == "/v1/search" && r.URL.Query().Get("type") == "album":
			_ = json.NewEncoder(w).Encode(map[string]any{
				"albums": map[string]any{
					"items": []map[string]any{
						{
							"id":           "alb_karaoke",
							"name":         "Ирония судьбы (Karaoke Tribute)",
							"album_type":   "compilation",
							"total_tracks": 12,
							"artists":      []map[string]any{{"name": "Karaoke Band"}},
						},
						{
							"id":           "alb_ost",
							"name":         "Ирония судьбы, или с лёгким паром! (Original Motion Picture Soundtrack)",
							"album_type":   "compilation",
							"total_tracks": 10,
							"artists":      []map[string]any{{"name": "Mikael Tariverdiev"}},
						},
					},
				},
			})
		case r.URL.Path == "/v1/albums/alb_ost/tracks":
			_ = json.NewEncoder(w).Encode(map[string]any{
				"items": []map[string]any{
					{"name": "Снег над Ленинградом", "uri": "spotify:track:1111111111111111111111", "artists": []map[string]any{{"name": "Mikael Tariverdiev"}}},
					{"name": "На Тихорецкую", "uri": "spotify:track:4444444444444444444444", "artists": []map[string]any{{"name": "Mikael Tariverdiev"}}},
					{"name": "Увертюра", "uri": "spotify:track:5555555555555555555555", "artists": []map[string]any{{"name": "Mikael Tariverdiev"}}},
					{"name": "Никого не будет в доме", "uri": "spotify:track:6666666666666666666666", "artists": []map[string]any{{"name": "Sergey Nikitin"}}},
				},
			})
		case r.URL.Path == "/v1/search" && r.URL.Query().Get("type") == "track":
			q := r.URL.Query().Get("q")
			switch {
			case strings.Contains(q, "Снег над Ленинградом"):
				_ = json.NewEncoder(w).Encode(map[string]any{"tracks": map[string]any{"items": []map[string]any{
					{"name": "Снег над Ленинградом", "uri": "spotify:track:1111111111111111111111", "artists": []map[string]any{{"name": "Mikael Tariverdiev"}}},
				}}})
			case strings.Contains(q, "Мне нравится"):
				_ = json.NewEncoder(w).Encode(map[string]any{"tracks": map[string]any{"items": []map[string]any{
					{"name": "Мне нравится", "uri": "spotify:track:2222222222222222222222", "artists": []map[string]any{{"name": "Mikael Tariverdiev"}}},
				}}})
			case strings.Contains(q, "Со мною вот что происходит"):
				_ = json.NewEncoder(w).Encode(map[string]any{"tracks": map[string]any{"items": []map[string]any{
					{"name": "Со мною вот что происходит", "uri": "spotify:track:3333333333333333333333", "artists": []map[string]any{{"name": "Mikael Tariverdiev"}}},
				}}})
			default:
				_ = json.NewEncoder(w).Encode(map[string]any{"tracks": map[string]any{"items": []any{}}})
			}
		default:
			http.NotFound(w, r)
		}
	}))
	defer spMock.Close()

	cfg := config.Default()
	cfg.DataDir = t.TempDir()
	cfg.Spotify = config.SpotifyConfig{Enabled: true, ClientID: "id", ClientSecret: "sec"}
	reg := NewRegistry(cfg, func(time.Duration) *http.Client { return http.DefaultClient }, func(time.Duration) *http.Client { return http.DefaultClient })
	reg.spotifyAPIBase = spMock.URL
	reg.spToken = "tok"
	reg.spExpiry = time.Now().Add(time.Hour)
	reg.soloistLogPaths = nil
	reg.SetCurator(func(_ context.Context, sysPrompt, _ string) (string, error) {
		if !strings.Contains(sysPrompt, "саундтрекам") {
			t.Fatalf("expected soundtrackCuratorPrompt")
		}
		return `{"work_title":"Ирония судьбы","alt_titles":["Ирония судьбы или с легким паром"],"composer":"Mikael Tariverdiev","album_queries":["Ирония судьбы soundtrack"],"tracks":[["Mikael Tariverdiev","Снег над Ленинградом"],["Mikael Tariverdiev","Мне нравится"],["Mikael Tariverdiev","Со мною вот что происходит"]]}`, nil
	})

	tracks, note, err := reg.selectMixTracks(context.Background(), MixIntent{Mode: "soundtrack", Request: "саундтреки из фильма Ирония судьбы"})
	if err != nil {
		t.Fatalf("unexpected error: %v", err)
	}
	if note != "soundtrack_curator+album" {
		t.Fatalf("expected note soundtrack_curator+album, got %q", note)
	}
	if len(tracks) != 6 {
		t.Fatalf("expected 6 tracks, got %d: %+v", len(tracks), tracks)
	}
	tarCount := 0
	for _, tr := range tracks {
		if strings.Contains(tr.Artist, "Tariverdiev") {
			tarCount++
		}
	}
	if tarCount < 4 {
		t.Fatalf("expected >=4 Tariverdiev tracks (no 1-per-artist cap), got %d: %+v", tarCount, tracks)
	}
	if tracks[0].Title != "Снег над Ленинградом" || tracks[1].Title != "Мне нравится" || tracks[2].Title != "Со мною вот что происходит" {
		t.Fatalf("expected curated iconic tracks first in order, got %+v", tracks)
	}
}

func TestSoundtrackPrioritizesIconicTracksBeforeAlbumScore(t *testing.T) {
	spMock := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch {
		case r.URL.Path == "/v1/search" && r.URL.Query().Get("type") == "album":
			_ = json.NewEncoder(w).Encode(map[string]any{
				"albums": map[string]any{
					"items": []map[string]any{{
						"id":           "tw_ost",
						"name":         "Twilight (Original Motion Picture Soundtrack)",
						"album_type":   "compilation",
						"total_tracks": 12,
						"artists":      []map[string]any{{"name": "Various Artists"}},
					}},
				},
			})
		case r.URL.Path == "/v1/albums/tw_ost/tracks":
			_ = json.NewEncoder(w).Encode(map[string]any{
				"items": []map[string]any{
					{"name": "Supermassive Black Hole", "uri": "spotify:track:aaaaaaaaaaaaaaaaaaaaaa", "artists": []map[string]any{{"name": "Muse"}}},
					{"name": "Eyes on Fire", "uri": "spotify:track:bbbbbbbbbbbbbbbbbbbbbb", "artists": []map[string]any{{"name": "Blue Foundation"}}},
					{"name": "Leave Out All The Rest", "uri": "spotify:track:cccccccccccccccccccccc", "artists": []map[string]any{{"name": "Linkin Park"}}},
				},
			})
		case r.URL.Path == "/v1/search" && r.URL.Query().Get("type") == "track":
			q := r.URL.Query().Get("q")
			switch {
			case strings.Contains(q, "Decode"):
				_ = json.NewEncoder(w).Encode(map[string]any{"tracks": map[string]any{"items": []map[string]any{
					{"name": "Decode - Twilight Soundtrack Version", "uri": "spotify:track:dddddddddddddddddddddd", "artists": []map[string]any{{"name": "Paramore"}}},
				}}})
			case strings.Contains(q, "Supermassive Black Hole"):
				_ = json.NewEncoder(w).Encode(map[string]any{"tracks": map[string]any{"items": []map[string]any{
					{"name": "Supermassive Black Hole", "uri": "spotify:track:aaaaaaaaaaaaaaaaaaaaaa", "artists": []map[string]any{{"name": "Muse"}}},
				}}})
			default:
				_ = json.NewEncoder(w).Encode(map[string]any{"tracks": map[string]any{"items": []any{}}})
			}
		}
	}))
	defer spMock.Close()

	cfg := config.Default()
	cfg.DataDir = t.TempDir()
	cfg.Spotify = config.SpotifyConfig{Enabled: true, ClientID: "id", ClientSecret: "sec"}
	reg := NewRegistry(cfg, func(time.Duration) *http.Client { return http.DefaultClient }, func(time.Duration) *http.Client { return http.DefaultClient })
	reg.spotifyAPIBase = spMock.URL
	reg.spToken = "tok"
	reg.spExpiry = time.Now().Add(time.Hour)
	reg.soloistLogPaths = nil
	reg.SetCurator(func(_ context.Context, _, _ string) (string, error) {
		return `{"work_title":"Twilight","alt_titles":["Сумерки"],"composer":"","album_queries":["Twilight Original Motion Picture Soundtrack"],"tracks":[["Paramore","Decode"],["Muse","Supermassive Black Hole"]]}`, nil
	})

	tracks, _, err := reg.selectSoundtrackTracks(context.Background(), MixIntent{Mode: "soundtrack", Request: "саундтреки из фильма Сумерки"}, nil)
	if err != nil {
		t.Fatalf("unexpected error: %v", err)
	}
	wantTitles := []string{
		"Decode - Twilight Soundtrack Version",
		"Supermassive Black Hole",
		"Eyes on Fire",
		"Leave Out All The Rest",
	}
	gotTitles := make([]string, len(tracks))
	for i, tr := range tracks {
		gotTitles[i] = tr.Title
	}
	if !reflect.DeepEqual(gotTitles, wantTitles) {
		t.Fatalf("expected %v, got %v", wantTitles, gotTitles)
	}
}

func TestSpotifyNextUsesActiveMixQueueInsteadOfAutoplay(t *testing.T) {
	cfg := config.Default()
	cfg.DataDir = t.TempDir()
	cfg.Spotify = config.SpotifyConfig{Enabled: true, ClientID: "id", ClientSecret: "sec"}
	reg := NewRegistry(cfg, func(time.Duration) *http.Client { return http.DefaultClient }, func(time.Duration) *http.Client { return http.DefaultClient })

	var mu sync.Mutex
	var cmds []string
	var manualQueueOut string
	reg.SetSoloistExec(func(_ context.Context, args ...string) (string, error) {
		if len(args) >= 1 && args[0] == "now" {
			return `{"status":"playing","is_active":true,"item":{"uri":"spotify:track:1111111111111111111111"}}`, nil
		}
		if len(args) >= 1 && args[0] == "queue" {
			return manualQueueOut, nil
		}
		mu.Lock()
		cmds = append(cmds, strings.Join(args, " "))
		mu.Unlock()
		return "ok", nil
	})

	tracks := []musicTrack{
		{URI: "spotify:track:1111111111111111111111", Title: "One", Artist: "Composer"},
		{URI: "spotify:track:2222222222222222222222", Title: "Two", Artist: "Composer"},
		{URI: "spotify:track:3333333333333333333333", Title: "Three", Artist: "Composer"},
	}
	reg.playTracksAndFollow(context.Background(), tracks, MixIntent{Mode: "soundtrack", Request: "OST"}, 0)

	// No manual queue -> "next" must play track 2 and then track 3 via explicit URI.
	res1 := reg.spotifyControl(context.Background(), "next")
	if res1["ok"] != true || res1["title"] != "Two" {
		t.Fatalf("expected track Two, got %+v", res1)
	}
	res2 := reg.spotifyControl(context.Background(), "next")
	if res2["ok"] != true || res2["title"] != "Three" {
		t.Fatalf("expected track Three, got %+v", res2)
	}
	mu.Lock()
	gotCmds := append([]string(nil), cmds...)
	mu.Unlock()
	wantCmds := []string{
		"play spotify:track:1111111111111111111111",
		"play spotify:track:2222222222222222222222",
		"play spotify:track:3333333333333333333333",
	}
	if !reflect.DeepEqual(gotCmds, wantCmds) {
		t.Fatalf("expected %v, got %v", wantCmds, gotCmds)
	}

	// If user has a manual queue in Spotify ([queue]), respect it via native `next`.
	reg.setActiveWaveQueue([]musicTrack{{URI: "spotify:track:4444444444444444444444", Title: "Four", Artist: "X"}})
	manualQueueOut = "1. [queue] User Track"
	mu.Lock()
	cmds = nil
	mu.Unlock()
	res3 := reg.spotifyControl(context.Background(), "next")
	if res3["ok"] != true {
		t.Fatalf("expected ok on manual queue next, got %+v", res3)
	}
	mu.Lock()
	gotAfter := append([]string(nil), cmds...)
	mu.Unlock()
	if !reflect.DeepEqual(gotAfter, []string{"next"}) {
		t.Fatalf("expected native next when manual [queue] present, got %v", gotAfter)
	}
	reg.CancelMusicJobs()
}
