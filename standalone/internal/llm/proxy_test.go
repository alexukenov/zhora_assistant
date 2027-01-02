package llm

import (
	"bytes"
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"path/filepath"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"github.com/alexukenov/zhora_assistant/standalone/internal/config"
	"github.com/alexukenov/zhora_assistant/standalone/internal/tools"
	"github.com/alexukenov/zhora_assistant/standalone/internal/vpn"
)

func TestChatCompletionsMarkdownStripAndSpeakerTag(t *testing.T) {
	mockLLM := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		_ = json.NewEncoder(w).Encode(map[string]any{
			"choices": []map[string]any{{
				"message": map[string]any{
					"role":    "assistant",
					"content": "**Привет!**\n- Вот [ссылка](https://example.com)\n`код`",
				},
			}},
		})
	}))
	defer mockLLM.Close()

	cfg := config.Default()
	cfg.DataDir = t.TempDir()
	cfg.LLM.BaseURL = mockLLM.URL
	cfg.LLM.APIKey = "test-key"
	cfg.Assistant.Voice = "zahar"

	vpnMgr := vpn.NewManager()
	reg := tools.NewRegistry(cfg, vpnMgr.HTTPClient, vpn.DirectHTTPClient)
	srv := NewServer(cfg, vpnMgr, reg, "test")

	body, _ := json.Marshal(map[string]any{
		"messages": []map[string]any{{"role": "user", "content": "Привет"}},
		"stream":   false,
	})
	req := httptest.NewRequest(http.MethodPost, "/v1/chat/completions", bytes.NewReader(body))
	rec := httptest.NewRecorder()
	srv.Handler().ServeHTTP(rec, req)

	if rec.Code != http.StatusOK {
		t.Fatalf("expected 200, got %d: %s", rec.Code, rec.Body.String())
	}
	var out struct {
		Choices []struct {
			Message struct {
				Content string `json:"content"`
			} `json:"message"`
		} `json:"choices"`
	}
	if err := json.Unmarshal(rec.Body.Bytes(), &out); err != nil {
		t.Fatalf("decode error: %v", err)
	}
	got := out.Choices[0].Message.Content
	if !strings.HasPrefix(got, `<speaker voice="zahar">`) || strings.Contains(got, `</speaker>`) {
		t.Fatalf("unexpected speaker tag: %q", got)
	}
	if strings.Contains(got, "**") || strings.Contains(got, "https://") || strings.Contains(got, "`") {
		t.Fatalf("markdown not stripped: %q", got)
	}
	if p := formatForSpeech("Привет", "zahar:pitch_down"); p != `<speaker voice="zahar" effect="pitch_down">Привет` {
		t.Fatalf("unexpected pitch_down tag: %q", p)
	}
	if p := formatForSpeech("Привет", "ermil:pitch_down"); p != `<speaker voice="ermil" effect="pitch_down">Привет` {
		t.Fatalf("unexpected ermil pitch_down tag: %q", p)
	}
	if p := formatForSpeech("Привет", "zahar:fast"); p != `<speaker voice="zahar" speed="1.15">Привет` {
		t.Fatalf("unexpected fast tag: %q", p)
	}
	if p := formatForSpeech("Привет", "dude"); p != `<speaker voice="ermil">Привет` {
		t.Fatalf("expected legacy alias dude -> ermil, got %q", p)
	}
	if def := config.Default().Assistant.Voice; def != "ermil" {
		t.Fatalf("expected default voice ermil, got %q", def)
	}
	if p := formatForSpeech("Привет", ""); p != `<speaker voice="ermil">Привет` {
		t.Fatalf("expected empty voice fallback -> ermil, got %q", p)
	}
}

func TestThoughtSignaturePreservedAcrossToolRounds(t *testing.T) {
	var round atomic.Int32
	var round2Body []byte
	mockLLM := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		n := round.Add(1)
		if n == 1 {
			_ = json.NewEncoder(w).Encode(map[string]any{
				"choices": []map[string]any{{
					"message": map[string]any{
						"role": "assistant",
						"tool_calls": []map[string]any{{
							"id":   "call_sig",
							"type": "function",
							"extra_content": map[string]any{
								"google": map[string]any{
									"thought_signature": "SIG_XYZ_12345",
								},
							},
							"function": map[string]any{
								"name":      "notes_manage",
								"arguments": `{"action":"add","text":"проверка"}`,
							},
						}},
					},
				}},
			})
			return
		}
		buf := new(bytes.Buffer)
		_, _ = buf.ReadFrom(r.Body)
		round2Body = buf.Bytes()
		_ = json.NewEncoder(w).Encode(map[string]any{
			"choices": []map[string]any{{
				"message": map[string]any{
					"role":    "assistant",
					"content": "Готово, записал.",
				},
			}},
		})
	}))
	defer mockLLM.Close()

	cfg := config.Default()
	cfg.DataDir = t.TempDir()
	cfg.LLM.BaseURL = mockLLM.URL
	cfg.LLM.APIKey = "test-key"

	vpnMgr := vpn.NewManager()
	reg := tools.NewRegistry(cfg, vpnMgr.HTTPClient, vpn.DirectHTTPClient)
	srv := NewServer(cfg, vpnMgr, reg, "test")

	body, _ := json.Marshal(map[string]any{
		"messages": []map[string]any{{"role": "user", "content": "Запиши в заметки проверка"}},
	})
	req := httptest.NewRequest(http.MethodPost, "/v1/chat/completions", bytes.NewReader(body))
	rec := httptest.NewRecorder()
	srv.Handler().ServeHTTP(rec, req)

	if rec.Code != http.StatusOK {
		t.Fatalf("expected 200, got %d: %s", rec.Code, rec.Body.String())
	}
	if !strings.Contains(string(round2Body), "SIG_XYZ_12345") {
		t.Fatalf("thought_signature dropped in round 2 payload: %s", string(round2Body))
	}
	if !strings.Contains(string(round2Body), "extra_content") {
		t.Fatalf("extra_content dropped in round 2 payload: %s", string(round2Body))
	}
}

func TestFallbackReplyAfterSuccessfulToolFailure(t *testing.T) {
	var round atomic.Int32
	mockLLM := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		n := round.Add(1)
		if n == 1 {
			_ = json.NewEncoder(w).Encode(map[string]any{
				"choices": []map[string]any{{
					"message": map[string]any{
						"role": "assistant",
						"tool_calls": []map[string]any{{
							"id":   "call_ok",
							"type": "function",
							"function": map[string]any{
								"name":      "notes_manage",
								"arguments": `{"action":"add","text":"хлеб"}`,
							},
						}},
					},
				}},
			})
			return
		}
		w.WriteHeader(http.StatusBadRequest)
		_, _ = w.Write([]byte(`{"error":"bad round 2"}`))
	}))
	defer mockLLM.Close()

	cfg := config.Default()
	cfg.DataDir = t.TempDir()
	cfg.LLM.BaseURL = mockLLM.URL
	cfg.LLM.APIKey = "test-key"

	vpnMgr := vpn.NewManager()
	reg := tools.NewRegistry(cfg, vpnMgr.HTTPClient, vpn.DirectHTTPClient)
	srv := NewServer(cfg, vpnMgr, reg, "test")

	body, _ := json.Marshal(map[string]any{
		"messages": []map[string]any{{"role": "user", "content": "Запиши в заметки хлеб"}},
	})
	req := httptest.NewRequest(http.MethodPost, "/v1/chat/completions", bytes.NewReader(body))
	rec := httptest.NewRecorder()
	srv.Handler().ServeHTTP(rec, req)

	if rec.Code != http.StatusOK {
		t.Fatalf("expected graceful 200 fallback, got %d: %s", rec.Code, rec.Body.String())
	}
	if !strings.Contains(rec.Body.String(), "Записал заметку") {
		t.Fatalf("expected tool fallback message, got %s", rec.Body.String())
	}
}

