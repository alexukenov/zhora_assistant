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

func newTestReminderRegistry(t *testing.T, tgURL, glagolURL string, tgEnabled, hasYandex bool) *Registry {
	t.Helper()
	cfg := config.Default()
	cfg.DataDir = t.TempDir()
	cfg.Assistant.Timezone = "Europe/Moscow"
	cfg.Assistant.UserName = "Олеся"
	if tgEnabled {
		cfg.Telegram = config.TelegramConfig{
			Enabled:  true,
			BotToken: "123:test",
			ChatID:   "42",
		}
	}
	if hasYandex {
		cfg.YandexMusic = config.YandexMusicConfig{
			Enabled:    false,
			OAuthToken: "ya-tok",
		}
	}
	vpnClient := func(time.Duration) *http.Client { return http.DefaultClient }
	reg := NewRegistry(cfg, vpnClient, vpnClient)
	if glagolURL != "" {
		reg.glagolWSURL = glagolURL
		reg.glagolToken = "conv-tok"
		reg.glagolExpiry = time.Now().Add(time.Hour)
	}
	_ = tgURL
	return reg
}

func TestRemindersManageAddTimeValidationAndLeads(t *testing.T) {
	reg := newTestReminderRegistry(t, "", "", false, false)

	// 1. Missing time must ask for clarification (never invent 10m timer)
	resNoTime := reg.remindersManage("add", "ехать на каток", "", 0, nil, false, "", "")
	if ok, _ := resNoTime["ok"].(bool); ok {
		t.Fatalf("expected ok=false when time missing, got %+v", resNoTime)
	}
	if need, _ := resNoTime["need_time"].(bool); !need {
		t.Fatalf("expected need_time=true, got %+v", resNoTime)
	}

	loc, _ := time.LoadLocation("Europe/Moscow")
	tomorrow := time.Now().In(loc).AddDate(0, 0, 1)
	atStr := time.Date(tomorrow.Year(), tomorrow.Month(), tomorrow.Day(), 16, 0, 0, 0, loc).Format("2006-01-02 15:04")

	// 2. Scheduled event with default lead (30m)
	resDef := reg.remindersManage("add", "ехать на каток", atStr, 0, nil, false, "", "")
	if ok, _ := resDef["ok"].(bool); !ok {
		t.Fatalf("expected add ok, got %+v", resDef)
	}
	if lead, _ := resDef["lead_minutes"].(int); lead != 30 {
		t.Fatalf("expected default lead=30, got %+v", resDef)
	}
	evTxt, _ := resDef["event_at_local"].(string)
	remTxt, _ := resDef["remind_at_local"].(string)
	if !strings.Contains(evTxt, "16:00") || !strings.Contains(remTxt, "15:30") {
		t.Fatalf("unexpected local times: event=%q remind=%q", evTxt, remTxt)
	}

	// 3. Exact time overrides default lead to 0
	resExact := reg.remindersManage("add", "выпить таблетку", atStr, 0, nil, true, "", "")
	if ok, _ := resExact["ok"].(bool); !ok || resExact["lead_minutes"] != 0 {
		t.Fatalf("expected exact time lead=0, got %+v", resExact)
	}
	if !strings.Contains(resExact["remind_at_local"].(string), "16:00") {
		t.Fatalf("expected remind at 16:00, got %+v", resExact)
	}

	// 4. Custom lead_minutes=60
	lead60 := 60
	res60 := reg.remindersManage("add", "собрание", atStr, 0, &lead60, false, "", "")
	if ok, _ := res60["ok"].(bool); !ok || res60["lead_minutes"] != 60 {
		t.Fatalf("expected custom lead=60, got %+v", res60)
	}
	if !strings.Contains(res60["remind_at_local"].(string), "15:00") {
		t.Fatalf("expected remind at 15:00, got %+v", res60)
	}

	// 5. Relative in_minutes=15 uses lead=0
	resRel := reg.remindersManage("add", "выключить плиту", "", 15, nil, false, "", "")
	if ok, _ := resRel["ok"].(bool); !ok || resRel["lead_minutes"] != 0 {
		t.Fatalf("expected relative timer lead=0, got %+v", resRel)
	}
}

