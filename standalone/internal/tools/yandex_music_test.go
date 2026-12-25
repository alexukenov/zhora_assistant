package tools

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/alexukenov/zhora_assistant/standalone/internal/config"
	"github.com/coder/websocket"
)

func TestCleanYandexSearchQuery(t *testing.T) {
	got := cleanYandexSearchQuery(`track:"Конь" artist:"Любэ" year:2024`)
	if got != "Конь Любэ" {
		t.Fatalf("unexpected cleaned query: %q", got)
	}
	got2 := cleanYandexSearchQuery(`genre:"indie pop"`)
	if got2 != "indie pop" {
		t.Fatalf("unexpected cleaned genre query: %q", got2)
	}
}

func TestYandexMusicSearchLibraryAndGlagolEndToEnd(t *testing.T) {
	ymSrv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if auth := r.Header.Get("Authorization"); auth != "OAuth ym_test_token" {
			http.Error(w, "unauthorized", http.StatusUnauthorized)
			return
		}
		switch r.URL.Path {
		case "/search":
			q := r.URL.Query().Get("text")
			if strings.Contains(q, "track:") || strings.Contains(q, "artist:") {
				t.Errorf("spotify operator leaked into Yandex search: %q", q)
			}
			_ = json.NewEncoder(w).Encode(map[string]any{
				"result": map[string]any{
					"tracks": map[string]any{
						"results": []map[string]any{{
							"id":      123456,
							"title":   "Конь",
							"artists": []map[string]any{{"id": 1, "name": "Любэ"}},
							"albums":  []map[string]any{{"id": 10, "year": 1994}},
						}},
					},
				},
			})
		case "/users/42/likes/tracks":
			_ = json.NewEncoder(w).Encode(map[string]any{
				"result": map[string]any{
					"library": map[string]any{
						"tracks": []map[string]any{
							{"id": "101"},
							{"id": "102"},
						},
					},
				},
			})
		case "/tracks":
			_ = json.NewEncoder(w).Encode(map[string]any{
				"result": []map[string]any{
					{"id": 101, "title": "Группа крови", "artists": []map[string]any{{"name": "Кино"}}},
					{"id": 102, "title": "Кукушка", "artists": []map[string]any{{"name": "Кино"}}},
				},
			})
		default:
			http.NotFound(w, r)
		}
	}))
	defer ymSrv.Close()

	quasarSrv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/glagol/device_list":
			_ = json.NewEncoder(w).Encode(map[string]any{
				"devices": []map[string]any{
					{"id": "dev-mini-2", "platform": "yandexmini_2", "name": "Станция Мини 2"},
				},
			})
		case "/glagol/token":
			if r.URL.Query().Get("device_id") != "dev-mini-2" || r.URL.Query().Get("platform") != "yandexmini_2" {
				t.Errorf("unexpected glagol/token query: %s", r.URL.RawQuery)
			}
			_ = json.NewEncoder(w).Encode(map[string]any{"status": "ok", "token": "glagol-conv-token"})
		default:
			http.NotFound(w, r)
		}
	}))
	defer quasarSrv.Close()

	var cmdMu sync.Mutex
	var commands []map[string]any
	glagolSrv := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		conn, err := websocket.Accept(w, r, &websocket.AcceptOptions{InsecureSkipVerify: true})
		if err != nil {
			return
		}
		defer conn.Close(websocket.StatusNormalClosure, "")
		_, data, err := conn.Read(r.Context())
		if err != nil {
			return
		}
		var env map[string]any
		_ = json.Unmarshal(data, &env)
		if env["conversationToken"] != "glagol-conv-token" {
			t.Errorf("unexpected conversationToken: %v", env["conversationToken"])
		}
		payload, _ := env["payload"].(map[string]any)
		cmdMu.Lock()
		commands = append(commands, payload)
		cmdMu.Unlock()

		_ = conn.Write(r.Context(), websocket.MessageText, []byte(`{
			"state": {
				"aliceState": "IDLE",
				"canStop": true,
				"volume": 0.5,
				"playerState": {
					"playing": true,
					"progress": 42.5,
					"duration": 210.0,
					"id": "123456",
					"title": "Конь",
					"subtitle": "Любэ"
				}
			}
		}`))
	}))
	defer glagolSrv.Close()

	cfg := config.Default()
	cfg.DataDir = t.TempDir()
	cfg.Spotify.Enabled = false
	cfg.YandexMusic = config.YandexMusicConfig{
		Enabled:    true,
		OAuthToken: "ym_test_token",
		UserID:     "42",
	}

	directFn := func(timeout time.Duration) *http.Client { return &http.Client{Timeout: timeout} }
	reg := NewRegistry(cfg, directFn, directFn)
	reg.yandexAPIBase = ymSrv.URL
	reg.quasarAPIBase = quasarSrv.URL
	reg.glagolWSURL = "wss" + strings.TrimPrefix(glagolSrv.URL, "https") + "/"

	if !reg.UseYandexMusic() || !reg.MusicEnabled() {
		t.Fatalf("expected UseYandexMusic and MusicEnabled to be true")
	}
	if !strings.Contains(strings.Join(reg.EnabledIntegrations(), ","), "Яндекс Музыка") {
		t.Fatalf("expected Яндекс Музыка in EnabledIntegrations: %v", reg.EnabledIntegrations())
	}

	// 1. Search strips Spotify operators and yields yandex:track URI.
	items, err := reg.searchSpotifyItems(context.Background(), "", `track:"Конь" artist:"Любэ"`, "track", 5)
	if err != nil || len(items) != 1 || items[0].URI != "yandex:track:123456" {
		t.Fatalf("unexpected search results: items=%+v err=%v", items, err)
	}

	// 2. SyncYandexLibrary writes liked tracks and derived top artists into yandex_history.json.
	if err := reg.SyncYandexLibrary(context.Background()); err != nil {
		t.Fatalf("SyncYandexLibrary failed: %v", err)
	}
	reg.music.historyMu.Lock()
	store := reg.loadHistoryLocked()
	reg.music.historyMu.Unlock()
	if store.Library == nil || len(store.Library.LikedTracks) != 2 || store.Library.LikedTracks[0].URI != "yandex:track:101" {
		t.Fatalf("unexpected synced library: %+v", store.Library)
	}

	// 3. Play single URI sends playMusic over local Glagol WSS.
	if err := reg.playSingleSpotifyURI(context.Background(), "yandex:track:123456"); err != nil {
		t.Fatalf("playSingleSpotifyURI failed: %v", err)
	}

	// 4. querySoloistNow queries Glagol ping and translates playerState.
	st, _, err := reg.querySoloistNow(context.Background())
	if err != nil || st == nil || st.Status != "playing" || st.Item.URI != "yandex:track:123456" || st.Item.Decorations.Identity.Name != "Конь" {
		t.Fatalf("unexpected now state: %+v err=%v", st, err)
	}

	// 5. spotifyControl("next") pops from active smart wave queue and sends playMusic.
	reg.setActiveWaveQueue([]musicTrack{{URI: "yandex:track:102", Title: "Кукушка", Artist: "Кино"}})
	resNext := reg.spotifyControl(context.Background(), "next")
	if ok, _ := resNext["ok"].(bool); !ok {
		t.Fatalf("expected next control ok, got %+v", resNext)
	}

	// 6. Lyrics voice fast-path plays via Yandex Music catalog + Glagol.
	okL, outL, msgL := reg.StartSpotifyLyricsVoice(context.Background(), LyricsRequest{
		Lyrics:            "выйду ночью в поле с конем",
		GuessedArtist:     "Любэ",
		GuessedTitle:      "Конь",
		GuessedConfidence: "high",
	}, 3*time.Second)
	if !okL || outL != "confirmed" || !strings.Contains(msgL, "Конь") {
		t.Fatalf("expected lyrics voice confirmed, got ok=%v out=%q msg=%q", okL, outL, msgL)
	}

	// Check recorded Glagol commands.
	cmdMu.Lock()
	defer cmdMu.Unlock()
	var sawPlay123, sawPing, sawPlay102 bool
	for _, c := range commands {
		if c["command"] == "playMusic" && c["id"] == "123456" && c["type"] == "track" {
			sawPlay123 = true
		}
		if c["command"] == "playMusic" && c["id"] == "102" && c["type"] == "track" {
			sawPlay102 = true
		}
		if c["command"] == "ping" {
			sawPing = true
		}
	}
	if !sawPlay123 || !sawPing || !sawPlay102 {
		t.Fatalf("missing expected Glagol commands: %+v", commands)
	}
}