func TestSanitizeModelReplyStripsFakeActionJSON(t *testing.T) {
	raw := "Привет, Лёха! Календарь пока не привязан.\n\n{\n  \"action\": \"check_calendar_connection\",\n  \"parameters\": {}\n}"
	got := sanitizeModelReply(raw)
	if strings.Contains(got, "action") || strings.Contains(got, "check_calendar_connection") || strings.Contains(got, "{") {
		t.Fatalf("expected fake action json stripped, got %q", got)
	}
	if got != "Привет, Лёха! Календарь пока не привязан." {
		t.Fatalf("unexpected sanitized reply: %q", got)
	}

	fenced := "Вот ответ.\n```json\n{\"action\": \"do_something\", \"parameters\": {\"nested\": {\"a\": 1}}}\n```\nКонец."
	gotFenced := sanitizeModelReply(fenced)
	if strings.Contains(gotFenced, "do_something") || strings.Contains(gotFenced, "```") {
		t.Fatalf("expected fenced action json stripped, got %q", gotFenced)
	}
	if !strings.Contains(gotFenced, "Вот ответ.") || !strings.Contains(gotFenced, "Конец.") {
		t.Fatalf("lost prose around fenced json: %q", gotFenced)
	}

	clean := "Обычный текст со ссылкой https://example.com/a?b=1"
	if sanitizeModelReply(clean) != clean {
		t.Fatalf("clean reply modified: %q", sanitizeModelReply(clean))
	}
}

func TestChatCompletionsToolCallNotes(t *testing.T) {
	var round atomic.Int32
	mockLLM := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		n := round.Add(1)
		if n == 1 {
			_ = json.NewEncoder(w).Encode(map[string]any{
				"choices": []map[string]any{{
					"message": map[string]any{
						"role": "assistant",
						"tool_calls": []map[string]any{{
							"id":   "call_1",
							"type": "function",
							"function": map[string]any{
								"name":      "notes_manage",
								"arguments": `{"action":"add","text":"купить молоко"}`,
							},
						}},
					},
				}},
			})
			return
		}
		_ = json.NewEncoder(w).Encode(map[string]any{
			"choices": []map[string]any{{
				"message": map[string]any{
					"role":    "assistant",
					"content": "Записал купить молоко.",
				},
			}},
		})
	}))
	defer mockLLM.Close()

	dataDir := t.TempDir()
	cfg := config.Default()
	cfg.DataDir = dataDir
	cfg.LLM.BaseURL = mockLLM.URL
	cfg.LLM.APIKey = "test-key"

	vpnMgr := vpn.NewManager()
	reg := tools.NewRegistry(cfg, vpnMgr.HTTPClient, vpn.DirectHTTPClient)
	srv := NewServer(cfg, vpnMgr, reg, "test")

	body, _ := json.Marshal(map[string]any{
		"messages": []map[string]any{{"role": "user", "content": "Запиши в заметки купить молоко"}},
	})
	req := httptest.NewRequest(http.MethodPost, "/v1/chat/completions", bytes.NewReader(body))
	rec := httptest.NewRecorder()
	srv.Handler().ServeHTTP(rec, req)

	if rec.Code != http.StatusOK {
		t.Fatalf("expected 200, got %d: %s", rec.Code, rec.Body.String())
	}
	if !strings.Contains(rec.Body.String(), "Записал купить молоко") {
		t.Fatalf("unexpected reply: %s", rec.Body.String())
	}
	notesPath := filepath.Join(dataDir, "notes.json")
	if _, err := filepath.Glob(notesPath); err != nil {
		t.Fatalf("notes check error: %v", err)
	}
}

func TestSupportsNoReasoning(t *testing.T) {
	cfg := config.Default()
	cfg.LLM.BaseURL = "https://generativelanguage.googleapis.com/v1beta/openai"
	srv := NewServer(cfg, vpn.NewManager(), tools.NewRegistry(cfg, vpn.DirectHTTPClient, vpn.DirectHTTPClient), "test")

	if !srv.supportsNoReasoning("gemini-3.1-flash-lite") {
		t.Fatal("expected reasoning_effort=none for gemini-3.1-flash-lite on googleapis")
	}
	if srv.supportsNoReasoning("gemini-3.5-flash") {
		t.Fatal("did not expect reasoning_effort=none for gemini-3.5-flash")
	}
	cfg.LLM.BaseURL = "https://api.openai.com/v1"
	srv2 := NewServer(cfg, vpn.NewManager(), tools.NewRegistry(cfg, vpn.DirectHTTPClient, vpn.DirectHTTPClient), "test")
	if srv2.supportsNoReasoning("gemini-3.1-flash-lite") {
		t.Fatal("did not expect reasoning_effort=none for non-googleapis base url")
	}
}

func TestCallUpstreamExitsImmediatelyOnCanceledContext(t *testing.T) {
	var hits atomic.Int32
	mockLLM := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		hits.Add(1)
		time.Sleep(200 * time.Millisecond)
		w.WriteHeader(http.StatusOK)
	}))
	defer mockLLM.Close()

	cfg := config.Default()
	cfg.DataDir = t.TempDir()
	cfg.LLM.BaseURL = mockLLM.URL
	cfg.LLM.APIKey = "test-key"
	cfg.LLM.Model = "m1"
	cfg.LLM.FallbackModels = []string{"m2", "m3"}

	vpnMgr := vpn.NewManager()
	srv := NewServer(cfg, vpnMgr, tools.NewRegistry(cfg, vpnMgr.HTTPClient, vpn.DirectHTTPClient), "test")

	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	_, _, err := srv.callUpstreamWithFallback(ctx, map[string]any{"messages": []any{}}, true)
	if err == nil {
		t.Fatal("expected error for canceled context")
	}
	if hits.Load() != 0 {
		t.Fatalf("expected 0 upstream calls on canceled context, got %d", hits.Load())
	}
}