func TestRemindersUpdateDeleteAndAmbiguity(t *testing.T) {
	reg := newTestReminderRegistry(t, "", "", false, false)
	loc, _ := time.LoadLocation("Europe/Moscow")
	tomorrow := time.Now().In(loc).AddDate(0, 0, 1)
	at16 := time.Date(tomorrow.Year(), tomorrow.Month(), tomorrow.Day(), 16, 0, 0, 0, loc).Format("2006-01-02 15:04")
	at17 := time.Date(tomorrow.Year(), tomorrow.Month(), tomorrow.Day(), 17, 0, 0, 0, loc).Format("2006-01-02 15:04")

	r1 := reg.remindersManage("add", "ехать на каток", at16, 0, nil, false, "", "")
	id1 := r1["reminder"].(ReminderItem).ID

	// Update by fuzzy match
	upd := reg.remindersManage("update", "ехать на каток с друзьями", at17, 0, nil, false, "", "каток")
	if ok, _ := upd["ok"].(bool); !ok {
		t.Fatalf("expected update ok, got %+v", upd)
	}
	if !strings.Contains(upd["event_at_local"].(string), "17:00") || !strings.Contains(upd["remind_at_local"].(string), "16:30") {
		t.Fatalf("expected updated 17:00 / 16:30, got %+v", upd)
	}

	// Add second reminder with same keyword -> ambiguity guard
	reg.remindersManage("add", "купить билеты на каток", at16, 0, nil, false, "", "")
	amb := reg.remindersManage("update", "", at17, 0, nil, false, "", "каток")
	if ok, _ := amb["ok"].(bool); ok {
		t.Fatalf("expected ambiguity error, got %+v", amb)
	}
	if isAmb, _ := amb["ambiguous"].(bool); !isAmb {
		t.Fatalf("expected ambiguous=true, got %+v", amb)
	}

	// Delete by ID removes only the targeted reminder
	del := reg.remindersManage("delete", "", "", 0, nil, false, id1, "")
	if ok, _ := del["ok"].(bool); !ok || del["count"] != 1 {
		t.Fatalf("expected 1 remaining after delete, got %+v", del)
	}

	// Telegram list formatting
	tg := reg.FormatRemindersForTelegram()
	if !strings.Contains(tg, "купить билеты на каток") || !strings.Contains(tg, "Твои напоминания (1)") {
		t.Fatalf("unexpected telegram list: %s", tg)
	}
}

func TestCheckDueRemindersFiresOnceAndQueuesSpokenText(t *testing.T) {
	var mu sync.Mutex
	var glagolMsgs []string
	wsSrv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		c, err := websocket.Accept(w, r, nil)
		if err != nil {
			return
		}
		defer c.Close(websocket.StatusNormalClosure, "")
		_, data, err := c.Read(r.Context())
		if err != nil {
			return
		}
		var env struct {
			Payload struct {
				Command string `json:"command"`
				Text    string `json:"text"`
			} `json:"payload"`
		}
		_ = json.Unmarshal(data, &env)
		mu.Lock()
		glagolMsgs = append(glagolMsgs, env.Payload.Text)
		mu.Unlock()
		_ = c.Write(r.Context(), websocket.MessageText, []byte(`{"state":{"playing":false}}`))
	}))
	defer wsSrv.Close()
	wsURL := "ws" + strings.TrimPrefix(wsSrv.URL, "http")

	reg := newTestReminderRegistry(t, "", wsURL, false, true)
	now := time.Now().UTC()
	items := []ReminderItem{
		{
			ID:          "due1",
			Text:        "выключить плиту",
			EventAt:     now.Add(30 * time.Minute).Format(time.RFC3339),
			RemindAt:    now.Add(-1 * time.Minute).Format(time.RFC3339),
			LeadMinutes: 30,
		},
		{
			ID:       "stale1",
			Text:     "очень старое дело",
			RemindAt: now.Add(-10 * time.Hour).Format(time.RFC3339),
		},
	}
	reg.saveJSON(reg.remindersPath(), items)

	fired := reg.checkDueReminders(context.Background(), now)
	if fired != 1 {
		t.Fatalf("expected 1 fresh fired (stale silently expired), got %d", fired)
	}
	// Calling again must not double-fire
	if fired2 := reg.checkDueReminders(context.Background(), now.Add(10*time.Second)); fired2 != 0 {
		t.Fatalf("expected 0 on second tick, got %d", fired2)
	}

	mu.Lock()
	defer mu.Unlock()
	if len(glagolMsgs) != 1 || !strings.Contains(glagolMsgs[0], "выключить плиту") {
		t.Fatalf("expected 1 glagol sendText for fresh reminder, got %+v", glagolMsgs)
	}
	spoken, ok := reg.ConsumePendingSpokenReminder(glagolMsgs[0])
	if !ok || !strings.Contains(spoken, "выключить плиту") {
		t.Fatalf("expected pending spoken reminder consumed, ok=%v spoken=%q", ok, spoken)
	}
	if _, ok2 := reg.ConsumePendingSpokenReminder(glagolMsgs[0]); ok2 {
		t.Fatal("expected pending spoken reminder consumed only once")
	}
}

func TestFormatRemindersForTelegramEmpty(t *testing.T) {
	reg := newTestReminderRegistry(t, "", "", false, false)
	msg := reg.FormatRemindersForTelegram()
	if !strings.Contains(msg, "Активных напоминаний нет") {
		t.Fatalf("unexpected empty telegram message: %s", msg)
	}
}