func TestKidsModeYandexMusicExplicitFiltering(t *testing.T) {
	if !isYandexExplicit(true, "", nil) {
		t.Fatal("expected explicit=true to be detected")
	}
	if !isYandexExplicit(false, "explicit", nil) {
		t.Fatal("expected contentWarning=explicit to be detected")
	}
	if !isYandexExplicit(false, "", []string{"explicit", "exclamationIcon:123"}) {
		t.Fatal("expected disclaimers=[explicit] to be detected")
	}
	if !isYandexExplicit(false, "", []string{"r18:test"}) {
		t.Fatal("expected disclaimers=[r18:test] to be detected")
	}
	if isYandexExplicit(false, "", []string{"exclamationIcon:123"}) {
		t.Fatal("did not expect non-explicit disclaimer to be blocked")
	}

	ymSrv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/search" {
			http.NotFound(w, r)
			return
		}
		typ := r.URL.Query().Get("type")
		text := strings.ToLower(r.URL.Query().Get("text"))
		switch {
		case typ == "track" && strings.Contains(text, "5 минут назад"):
			_ = json.NewEncoder(w).Encode(map[string]any{
				"result": map[string]any{
					"tracks": map[string]any{
						"results": []map[string]any{
							{
								"id":             501,
								"title":          "5 минут назад",
								"artists":        []map[string]any{{"id": 1, "name": "PHARAOH"}, {"id": 2, "name": "Boulevard Depo"}},
								"explicit":       true,
								"contentWarning": "explicit",
								"disclaimers":    []string{"explicit"},
							},
							{
								"id":       502,
								"title":    "пять минут назад",
								"artists":  []map[string]any{{"id": 3, "name": "T3tri"}},
								"explicit": false,
							},
						},
					},
				},
			})
		case typ == "artist" && strings.Contains(text, "pharaoh"):
			_ = json.NewEncoder(w).Encode(map[string]any{
				"result": map[string]any{
					"artists": map[string]any{
						"results": []map[string]any{
							{"id": 77, "name": "PHARAOH"},
						},
					},
				},
			})
		case typ == "track" && strings.Contains(text, "pharaoh"):
			_ = json.NewEncoder(w).Encode(map[string]any{
				"result": map[string]any{
					"tracks": map[string]any{
						"results": []map[string]any{
							{"id": 601, "title": "Дико, например", "artists": []map[string]any{{"name": "PHARAOH"}}, "explicit": true},
							{"id": 602, "title": "Black Siemens", "artists": []map[string]any{{"name": "PHARAOH"}}, "contentWarning": "explicit"},
							{"id": 603, "title": "Clean Track", "artists": []map[string]any{{"name": "PHARAOH"}}, "explicit": false},
						},
					},
				},
			})
		case typ == "track" && strings.Contains(text, "синий трактор"):
			_ = json.NewEncoder(w).Encode(map[string]any{
				"result": map[string]any{
					"tracks": map[string]any{
						"results": []map[string]any{
							{"id": 701, "title": "Синий трактор", "artists": []map[string]any{{"name": "Пародия"}}, "disclaimers": []string{"explicit"}},
							{"id": 702, "title": "Синий трактор", "artists": []map[string]any{{"name": "Синий трактор"}}, "explicit": false},
						},
					},
				},
			})
		default:
			_ = json.NewEncoder(w).Encode(map[string]any{"result": map[string]any{}})
		}
	}))
	defer ymSrv.Close()

	quasarSrv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/glagol/device_list":
			_ = json.NewEncoder(w).Encode(map[string]any{"devices": []map[string]any{{"id": "d1", "platform": "yandexmini_2"}}})
		case "/glagol/token":
			_ = json.NewEncoder(w).Encode(map[string]any{"status": "ok", "token": "tok"})
		}
	}))
	defer quasarSrv.Close()

	var cmdMu sync.Mutex
	var playedIDs []string
	glagolSrv := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		conn, err := websocket.Accept(w, r, &websocket.AcceptOptions{InsecureSkipVerify: true})
		if err != nil {
			return
		}
		defer conn.Close(websocket.StatusNormalClosure, "")
		_, data, err := conn.Read(r.Context())
		if err != nil {
			return
		}
		var env map[string]any
		_ = json.Unmarshal(data, &env)
		if payload, ok := env["payload"].(map[string]any); ok && payload["command"] == "playMusic" {
			cmdMu.Lock()
			playedIDs = append(playedIDs, payload["id"].(string))
			cmdMu.Unlock()
		}
		_ = conn.Write(r.Context(), websocket.MessageText, []byte(`{"state":{"aliceState":"IDLE"}}`))
	}))
	defer glagolSrv.Close()

	cfg := config.Default()
	cfg.DataDir = t.TempDir()
	cfg.Assistant.KidsMode = true
	cfg.YandexMusic = config.YandexMusicConfig{Enabled: true, OAuthToken: "ym_tok", UserID: "42"}
	reg := NewRegistry(cfg, func(time.Duration) *http.Client { return ymSrv.Client() }, func(time.Duration) *http.Client { return ymSrv.Client() })
	reg.yandexAPIBase = ymSrv.URL
	reg.quasarAPIBase = quasarSrv.URL
	reg.glagolWSURL = "wss" + strings.TrimPrefix(glagolSrv.URL, "https")

	// 1. Explicit track "Pharaoh 5 минут назад" must be blocked (must NOT fall back to unrelated T3tri).
	ok1, out1, msg1 := reg.StartSpotifySearchVoice(context.Background(), "Pharaoh 5 минут назад", "track", "", "Включи Pharaoh 5 минут назад", 2*time.Second)
	if ok1 || out1 != "kids_blocked" || !strings.Contains(msg1, "детском режиме") {
		t.Fatalf("expected kids_blocked for explicit track, got ok=%v out=%q msg=%q", ok1, out1, msg1)
	}

	// 2. Artist "PHARAOH" (>=50% explicit tracks) must be blocked even on Yandex Music.
	ok2, out2, _ := reg.StartSpotifySearchVoice(context.Background(), "PHARAOH", "artist", "", "Включи Pharaoh", 2*time.Second)
	if ok2 || out2 != "kids_blocked" {
		t.Fatalf("expected kids_blocked for explicit artist, got ok=%v out=%q", ok2, out2)
	}

	// 3. Clean "Синий трактор" must play even though an explicit parody is also in search results.
	ok3, out3, _ := reg.StartSpotifySearchVoice(context.Background(), "Синий трактор", "track", "", "Включи Синий трактор", 2*time.Second)
	if !ok3 || out3 != "confirmed" {
		t.Fatalf("expected clean Синий трактор to play, got ok=%v out=%q", ok3, out3)
	}

	// 4. Unverified playlists must be blocked in Kids Mode.
	resPl := reg.spotifyPlaySearchWithContext(context.Background(), "мой плейлист", "playlist", "", "Включи мой плейлист")
	if ok, _ := resPl["ok"].(bool); ok || resPl["outcome"] != "kids_blocked" {
		t.Fatalf("expected playlist kids_blocked, got %+v", resPl)
	}

	cmdMu.Lock()
	defer cmdMu.Unlock()
	if len(playedIDs) != 1 || playedIDs[0] != "702" {
		t.Fatalf("expected only clean track 702 to play, got %v", playedIDs)
	}
}