func TestVoiceFallbackWhenFirstModelStalls(t *testing.T) {
	var m1Hits, m2Hits atomic.Int32
	mockLLM := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		var body map[string]any
		_ = json.NewDecoder(r.Body).Decode(&body)
		model, _ := body["model"].(string)
		if model == "slow-model" {
			m1Hits.Add(1)
			w.WriteHeader(http.StatusServiceUnavailable)
			return
		}
		m2Hits.Add(1)
		_ = json.NewEncoder(w).Encode(map[string]any{
			"choices": []map[string]any{{
				"message": map[string]any{"role": "assistant", "content": "Успел ответить"},
			}},
		})
	}))
	defer mockLLM.Close()

	cfg := config.Default()
	cfg.DataDir = t.TempDir()
	cfg.LLM.BaseURL = mockLLM.URL
	cfg.LLM.APIKey = "k"
	cfg.LLM.Model = "slow-model"
	cfg.LLM.FallbackModels = []string{"fast-model"}

	vpnMgr := vpn.NewManager()
	srv := NewServer(cfg, vpnMgr, tools.NewRegistry(cfg, vpnMgr.HTTPClient, vpn.DirectHTTPClient), "test")
	msg, _, err := srv.callUpstreamWithFallback(context.Background(), map[string]any{"messages": []any{}}, true)
	if err != nil {
		t.Fatalf("expected fallback success, got %v", err)
	}
	if msg.Content != "Успел ответить" || m1Hits.Load() != 1 || m2Hits.Load() != 1 {
		t.Fatalf("unexpected fallback behavior: msg=%v m1=%d m2=%d", msg.Content, m1Hits.Load(), m2Hits.Load())
	}
}

func TestVoiceSpotifyToolReturnsImmediatelyWithoutSecondRound(t *testing.T) {
	var rounds atomic.Int32
	mockLLM := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		n := rounds.Add(1)
		if n > 1 {
			t.Errorf("expected single LLM round for voice spotify action, got round %d", n)
		}
		_ = json.NewEncoder(w).Encode(map[string]any{
			"choices": []map[string]any{{
				"message": map[string]any{
					"role": "assistant",
					"tool_calls": []map[string]any{{
						"id":   "sp1",
						"type": "function",
						"function": map[string]any{
							"name":      "spotify_play_search",
							"arguments": `{"query":"morning energy","kind":"playlist"}`,
						},
					}},
				},
			}},
		})
	}))
	defer mockLLM.Close()

	cfg := config.Default()
	cfg.DataDir = t.TempDir()
	cfg.LLM.BaseURL = mockLLM.URL
	cfg.LLM.APIKey = "k"
	cfg.Spotify = config.SpotifyConfig{Enabled: true, ClientID: "", ClientSecret: ""}

	vpnMgr := vpn.NewManager()
	reg := tools.NewRegistry(cfg, vpnMgr.HTTPClient, vpn.DirectHTTPClient)
	srv := NewServer(cfg, vpnMgr, reg, "test")

	body, _ := json.Marshal(map[string]any{
		"messages": []map[string]any{{"role": "user", "content": "Включи что-нибудь для пробуждения"}},
	})
	req := httptest.NewRequest(http.MethodPost, "/v1/chat/completions", bytes.NewReader(body))
	rec := httptest.NewRecorder()
	srv.Handler().ServeHTTP(rec, req)

	if rec.Code != http.StatusOK {
		t.Fatalf("expected 200, got %d: %s", rec.Code, rec.Body.String())
	}
	// Fast-path or redirected playlist should return friendly preflight error (missing Spotify creds) without round 2.
	if !strings.Contains(rec.Body.String(), "Client ID") {
		t.Fatalf("expected friendly preflight message, got: %s", rec.Body.String())
	}
	if rounds.Load() > 1 {
		t.Fatalf("expected <=1 LLM round, got %d", rounds.Load())
	}
}

func TestVoiceHedgedRequestBeatsSlowPrimary(t *testing.T) {
	mockLLM := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		var body map[string]any
		_ = json.NewDecoder(r.Body).Decode(&body)
		model, _ := body["model"].(string)
		if model == "slow-primary" {
			select {
			case <-time.After(600 * time.Millisecond):
			case <-r.Context().Done():
				return
			}
		} else {
			time.Sleep(10 * time.Millisecond)
		}
		_ = json.NewEncoder(w).Encode(map[string]any{
			"choices": []map[string]any{{
				"message": map[string]any{"role": "assistant", "content": "from:" + model},
			}},
		})
	}))
	defer mockLLM.Close()

	cfg := config.Default()
	cfg.DataDir = t.TempDir()
	cfg.LLM.BaseURL = mockLLM.URL
	cfg.LLM.APIKey = "k"
	cfg.LLM.Model = "slow-primary"
	cfg.LLM.FallbackModels = []string{"fast-hedge"}

	vpnMgr := vpn.NewManager()
	srv := NewServer(cfg, vpnMgr, tools.NewRegistry(cfg, vpnMgr.HTTPClient, vpn.DirectHTTPClient), "test")
	srv.hedgeDelay = 60 * time.Millisecond

	start := time.Now()
	msg, _, err := srv.callUpstreamWithFallback(context.Background(), map[string]any{"messages": []any{}}, true)
	elapsed := time.Since(start)
	if err != nil {
		t.Fatalf("expected hedged success, got %v", err)
	}
	if msg.Content != "from:fast-hedge" {
		t.Fatalf("expected hedge win from fast-hedge, got %v", msg.Content)
	}
	if elapsed > 250*time.Millisecond {
		t.Fatalf("expected hedged response <250ms, got %v", elapsed)
	}
}

func TestCircuitBreakerSkipsDead404And503Models(t *testing.T) {
	var m1Hits, m2Hits atomic.Int32
	mockLLM := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		var body map[string]any
		_ = json.NewDecoder(r.Body).Decode(&body)
		model, _ := body["model"].(string)
		if model == "dead-404" {
			m1Hits.Add(1)
			w.WriteHeader(http.StatusNotFound)
			return
		}
		m2Hits.Add(1)
		_ = json.NewEncoder(w).Encode(map[string]any{
			"choices": []map[string]any{{
				"message": map[string]any{"role": "assistant", "content": "ok:" + model},
			}},
		})
	}))
	defer mockLLM.Close()

	cfg := config.Default()
	cfg.DataDir = t.TempDir()
	cfg.LLM.BaseURL = mockLLM.URL
	cfg.LLM.APIKey = "k"
	cfg.LLM.Model = "dead-404"
	cfg.LLM.FallbackModels = []string{"healthy-model"}

	vpnMgr := vpn.NewManager()
	srv := NewServer(cfg, vpnMgr, tools.NewRegistry(cfg, vpnMgr.HTTPClient, vpn.DirectHTTPClient), "test")

	msg1, _, err := srv.callUpstreamWithFallback(context.Background(), map[string]any{"messages": []any{}}, false)
	if err != nil || msg1.Content != "ok:healthy-model" {
		t.Fatalf("call 1 failed: msg=%v err=%v", msg1.Content, err)
	}
	if m1Hits.Load() != 1 || m2Hits.Load() != 1 {
		t.Fatalf("unexpected call 1 hits: m1=%d m2=%d", m1Hits.Load(), m2Hits.Load())
	}

	msg2, _, err := srv.callUpstreamWithFallback(context.Background(), map[string]any{"messages": []any{}}, false)
	if err != nil || msg2.Content != "ok:healthy-model" {
		t.Fatalf("call 2 failed: msg=%v err=%v", msg2.Content, err)
	}
	if m1Hits.Load() != 1 || m2Hits.Load() != 2 {
		t.Fatalf("expected dead model skipped on call 2, got m1=%d m2=%d", m1Hits.Load(), m2Hits.Load())
	}
}

