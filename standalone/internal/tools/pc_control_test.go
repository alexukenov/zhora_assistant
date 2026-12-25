package tools

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	"github.com/alexukenov/zhora_assistant/standalone/internal/config"
)

func TestPCControlBridgeSuccessAuthAndOffline(t *testing.T) {
	var gotAuth string
	var gotAction string
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		gotAuth = r.Header.Get("Authorization")
		if gotAuth != "Bearer secret-pc-token" {
			http.Error(w, "unauthorized", http.StatusUnauthorized)
			return
		}
		var body struct {
			Action string         `json:"action"`
			Args   map[string]any `json:"args"`
		}
		_ = json.NewDecoder(r.Body).Decode(&body)
		gotAction = body.Action
		_ = json.NewEncoder(w).Encode(map[string]any{
			"ok":     true,
			"opened": "https://youtube.com",
		})
	}))
	defer srv.Close()

	cfg := config.Default()
	cfg.PCControl = config.PCControlConfig{
		Enabled: true,
		Host:    "127.0.0.1",
		Port:    18791,
		Token:   "secret-pc-token",
	}
	directFn := func(timeout time.Duration) *http.Client { return &http.Client{Timeout: timeout} }
	reg := NewRegistry(cfg, directFn, directFn)
	reg.pcBridgeBaseURL = srv.URL

	if !reg.PCControlEnabled() {
		t.Fatalf("expected PCControlEnabled=true")
	}
	selected := reg.SelectForQuery("открой ютуб на компе")
	var foundTool bool
	for _, td := range selected {
		if td.Function.Name == "pc_open_site" {
			foundTool = true
		}
	}
	if !foundTool {
		t.Fatalf("expected pc_open_site in SelectForQuery")
	}

	raw := reg.Execute(context.Background(), "pc_open_site", `{"site":"youtube"}`)
	var res map[string]any
	_ = json.Unmarshal([]byte(raw), &res)
	if ok, _ := res["ok"].(bool); !ok {
		t.Fatalf("expected ok=true, got %s", raw)
	}
	if gotAuth != "Bearer secret-pc-token" || gotAction != "open_site" {
		t.Fatalf("unexpected request: auth=%q action=%q", gotAuth, gotAction)
	}

	// Wrong token -> HTTP 401 friendly error
	cfgBad := cfg
	cfgBad.PCControl.Token = "wrong-token"
	regBad := NewRegistry(cfgBad, directFn, directFn)
	regBad.pcBridgeBaseURL = srv.URL
	rawBad := regBad.Execute(context.Background(), "pc_status", `{}`)
	if !strings.Contains(rawBad, "отклонил команду") {
		t.Fatalf("expected 401 friendly error, got %s", rawBad)
	}

	// Offline / unreachable PC -> friendly offline response
	srv.Close()
	rawOff := reg.Execute(context.Background(), "pc_open_app", `{"app_name":"chrome"}`)
	var resOff map[string]any
	_ = json.Unmarshal([]byte(rawOff), &resOff)
	if off, _ := resOff["offline"].(bool); !off {
		t.Fatalf("expected offline=true, got %s", rawOff)
	}
	if !strings.Contains(rawOff, "Компьютер сейчас не в сети") {
		t.Fatalf("expected friendly offline text, got %s", rawOff)
	}

	// Speaker volume phrases must NOT pull in pc_volume; explicit PC mention MUST.
	for _, phrase := range []string{"громче", "тише", "сделай громче", "громкость на 5"} {
		for _, td := range reg.SelectForQuery(phrase) {
			if td.Function.Name == "pc_volume" {
				t.Fatalf("did not expect pc_volume for speaker phrase %q", phrase)
			}
		}
	}
	var hasPCVol bool
	for _, td := range reg.SelectForQuery("сделай громче на компе") {
		if td.Function.Name == "pc_volume" {
			hasPCVol = true
		}
	}
	if !hasPCVol {
		t.Fatalf("expected pc_volume for explicit PC phrase")
	}

	// Distance question must pull in web_search.
	var hasSearch bool
	for _, td := range reg.SelectForQuery("сколько километров до верещагино") {
		if td.Function.Name == "web_search" {
			hasSearch = true
		}
	}
	if !hasSearch {
		t.Fatalf("expected web_search for distance question")
	}
}