func TestKidsModeYandexArtistDirectTracksAndHomonym(t *testing.T) {
	ymSrv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/search":
			typ := r.URL.Query().Get("type")
			text := strings.ToLower(r.URL.Query().Get("text"))
			switch {
			case typ == "artist" && strings.Contains(text, "ёлка"):
				_ = json.NewEncoder(w).Encode(map[string]any{
					"result": map[string]any{
						"artists": map[string]any{"results": []map[string]any{{"id": 219036, "name": "Ёлка"}}},
					},
				})
			case typ == "artist" && strings.Contains(text, "миа бойка"):
				_ = json.NewEncoder(w).Encode(map[string]any{
					"result": map[string]any{
						"artists": map[string]any{"results": []map[string]any{{"id": 6767066, "name": "MIA BOYKA"}}},
					},
				})
			case typ == "track" && strings.Contains(text, "миа бойка"):
				_ = json.NewEncoder(w).Encode(map[string]any{
					"result": map[string]any{
						"tracks": map[string]any{
							"results": []map[string]any{
								{"id": 888, "title": "Миа Бойка", "artists": []map[string]any{{"name": "ДругойРэпер"}}, "explicit": true},
							},
						},
					},
				})
			default:
				_ = json.NewEncoder(w).Encode(map[string]any{"result": map[string]any{}})
			}
		case "/artists/219036/tracks":
			_ = json.NewEncoder(w).Encode(map[string]any{
				"result": map[string]any{
					"tracks": []map[string]any{
						{"id": 27095888, "title": "Грею счастье", "artists": []map[string]any{{"name": "Ёлка"}}, "disclaimers": []string{}},
						{"id": 25684531, "title": "Прованс", "artists": []map[string]any{{"name": "Ёлка"}}, "disclaimers": []string{}},
					},
				},
			})
		case "/artists/6767066/tracks":
			_ = json.NewEncoder(w).Encode(map[string]any{
				"result": map[string]any{
					"tracks": []map[string]any{
						{"id": 999, "title": "ЭКСПОНАТ", "artists": []map[string]any{{"name": "MIA BOYKA"}}, "disclaimers": []string{}},
					},
				},
			})
		default:
			http.NotFound(w, r)
		}
	}))
	defer ymSrv.Close()

	quasarSrv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/glagol/device_list":
			_ = json.NewEncoder(w).Encode(map[string]any{"devices": []map[string]any{{"id": "d1", "platform": "yandexmini_2"}}})
		case "/glagol/token":
			_ = json.NewEncoder(w).Encode(map[string]any{"status": "ok", "token": "tok"})
		}
	}))
	defer quasarSrv.Close()

	var cmdMu sync.Mutex
	var playedIDs []string
	glagolSrv := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		conn, err := websocket.Accept(w, r, &websocket.AcceptOptions{InsecureSkipVerify: true})
		if err != nil {
			return
		}
		defer conn.Close(websocket.StatusNormalClosure, "")
		_, data, err := conn.Read(r.Context())
		if err != nil {
			return
		}
		var env map[string]any
		_ = json.Unmarshal(data, &env)
		if payload, ok := env["payload"].(map[string]any); ok && payload["command"] == "playMusic" {
			cmdMu.Lock()
			playedIDs = append(playedIDs, payload["id"].(string))
			cmdMu.Unlock()
		}
		_ = conn.Write(r.Context(), websocket.MessageText, []byte(`{"state":{"aliceState":"IDLE"}}`))
	}))
	defer glagolSrv.Close()

	cfg := config.Default()
	cfg.DataDir = t.TempDir()
	cfg.Assistant.KidsMode = true
	cfg.YandexMusic = config.YandexMusicConfig{Enabled: true, OAuthToken: "ym_tok", UserID: "42"}
	reg := NewRegistry(cfg, func(time.Duration) *http.Client { return ymSrv.Client() }, func(time.Duration) *http.Client { return ymSrv.Client() })
	reg.yandexAPIBase = ymSrv.URL
	reg.quasarAPIBase = quasarSrv.URL
	reg.glagolWSURL = "wss" + strings.TrimPrefix(glagolSrv.URL, "https")

	// 1. Clean artist "Ёлка" plays via /artists/219036/tracks (never falsely blocked as explicit=0/0).
	ok1, out1, msg1 := reg.StartSpotifySearchVoice(context.Background(), "Ёлка", "artist", "", "Включи ёлка", 2*time.Second)
	if !ok1 || out1 != "confirmed" {
		t.Fatalf("expected clean artist Ёлка to play, got ok=%v out=%q msg=%q", ok1, out1, msg1)
	}

	// 2. Explicit homonym track "Миа Бойка" falls back to clean artist "MIA BOYKA".
	ok2, out2, msg2 := reg.StartSpotifySearchVoice(context.Background(), "Миа Бойка", "track", "", "Включи миа бойка", 2*time.Second)
	if !ok2 || out2 != "confirmed" {
		t.Fatalf("expected homonym track Миа Бойка to fall back to clean artist MIA BOYKA, got ok=%v out=%q msg=%q", ok2, out2, msg2)
	}

	cmdMu.Lock()
	defer cmdMu.Unlock()
	if len(playedIDs) != 2 || playedIDs[0] != "27095888" || playedIDs[1] != "999" {
		t.Fatalf("expected [27095888, 999], got %v", playedIDs)
	}
}