func TestVoiceLyricsToolRunsAsyncWithoutSecondRound(t *testing.T) {
	var rounds atomic.Int32
	mockLLM := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		n := rounds.Add(1)
		if n > 1 {
			t.Errorf("expected single LLM round for voice lyrics search, got round %d", n)
		}
		_ = json.NewEncoder(w).Encode(map[string]any{
			"choices": []map[string]any{{
				"message": map[string]any{
					"role": "assistant",
					"tool_calls": []map[string]any{{
						"id":   "lyr1",
						"type": "function",
						"function": map[string]any{
							"name":      "spotify_find_by_lyrics",
							"arguments": `{"lyrics":"мы идем с конем по полю вдвоем","guessed_artist":"Любэ","guessed_title":"Конь","guessed_confidence":"high","search_query":"мы идем с конем"}`,
						},
					}},
				},
			}},
		})
	}))
	defer mockLLM.Close()

	cfg := config.Default()
	cfg.DataDir = t.TempDir()
	cfg.LLM.BaseURL = mockLLM.URL
	cfg.LLM.APIKey = "k"
	cfg.Spotify = config.SpotifyConfig{Enabled: true, ClientID: "id", ClientSecret: "sec"}

	vpnMgr := vpn.NewManager()
	reg := tools.NewRegistry(cfg, vpnMgr.HTTPClient, vpn.DirectHTTPClient)
	// Mock soloist unavailable so preflight fails cleanly, or verify async path if ok.
	// Here we check that the lyrics tool does NOT trigger a 2nd LLM round.
	srv := NewServer(cfg, vpnMgr, reg, "test")

	body, _ := json.Marshal(map[string]any{
		"messages": []map[string]any{{"role": "user", "content": "Включи песню где поётся мы идём с конём по полю вдвоём"}},
	})
	req := httptest.NewRequest(http.MethodPost, "/v1/chat/completions", bytes.NewReader(body))
	rec := httptest.NewRecorder()
	srv.Handler().ServeHTTP(rec, req)

	if rec.Code != http.StatusOK {
		t.Fatalf("expected 200, got %d: %s", rec.Code, rec.Body.String())
	}
	if rounds.Load() != 1 {
		t.Fatalf("expected exactly 1 LLM round, got %d", rounds.Load())
	}
	reg.CancelMusicJobs()
}

func TestStaleVoiceHistoryPrunedAfterLongGap(t *testing.T) {
	var captured atomic.Value
	mockLLM := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		var body map[string]any
		_ = json.NewDecoder(r.Body).Decode(&body)
		b, _ := json.Marshal(body)
		captured.Store(string(b))
		_ = json.NewEncoder(w).Encode(map[string]any{
			"choices": []map[string]any{{
				"message": map[string]any{"role": "assistant", "content": "Ой, не мешаю."},
			}},
		})
	}))
	defer mockLLM.Close()

	cfg := config.Default()
	cfg.DataDir = t.TempDir()
	cfg.LLM.BaseURL = mockLLM.URL
	cfg.LLM.APIKey = "k"
	cfg.Spotify = config.SpotifyConfig{Enabled: true, ClientID: "id", ClientSecret: "sec"}

	vpnMgr := vpn.NewManager()
	reg := tools.NewRegistry(cfg, vpnMgr.HTTPClient, vpn.DirectHTTPClient)
	reg.SetSoloistExec(func(ctx context.Context, args ...string) (string, error) {
		return `{"status":"playing","is_active":true,"item":{"uri":"spotify:track:6Q0XxeglijhhQFhugdOhJb","decorations":{"identity":{"name":"Мой дом"},"playback":{"duration_ms":200000},"creators":[{"entity":{"decorations":{"identity":{"name":"Лирида"}}}}]}},"position":{"position_ms":45000}}`, nil
	})
	srv := NewServer(cfg, vpnMgr, reg, "test")
	srv.lastVoiceAt = time.Now().Add(-10 * time.Minute)

	body, _ := json.Marshal(map[string]any{
		"messages": []map[string]any{
			{"role": "user", "content": "Старый вопрос"},
			{"role": "assistant", "content": "Не расслышал слова из песни"},
			{"role": "user", "content": "Я тебя знаю ровно 1000 лет"},
		},
	})
	req := httptest.NewRequest(http.MethodPost, "/v1/chat/completions", bytes.NewReader(body))
	rec := httptest.NewRecorder()
	srv.Handler().ServeHTTP(rec, req)

	if rec.Code != http.StatusOK {
		t.Fatalf("expected 200, got %d: %s", rec.Code, rec.Body.String())
	}
	payloadStr, _ := captured.Load().(string)
	if strings.Contains(payloadStr, "Не расслышал слова из песни") || strings.Contains(payloadStr, "Старый вопрос") {
		t.Fatalf("expected stale history pruned after 10m gap, got payload=%s", payloadStr)
	}
	if !strings.Contains(payloadStr, "Лирида — Мой дом") || !strings.Contains(payloadStr, "ИГРАЕТ") {
		t.Fatalf("expected live playback context in system prompt, got payload=%s", payloadStr)
	}
}

func TestVoiceIncludesSpotifyControlWhenMusicPlaying(t *testing.T) {
	var captured atomic.Value
	mockLLM := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		var body map[string]any
		_ = json.NewDecoder(r.Body).Decode(&body)
		b, _ := json.Marshal(body)
		captured.Store(string(b))
		_ = json.NewEncoder(w).Encode(map[string]any{
			"choices": []map[string]any{{
				"message": map[string]any{"role": "assistant", "content": "Понял, молчу."},
			}},
		})
	}))
	defer mockLLM.Close()

	cfg := config.Default()
	cfg.DataDir = t.TempDir()
	cfg.LLM.BaseURL = mockLLM.URL
	cfg.LLM.APIKey = "k"
	cfg.Spotify = config.SpotifyConfig{Enabled: true, ClientID: "id", ClientSecret: "sec"}

	vpnMgr := vpn.NewManager()
	reg := tools.NewRegistry(cfg, vpnMgr.HTTPClient, vpn.DirectHTTPClient)
	reg.SetSoloistExec(func(ctx context.Context, args ...string) (string, error) {
		return `{"status":"playing","is_active":true,"item":{"uri":"spotify:track:6Q0XxeglijhhQFhugdOhJb","decorations":{"identity":{"name":"Мой дом"},"playback":{"duration_ms":200000},"creators":[{"entity":{"decorations":{"identity":{"name":"Лирида"}}}}]}},"position":{"position_ms":45000}}`, nil
	})
	srv := NewServer(cfg, vpnMgr, reg, "test")

	body, _ := json.Marshal(map[string]any{
		"messages": []map[string]any{{"role": "user", "content": "Я пою, отстань"}},
	})
	req := httptest.NewRequest(http.MethodPost, "/v1/chat/completions", bytes.NewReader(body))
	rec := httptest.NewRecorder()
	srv.Handler().ServeHTTP(rec, req)

	if rec.Code != http.StatusOK {
		t.Fatalf("expected 200, got %d: %s", rec.Code, rec.Body.String())
	}
	payloadStr, _ := captured.Load().(string)
	if !strings.Contains(payloadStr, `"spotify_control"`) || !strings.Contains(payloadStr, `"cancel"`) || !strings.Contains(payloadStr, `"restart"`) {
		t.Fatalf("expected spotify_control with cancel/restart included while music playing, got payload=%s", payloadStr)
	}
	if !strings.Contains(payloadStr, "Лирида — Мой дом") {
		t.Fatalf("expected currently playing track in prompt, got payload=%s", payloadStr)
	}
}

func TestSystemPromptIntentAndCancelGuidance(t *testing.T) {
	cfg := config.Default()
	cfg.DataDir = t.TempDir()
	cfg.Spotify = config.SpotifyConfig{Enabled: true, ClientID: "id", ClientSecret: "sec"}

	vpnMgr := vpn.NewManager()
	reg := tools.NewRegistry(cfg, vpnMgr.HTTPClient, vpn.DirectHTTPClient)
	srv := NewServer(cfg, vpnMgr, reg, "test")

	p := srv.buildSystemPrompt(false, true, "Обстановка в комнате: прямо сейчас в колонке ИГРАЕТ трек «Таривердиев — Снег над Ленинградом».")
	for _, want := range []string{
		"Различай разговор О музыке и просьбу ВКЛЮЧИТЬ музыку",
		"Оценивай ИТОГОВОЕ намерение всей фразы целиком",
		`spotify_control(action="cancel")`,
		"просто замолчать недостаточно",
		`spotify_control(action="pause")`,
		"НИКОГДА не говори «выключил / остановил / поставил на паузу / переключил / продолжил»",
	} {
		if !strings.Contains(p, want) {
			t.Fatalf("system prompt missing %q:\n%s", want, p)
		}
	}

	ctrlOnly := []tools.ToolDef{{Type: "function", Function: tools.ToolFunction{Name: "spotify_control"}}}
	pCtrl := srv.buildSystemPromptForTools(false, ctrlOnly, "Обстановка в комнате: прямо сейчас в колонке ИГРАЕТ трек «Ghostkeeper».")
	for _, want := range []string{
		`spotify_control(action="pause")`,
		"НИКОГДА не говори «выключил / остановил / поставил на паузу / переключил / продолжил»",
	} {
		if !strings.Contains(pCtrl, want) {
			t.Fatalf("control-only system prompt missing %q:\n%s", want, pCtrl)
		}
	}
}

func TestSystemPromptThematicAndTruncatedGuidance(t *testing.T) {
	cfg := config.Default()
	cfg.DataDir = t.TempDir()
	cfg.Spotify = config.SpotifyConfig{Enabled: true, ClientID: "id", ClientSecret: "sec"}

	vpnMgr := vpn.NewManager()
	reg := tools.NewRegistry(cfg, vpnMgr.HTTPClient, vpn.DirectHTTPClient)
	srv := NewServer(cfg, vpnMgr, reg, "test")

	p := srv.buildSystemPrompt(false, true, "")
	for _, want := range []string{
		"советские новогодние песни",
		"НЕ вызывай spotify_find_by_lyrics, если просят подборку",
		"Не расслышал до конца, что именно включить?",
	} {
		if !strings.Contains(p, want) {
			t.Fatalf("system prompt missing %q:\n%s", want, p)
		}
	}
}

func TestBuildSystemPromptKidsMode(t *testing.T) {
	cfg := config.Default()
	cfg.DataDir = t.TempDir()
	cfg.Assistant.KidsMode = true
	cfg.Assistant.AllowProfanityMirror = true
	cfg.Assistant.CustomPrompt = "Будь максимально строгим."

	vpnMgr := vpn.NewManager()
	reg := tools.NewRegistry(cfg, vpnMgr.HTTPClient, vpn.DirectHTTPClient)
	srv := NewServer(cfg, vpnMgr, reg, "test")

	pKids := srv.buildSystemPrompt(false, false, "")
	if !strings.Contains(pKids, "ДЕТСКИЙ РЕЖИМ") {
		t.Fatalf("expected Kids Mode guidance in prompt, got:\n%s", pKids)
	}
	if !strings.Contains(pKids, "НЕ вызывай музыкальные инструменты") {
		t.Fatalf("expected Kids Mode explicit music refusal rule in prompt, got:\n%s", pKids)
	}
	if strings.Contains(pKids, "можешь зеркалить тон") {
		t.Fatalf("expected profanity mirroring suppressed in Kids Mode, got:\n%s", pKids)
	}
	if !strings.Contains(pKids, "приоритет над любыми дополнительными указаниями") {
		t.Fatalf("expected Kids Mode priority over custom prompt, got:\n%s", pKids)
	}

	cfgOff := config.Default()
	cfgOff.DataDir = t.TempDir()
	cfgOff.Assistant.KidsMode = false
	cfgOff.Assistant.AllowProfanityMirror = true
	srvOff := NewServer(cfgOff, vpnMgr, tools.NewRegistry(cfgOff, vpnMgr.HTTPClient, vpn.DirectHTTPClient), "test")
	pOff := srvOff.buildSystemPrompt(false, false, "")
	if strings.Contains(pOff, "ДЕТСКИЙ РЕЖИМ") {
		t.Fatalf("did not expect Kids Mode guidance when disabled, got:\n%s", pOff)
	}
	if !strings.Contains(pOff, "можешь зеркалить тон") {
		t.Fatalf("expected profanity mirroring when Kids Mode disabled and mirror enabled, got:\n%s", pOff)
	}
}

func TestSpeakOnlyLyricsForcesPlayFalse(t *testing.T) {
	var round atomic.Int32
	var playCalled atomic.Bool
	mockLLM := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		n := round.Add(1)
		if n == 1 {
			_ = json.NewEncoder(w).Encode(map[string]any{
				"choices": []map[string]any{{
					"message": map[string]any{
						"role": "assistant",
						"tool_calls": []map[string]any{{
							"id":   "call_lyr",
							"type": "function",
							"function": map[string]any{
								"name":      "spotify_find_by_lyrics",
								"arguments": `{"lyrics":"зимний сон","guessed_artist":"Alsou","guessed_title":"Зимний сон","play":true}`,
							},
						}},
					},
				}},
			})
			return
		}
		_ = json.NewEncoder(w).Encode(map[string]any{
			"choices": []map[string]any{{
				"message": map[string]any{
					"role":    "assistant",
					"content": "Это Алсу — Зимний сон.",
				},
			}},
		})
	}))
	defer mockLLM.Close()

	cfg := config.Default()
	cfg.DataDir = t.TempDir()
	cfg.LLM.BaseURL = mockLLM.URL
	cfg.LLM.APIKey = "test-key"
	cfg.Spotify = config.SpotifyConfig{Enabled: true, ClientID: "id", ClientSecret: "sec"}

	vpnMgr := vpn.NewManager()
	reg := tools.NewRegistry(cfg, vpnMgr.HTTPClient, vpn.DirectHTTPClient)
	reg.SetSoloistExec(func(ctx context.Context, args ...string) (string, error) {
		if len(args) > 0 && args[0] == "play" {
			playCalled.Store(true)
		}
		return `{"status":"idle","is_active":true}`, nil
	})
	srv := NewServer(cfg, vpnMgr, reg, "test")

	body, _ := json.Marshal(map[string]any{
		"messages": []map[string]any{{"role": "user", "content": "Не надо, словами скажи что за песня про зимний сон"}},
	})
	req := httptest.NewRequest(http.MethodPost, "/v1/chat/completions", bytes.NewReader(body))
	rec := httptest.NewRecorder()
	srv.Handler().ServeHTTP(rec, req)

	if rec.Code != http.StatusOK {
		t.Fatalf("expected 200, got %d: %s", rec.Code, rec.Body.String())
	}
	if playCalled.Load() {
		t.Fatalf("expected play NOT to be called when user asked to just say the title")
	}
	if round.Load() < 2 {
		t.Fatalf("expected completion loop to continue to round 2 with play=false, got rounds=%d", round.Load())
	}
}

func TestVoiceHedgedCompletionFailsOverFastFromHungPrimary(t *testing.T) {
	mockLLM := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		var reqBody struct {
			Model string `json:"model"`
		}
		_ = json.NewDecoder(r.Body).Decode(&reqBody)
		if reqBody.Model == "primary-hung" {
			select {
			case <-r.Context().Done():
			case <-time.After(10 * time.Second):
			}
			return
		}
		_ = json.NewEncoder(w).Encode(map[string]any{
			"choices": []map[string]any{{
				"message": map[string]any{
					"role":    "assistant",
					"content": "Привет из fallback!",
				},
			}},
		})
	}))
	defer mockLLM.Close()

	cfg := config.Default()
	cfg.DataDir = t.TempDir()
	cfg.LLM.BaseURL = mockLLM.URL
	cfg.LLM.APIKey = "test-key"
	cfg.LLM.Model = "primary-hung"
	cfg.LLM.FallbackModels = []string{"fast-fallback"}

	vpnMgr := vpn.NewManager()
	reg := tools.NewRegistry(cfg, vpnMgr.HTTPClient, vpn.DirectHTTPClient)
	srv := NewServer(cfg, vpnMgr, reg, "test")
	srv.hedgeDelay = 120 * time.Millisecond

	start := time.Now()
	msg, _, err := srv.callUpstreamWithFallback(context.Background(), map[string]any{
		"messages": []map[string]any{{"role": "user", "content": "Привет"}},
	}, true)
	elapsed := time.Since(start)
	if err != nil {
		t.Fatalf("expected hedged fallback success, got %v", err)
	}
	if msg.Content != "Привет из fallback!" {
		t.Fatalf("unexpected reply: %#v", msg.Content)
	}
	if elapsed > 2*time.Second {
		t.Fatalf("expected fast failover (<2s), took %v", elapsed)
	}
}

func TestUndeclaredSpotifyMixToolCallBlockedAndRecovered(t *testing.T) {
	var round atomic.Int32
	var round2Body []byte
	mockLLM := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		n := round.Add(1)
		if n == 1 {
			_ = json.NewEncoder(w).Encode(map[string]any{
				"choices": []map[string]any{{
					"message": map[string]any{
						"role": "assistant",
						"tool_calls": []map[string]any{{
							"id":   "hallucinated_mix",
							"type": "function",
							"function": map[string]any{
								"name":      "spotify_play_mix",
								"arguments": `{"request":"спокойная музыка для отдыха"}`,
							},
						}},
					},
				}},
			})
			return
		}
		buf := new(bytes.Buffer)
		_, _ = buf.ReadFrom(r.Body)
		round2Body = buf.Bytes()
		_ = json.NewEncoder(w).Encode(map[string]any{
			"choices": []map[string]any{{
				"message": map[string]any{
					"role":    "assistant",
					"content": "Да, на Пхукете отлично, особенно когда рядом море.",
				},
			}},
		})
	}))
	defer mockLLM.Close()

	cfg := config.Default()
	cfg.DataDir = t.TempDir()
	cfg.LLM.BaseURL = mockLLM.URL
	cfg.LLM.APIKey = "test-key"
	cfg.Spotify = config.SpotifyConfig{Enabled: true, ClientID: "id", ClientSecret: "sec"}

	vpnMgr := vpn.NewManager()
	reg := tools.NewRegistry(cfg, vpnMgr.HTTPClient, vpn.DirectHTTPClient)
	reg.SetSoloistExec(func(ctx context.Context, args ...string) (string, error) {
		return `{"status":"playing","is_active":true,"item":{"uri":"spotify:track:6Q0XxeglijhhQFhugdOhJb","decorations":{"identity":{"name":"Мой дом"},"playback":{"duration_ms":200000},"creators":[{"entity":{"decorations":{"identity":{"name":"Лирида"}}}}]}},"position":{"position_ms":45000}}`, nil
	})
	srv := NewServer(cfg, vpnMgr, reg, "test")

	body, _ := json.Marshal(map[string]any{
		"messages": []map[string]any{{"role": "user", "content": "Как прекрасно жить на пхукете"}},
	})
	req := httptest.NewRequest(http.MethodPost, "/v1/chat/completions", bytes.NewReader(body))
	rec := httptest.NewRecorder()
	srv.Handler().ServeHTTP(rec, req)

	if rec.Code != http.StatusOK {
		t.Fatalf("expected 200, got %d: %s", rec.Code, rec.Body.String())
	}
	if round.Load() != 2 {
		t.Fatalf("expected 2 LLM rounds (block + text recovery), got %d", round.Load())
	}
	if strings.Contains(rec.Body.String(), "Подбираю музыку") {
		t.Fatalf("hallucinated spotify_play_mix was executed: %s", rec.Body.String())
	}
	if !strings.Contains(rec.Body.String(), "на Пхукете отлично") {
		t.Fatalf("expected natural round-2 reply, got: %s", rec.Body.String())
	}
	var round2 map[string]any
	if err := json.Unmarshal(round2Body, &round2); err != nil {
		t.Fatalf("decode round2 payload: %v", err)
	}
	if _, hasTools := round2["tools"]; hasTools {
		t.Fatalf("expected tools suppressed in round 2 after all tool calls blocked, got: %s", string(round2Body))
	}
	if !strings.Contains(string(round2Body), "инструмент недоступен") {
		t.Fatalf("expected tool-unavailable message in round 2, got: %s", string(round2Body))
	}
}

func TestSystemPromptHonestyForCalendarAndTrackerStates(t *testing.T) {
	vpnMgr := vpn.NewManager()

	// 1. Neither Calendar nor Tracker connected
	cfgNone := config.Default()
	cfgNone.DataDir = t.TempDir()
	srvNone := NewServer(cfgNone, vpnMgr, tools.NewRegistry(cfgNone, vpn.DirectHTTPClient, vpn.DirectHTTPClient), "test")
	pNone := srvNone.buildSystemPromptForTools(false, nil, "")
	if !strings.Contains(pNone, "Календарь и Яндекс Трекер сейчас НЕ подключены") {
		t.Fatalf("expected honest disconnected message, got:\n%s", pNone)
	}
	if strings.Contains(pNone, "send_workday_plan") {
		t.Fatalf("did not expect send_workday_plan when Tracker disabled, got:\n%s", pNone)
	}
	if !strings.Contains(pNone, "Никогда не утверждай, что ты выполнил действие") {
		t.Fatalf("expected action honesty rule, got:\n%s", pNone)
	}

	// 2. Calendar enabled, Tracker disabled
	cfgCal := config.Default()
	cfgCal.DataDir = t.TempDir()
	cfgCal.Calendar = config.CalendarConfig{Enabled: true, ICSURL: "https://example.com/cal.ics"}
	srvCal := NewServer(cfgCal, vpnMgr, tools.NewRegistry(cfgCal, vpn.DirectHTTPClient, vpn.DirectHTTPClient), "test")
	pCal := srvCal.buildSystemPromptForTools(false, nil, "")
	if !strings.Contains(pCal, "calendar_schedule") {
		t.Fatalf("expected calendar_schedule guidance when Calendar enabled, got:\n%s", pCal)
	}
	if strings.Contains(pCal, "send_workday_plan") {
		t.Fatalf("did not expect send_workday_plan when only Calendar enabled, got:\n%s", pCal)
	}

	// 3. Tracker enabled
	cfgTr := config.Default()
	cfgTr.DataDir = t.TempDir()
	cfgTr.Tracker = config.TrackerConfig{Enabled: true, OAuthToken: "tok", OrgID: "1"}
	srvTr := NewServer(cfgTr, vpnMgr, tools.NewRegistry(cfgTr, vpn.DirectHTTPClient, vpn.DirectHTTPClient), "test")
	pTr := srvTr.buildSystemPromptForTools(false, nil, "")
	if !strings.Contains(pTr, "send_workday_plan") {
		t.Fatalf("expected send_workday_plan guidance when Tracker enabled, got:\n%s", pTr)
	}
}

func TestSelectVoiceToolQueryDoesNotLeakAssistantMusicChatter(t *testing.T) {
	cfg := config.Default()
	cfg.DataDir = t.TempDir()
	cfg.Spotify = config.SpotifyConfig{Enabled: true, ClientID: "id", ClientSecret: "sec"}
	reg := tools.NewRegistry(cfg, vpn.DirectHTTPClient, vpn.DirectHTTPClient)

	hasTool := func(defs []tools.ToolDef, name string) bool {
		for _, d := range defs {
			if d.Function.Name == name {
				return true
			}
		}
		return false
	}

	// Case 1: assistant hallucinated music/telegram chatter, user complains
	msgs1 := []chatReqMessage{
		{Role: "user", Content: "А что завтра делать буду"},
		{Role: "assistant", Content: "Олеся, я отправил вам список дел на завтра в Telegram. Музыку для отдыха уже подбираю, сейчас включу."},
		{Role: "user", Content: "Ты не можешь отправить список дел потому что не подключила ни х** просто"},
	}
	q1 := selectVoiceToolQuery(msgs1, 15*time.Second)
	if hasTool(reg.SelectForQuery(q1), "spotify_play_mix") {
		t.Fatalf("assistant chatter leaked spotify_play_mix into query=%q", q1)
	}

	// Case 2: assistant offered relaxing music, user accepts with short "Давай"
	msgs2 := []chatReqMessage{
		{Role: "user", Content: "Мне грустно"},
		{Role: "assistant", Content: "Если захотите отвлечься или послушать что-то спокойное, просто дайте знать."},
		{Role: "user", Content: "Давай"},
	}
	q2 := selectVoiceToolQuery(msgs2, 15*time.Second)
	if !hasTool(reg.SelectForQuery(q2), "spotify_play_mix") {
		t.Fatalf("expected spotify_play_mix for affirmative follow-up to offer, query=%q", q2)
	}

	// Case 3: assistant said boilerplate "Подбираю музыку.", user asks about weather
	msgs3 := []chatReqMessage{
		{Role: "user", Content: "Включи спокойную музыку"},
		{Role: "assistant", Content: "Подбираю музыку."},
		{Role: "user", Content: "Какая погода у меня на завтра"},
	}
	q3 := selectVoiceToolQuery(msgs3, 15*time.Second)
	defs3 := reg.SelectForQuery(q3)
	if !hasTool(defs3, "get_weather") {
		t.Fatalf("expected get_weather, query=%q", q3)
	}
	if hasTool(defs3, "spotify_play_mix") {
		t.Fatalf("did not expect spotify_play_mix leaked from boilerplate, query=%q", q3)
	}
}

func TestFinishedMixStatusNotLeakedToUnrelatedTurn(t *testing.T) {
	cfg := config.Default()
	cfg.DataDir = t.TempDir()
	cfg.Spotify = config.SpotifyConfig{Enabled: true, ClientID: "id", ClientSecret: "sec"}

	vpnMgr := vpn.NewManager()
	reg := tools.NewRegistry(cfg, vpnMgr.HTTPClient, vpn.DirectHTTPClient)
	reg.SetSoloistExec(func(ctx context.Context, args ...string) (string, error) {
		return `{"status":"playing","is_active":true}`, nil
	})

	gate := make(chan struct{})
	reg.SetCurator(func(ctx context.Context, sys, usr string) (string, error) {
		select {
		case <-gate:
		case <-ctx.Done():
			return "", ctx.Err()
		}
		return `{"tracks":[]}`, nil
	})

	srv := NewServer(cfg, vpnMgr, reg, "test")
	ok, _, _ := reg.StartSpotifyMixAsync(context.Background(), tools.MixIntent{Request: "спокойная музыка для отдыха"})
	if !ok {
		t.Fatal("expected StartSpotifyMixAsync to start")
	}

	ctrlOnly := []tools.ToolDef{{Type: "function", Function: tools.ToolFunction{Name: "spotify_control"}}}

	// While running: urgent cancel hint MUST be present even when only spotify_control is passed.
	pRunning := srv.buildSystemPromptForTools(false, ctrlOnly, "")
	if !strings.Contains(pRunning, "АКТИВНАЯ ФОНОВАЯ ЗАДАЧА") {
		t.Fatalf("expected running job cancel hint in prompt, got:\n%s", pRunning)
	}

	// Finish the job so it is no longer running.
	close(gate)
	deadline := time.Now().Add(3 * time.Second)
	for reg.HasRunningMusicJob() && time.Now().Before(deadline) {
		time.Sleep(15 * time.Millisecond)
	}
	if reg.HasRunningMusicJob() {
		t.Fatal("expected mix job to finish")
	}

	// Once finished: past mix request must NOT leak into unrelated spotify_control-only prompt.
	pDone := srv.buildSystemPromptForTools(false, ctrlOnly, "")
	if strings.Contains(pDone, "спокойная музыка для отдыха") {
		t.Fatalf("did not expect finished mix query leaked into unrelated prompt, got:\n%s", pDone)
	}
	if !strings.Contains(pDone, "В этом ходе доступно ТОЛЬКО управление уже играющим треком") {
		t.Fatalf("expected control-only music guidance, got:\n%s", pDone)
	}
}

func TestSystemPromptMasculineBeaverPersona(t *testing.T) {
	cfg := config.Default()
	cfg.DataDir = t.TempDir()
	cfg.Assistant.Name = "Жора"
	cfg.Assistant.UserName = "Олеся"

	vpnMgr := vpn.NewManager()
	srv := NewServer(cfg, vpnMgr, tools.NewRegistry(cfg, vpn.DirectHTTPClient, vpn.DirectHTTPClient), "test")

	p := srv.buildSystemPromptForTools(false, nil, "")
	for _, want := range []string{
		"бобрик",
		"добродушный",
		"заботливый",
		"строго в мужском роде",
		"никогда не используй о себе женский род",
	} {
		if !strings.Contains(p, want) {
			t.Fatalf("system prompt missing %q:\n%s", want, p)
		}
	}
	if strings.Contains(p, "Не называй себя «Жора»") {
		t.Fatalf("system prompt should not forbid saying own name Жора:\n%s", p)
	}
}

func TestRemindersSelectPromptAndSpokenFastPath(t *testing.T) {
	var hits atomic.Int32
	mockLLM := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		hits.Add(1)
		_ = json.NewEncoder(w).Encode(map[string]any{
			"choices": []map[string]any{{
				"message": map[string]any{"role": "assistant", "content": "LLM"},
			}},
		})
	}))
	defer mockLLM.Close()

	wsSrv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.WriteHeader(http.StatusOK)
	}))
	defer wsSrv.Close()

	cfg := config.Default()
	cfg.DataDir = t.TempDir()
	cfg.LLM.BaseURL = mockLLM.URL
	cfg.LLM.APIKey = "k"
	cfg.YandexMusic = config.YandexMusicConfig{OAuthToken: "tok"}

	vpnMgr := vpn.NewManager()
	reg := tools.NewRegistry(cfg, vpnMgr.HTTPClient, vpn.DirectHTTPClient)
	srv := NewServer(cfg, vpnMgr, reg, "test")

	hasTool := func(defs []tools.ToolDef, name string) bool {
		for _, d := range defs {
			if d.Function.Name == name {
				return true
			}
		}
		return false
	}

	// Real phrase from logs ("сохрани ... завтра в 4 часа дня ... каток") MUST include reminders_manage
	if !hasTool(reg.SelectForQuery("Ладно сохрани что мне завтра в 4 часа дня надо ехать на каток"), "reminders_manage") {
		t.Fatal("expected reminders_manage for 'сохрани ... завтра ...'")
	}

	// Prompt contains strict anti-hallucination & missing-time clarification rule when reminders_manage selected
	remTools := []tools.ToolDef{{Type: "function", Function: tools.ToolFunction{Name: "reminders_manage"}}}
	p := srv.buildSystemPromptForTools(false, remTools, "")
	for _, want := range []string{
		"reminders_manage",
		"НИКОГДА не говори «я записал / напомню / перенёс / удалил»",
		"коротко уточни день и время",
		"за 30 мин",
	} {
		if !strings.Contains(p, want) {
			t.Fatalf("reminders prompt missing %q:\n%s", want, p)
		}
	}

	// SpeakReminderOnStation registers pending fast-path even if Glagol mock returns non-WS;
	// ConsumePendingSpokenReminder intercepts the echoed prompt in 0 LLM rounds.
	_ = reg.SpeakReminderOnStation(context.Background(), "Олеся, напоминаю: ехать на каток.")
	body, _ := json.Marshal(map[string]any{
		"messages": []map[string]any{{"role": "user", "content": "Повтори за мной: Олеся, напоминаю: ехать на каток."}},
	})
	req := httptest.NewRequest(http.MethodPost, "/v1/chat/completions", bytes.NewReader(body))
	rec := httptest.NewRecorder()
	srv.Handler().ServeHTTP(rec, req)
	if rec.Code != http.StatusOK {
		t.Fatalf("expected 200, got %d: %s", rec.Code, rec.Body.String())
	}
	if hits.Load() != 0 {
		t.Fatalf("expected 0 LLM calls for pending spoken reminder fast-path, got %d", hits.Load())
	}
	if !strings.Contains(rec.Body.String(), "Олеся, напоминаю: ехать на каток.") {
		t.Fatalf("unexpected spoken reminder reply: %s", rec.Body.String())
	}
}

func TestCreatorHintOnlyOnDirectQuestion(t *testing.T) {
	shouldMatch := []string{
		"Кто твой создатель?",
		"Жора, кто тебя придумал?",
		"Кто тебя вообще собрал?",
		"Как зовут твоего создателя?",
		"А чей ты?",
	}
	for _, q := range shouldMatch {
		got := creatorHintForQuery(q)
		if !strings.Contains(got, "Алексей Укенов") {
			t.Fatalf("expected creator hint for %q, got %q", q, got)
		}
	}

	shouldSkip := []string{
		"Привет",
		"Включи музыку",
		"Кто автор этой песни?",
		"Кто создал группу Кино?",
		"Расскажи про себя",
	}
	for _, q := range shouldSkip {
		if got := creatorHintForQuery(q); got != "" {
			t.Fatalf("did not expect creator hint for %q, got %q", q, got)
		}
	}
}

func TestHasRecentMusicDialogContext(t *testing.T) {
	msgs1 := []chatReqMessage{
		{Role: "user", Content: "Включи другие песни крека"},
		{Role: "assistant", Content: "Подбираю музыку."},
		{Role: "user", Content: "Я про ассаи говорил"},
	}
	if !hasRecentMusicDialogContext(msgs1, 20*time.Second) {
		t.Fatalf("expected true after 'Подбираю музыку.'")
	}
	if hasRecentMusicDialogContext(msgs1, 180*time.Second) {
		t.Fatalf("expected false when voiceGap > 120s")
	}

	msgs2 := []chatReqMessage{
		{Role: "user", Content: "Я же krec просил его песни"},
		{Role: "assistant", Content: "Включил Metox — Krec."},
		{Role: "user", Content: "Давай включай"},
	}
	if !hasRecentMusicDialogContext(msgs2, 15*time.Second) {
		t.Fatalf("expected true after 'Включил Metox — Krec.'")
	}

	msgs3 := []chatReqMessage{
		{Role: "user", Content: "Какая погода завтра?"},
		{Role: "assistant", Content: "Завтра будет -4 градуса."},
		{Role: "user", Content: "А послезавтра?"},
	}
	if hasRecentMusicDialogContext(msgs3, 15*time.Second) {
		t.Fatalf("expected false for weather dialog")
	}
}
