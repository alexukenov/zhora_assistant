package tools

import (
	"bytes"
	"context"
	"encoding/json"
	"io"
	"net/http"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"github.com/alexukenov/zhora_assistant/standalone/internal/config"
)

type roundTripFunc func(req *http.Request) (*http.Response, error)

func (f roundTripFunc) RoundTrip(req *http.Request) (*http.Response, error) {
	return f(req)
}

func newTestAlarmRegistry(t *testing.T, tg bool) (*Registry, *[]map[string]any, *sync.Mutex) {
	t.Helper()
	var tgMu sync.Mutex
	var tgPayloads []map[string]any

	cfg := config.Default()
	cfg.DataDir = t.TempDir()
	cfg.Assistant.Timezone = "Europe/Moscow"
	if tg {
		cfg.Telegram.Enabled = true
		cfg.Telegram.BotToken = "test-bot-token"
		cfg.Telegram.ChatID = "123456"
	}

	cli := func(timeout time.Duration) *http.Client {
		return &http.Client{
			Timeout: timeout,
			Transport: roundTripFunc(func(req *http.Request) (*http.Response, error) {
				if strings.Contains(req.URL.Host, "api.telegram.org") {
					var p map[string]any
					body, _ := io.ReadAll(req.Body)
					_ = json.Unmarshal(body, &p)
					tgMu.Lock()
					tgPayloads = append(tgPayloads, p)
					tgMu.Unlock()
					return &http.Response{
						StatusCode: 200,
						Body:       io.NopCloser(bytes.NewBufferString(`{"ok":true}`)),
						Header:     make(http.Header),
					}, nil
				}
				return &http.Response{
					StatusCode: 500,
					Body:       io.NopCloser(bytes.NewBufferString(`{"error":"offline"}`)),
					Header:     make(http.Header),
				}, nil
			}),
		}
	}
	reg := NewRegistry(cfg, cli, cli)
	return reg, &tgPayloads, &tgMu
}

func TestAlarmsOneShotCatchUpAndNoDoubleFire(t *testing.T) {
	reg, tgPayloads, tgMu := newTestAlarmRegistry(t, true)
	var chimeCalls atomic.Int32
	chimeStarted := make(chan struct{}, 2)
	reg.alarmChimePlayer = func(ctx context.Context) {
		chimeCalls.Add(1)
		chimeStarted <- struct{}{}
		<-ctx.Done()
	}

	loc := reg.userLocation()
	now := time.Date(2026, 12, 28, 8, 2, 0, 0, loc) // 2 min after 08:00 (within 5m catch-up)
	item := AlarmItem{
		ID:        "a1",
		Time:      "08:00",
		Date:      "2026-12-28",
		Label:     "Подъём",
		SoundType: "chime",
		Enabled:   true,
	}
	reg.saveJSON(reg.alarmsPath(), []AlarmItem{item})

	n := reg.checkDueAlarms(context.Background(), now)
	if n != 1 {
		t.Fatalf("expected 1 due alarm, got %d", n)
	}
	select {
	case <-chimeStarted:
	case <-time.After(2 * time.Second):
		t.Fatalf("expected chime player to start")
	}

	// Second tick at 08:02:10 must NOT double-fire and one-shot must now be disabled.
	if n2 := reg.checkDueAlarms(context.Background(), now.Add(10*time.Second)); n2 != 0 {
		t.Fatalf("expected no double-fire, got %d", n2)
	}
	alarms := reg.ListAlarms()
	if len(alarms) != 1 || alarms[0].Enabled {
		t.Fatalf("expected one-shot alarm to be disabled after firing, got %+v", alarms)
	}

	// Wait briefly for Telegram alert goroutine and verify inline keyboard.
	deadline := time.Now().Add(2 * time.Second)
	for time.Now().Before(deadline) {
		tgMu.Lock()
		got := len(*tgPayloads)
		tgMu.Unlock()
		if got > 0 {
			break
		}
		time.Sleep(20 * time.Millisecond)
	}
	tgMu.Lock()
	if len(*tgPayloads) != 1 {
		tgMu.Unlock()
		t.Fatalf("expected 1 telegram payload, got %d", len(*tgPayloads))
	}
	p := (*tgPayloads)[0]
	tgMu.Unlock()

	txt, _ := p["text"].(string)
	if !strings.Contains(txt, "08:00") || !strings.Contains(txt, "Подъём") {
		t.Fatalf("unexpected telegram text: %q", txt)
	}
	rm, _ := p["reply_markup"].(map[string]any)
	rawRM, _ := json.Marshal(rm)
	if !strings.Contains(string(rawRM), "alarm:stop:a1") || !strings.Contains(string(rawRM), "alarm:snooze:a1:10") {
		t.Fatalf("expected stop & snooze inline buttons, got %s", string(rawRM))
	}

	// Stop ringing alarm cleanly.
	ok, _ := reg.StopRingingAlarm(context.Background())
	if !ok {
		t.Fatalf("expected StopRingingAlarm to return true")
	}
	if reg.IsAlarmRinging() {
		t.Fatalf("expected alarm to stop ringing")
	}
}

func TestAlarmsRepeatingWeekdayAndMidnightRollover(t *testing.T) {
	reg, _, _ := newTestAlarmRegistry(t, false)
	reg.alarmChimePlayer = func(ctx context.Context) { <-ctx.Done() }

	loc := reg.userLocation()
	// 2026-12-28 is Monday (ISO 1).
	item := AlarmItem{
		ID:         "rep1",
		Time:       "07:30",
		RepeatDays: []int{1, 2, 3, 4, 5}, // weekdays
		SoundType:  "chime",
		Enabled:    true,
	}
	reg.saveJSON(reg.alarmsPath(), []AlarmItem{item})

	// Sunday 2026-12-27 07:30 must NOT fire.
	sun := time.Date(2026, 12, 27, 7, 30, 0, 0, loc)
	if n := reg.checkDueAlarms(context.Background(), sun); n != 0 {
		t.Fatalf("weekday alarm should not fire on Sunday, got %d", n)
	}

	// Monday 2026-12-28 07:30 MUST fire and remain enabled.
	mon := time.Date(2026, 12, 28, 7, 30, 10, 0, loc)
	if n := reg.checkDueAlarms(context.Background(), mon); n != 1 {
		t.Fatalf("weekday alarm should fire on Monday, got %d", n)
	}
	alarms := reg.ListAlarms()
	if len(alarms) != 1 || !alarms[0].Enabled {
		t.Fatalf("repeating alarm must stay enabled, got %+v", alarms)
	}
	_, _ = reg.StopRingingAlarm(context.Background())

	// Midnight rollover catch-up: repeating alarm at 23:58 on Sunday (ISO 7), checked at Monday 00:01.
	night := AlarmItem{
		ID:         "night1",
		Time:       "23:58",
		RepeatDays: []int{7},
		SoundType:  "chime",
		Enabled:    true,
	}
	reg.saveJSON(reg.alarmsPath(), []AlarmItem{night})
	justAfterMid := time.Date(2026, 12, 28, 0, 1, 0, 0, loc)
	if n := reg.checkDueAlarms(context.Background(), justAfterMid); n != 1 {
		t.Fatalf("expected midnight rollover catch-up fire, got %d", n)
	}
	_, _ = reg.StopRingingAlarm(context.Background())
}

func TestAlarmsMusicFallbackToChimeAndVoiceFastPath(t *testing.T) {
	reg, _, _ := newTestAlarmRegistry(t, false)
	reg.cfg.Spotify.Enabled = true
	reg.cfg.Spotify.ClientID = "cid"
	reg.cfg.Spotify.ClientSecret = "csec"
	chimeHit := make(chan struct{}, 2)
	reg.alarmChimePlayer = func(ctx context.Context) {
		chimeHit <- struct{}{}
		<-ctx.Done()
	}

	// Music API returns 500 -> alarm MUST fall back to local chime!
	item := AlarmItem{
		ID:         "m1",
		Time:       "09:00",
		Date:       "2026-12-28",
		SoundType:  "music",
		MusicQuery: "Assai",
		MusicKind:  "track",
		Enabled:    true,
	}
	reg.fireAlarm(context.Background(), item)

	select {
	case <-chimeHit:
	case <-time.After(3 * time.Second):
		t.Fatalf("expected automatic fallback to chime when music fails")
	}

	// Voice fast-path snooze while ringing.
	reply, ok := reg.TryAlarmRingFastPath(context.Background(), "отложи ещё на 7 минут")
	if !ok || !strings.Contains(reply, "Отложил") {
		t.Fatalf("expected snooze fast-path, got ok=%v reply=%q", ok, reply)
	}
	if reg.IsAlarmRinging() {
		t.Fatalf("expected alarm to stop ringing after snooze")
	}
	alarms := reg.ListAlarms()
	if len(alarms) != 1 || alarms[0].SnoozeUntil == "" {
		t.Fatalf("expected snooze_until persisted, got %+v", alarms)
	}
	su, err := time.Parse(time.RFC3339, alarms[0].SnoozeUntil)
	if err != nil {
		t.Fatalf("bad snooze_until: %v", err)
	}
	// Snooze should fire when clock reaches SnoozeUntil.
	if n := reg.checkDueAlarms(context.Background(), su.Add(5*time.Second)); n != 1 {
		t.Fatalf("expected snoozed alarm to fire, got %d", n)
	}
	select {
	case <-chimeHit:
	case <-time.After(3 * time.Second):
		t.Fatalf("expected snoozed alarm to start ringing")
	}
	// Voice fast-path stop while ringing.
	replyStop, okStop := reg.TryAlarmRingFastPath(context.Background(), "стоп, я встал")
	if !okStop || !strings.Contains(replyStop, "Выключил") {
		t.Fatalf("expected stop fast-path, got ok=%v reply=%q", okStop, replyStop)
	}
}

func TestAlarmsManageCRUDAndSelectForQuery(t *testing.T) {
	reg, _, _ := newTestAlarmRegistry(t, false)
	reg.cfg.Spotify.Enabled = true

	// SelectForQuery must attach alarms_manage for natural wake-up phrases.
	for _, q := range []string{
		"Жора разбуди меня завтра в 12",
		"поставь будильник по будням в 7:30",
		"отложи будильник",
	} {
		defs := reg.SelectForQuery(q)
		found := false
		for _, d := range defs {
			if d.Function.Name == "alarms_manage" {
				found = true
				break
			}
		}
		if !found {
			t.Fatalf("expected alarms_manage in SelectForQuery(%q)", q)
		}
	}

	// Add without time must fail cleanly asking to clarify.
	bad := reg.alarmsManage(context.Background(), map[string]any{"action": "add"})
	if ok, _ := bad["ok"].(bool); ok {
		t.Fatalf("expected add without time to fail")
	}

	// Add repeating music alarm.
	addRes := reg.alarmsManage(context.Background(), map[string]any{
		"action":      "add",
		"time":        "08:00",
		"repeat_days": []any{float64(1), float64(2), float64(3), float64(4), float64(5)},
		"label":       "Работа",
		"sound_type":  "music",
		"music_query": "Ассаи",
		"music_kind":  "artist",
	})
	if ok, _ := addRes["ok"].(bool); !ok {
		t.Fatalf("add failed: %+v", addRes)
	}

	// List
	listRes := reg.alarmsManage(context.Background(), map[string]any{"action": "list"})
	if cnt, _ := listRes["count"].(int); cnt != 1 {
		t.Fatalf("expected count=1, got %+v", listRes)
	}

	// Toggle off by match
	togRes := reg.alarmsManage(context.Background(), map[string]any{"action": "toggle", "match": "08:00", "enabled": false})
	if ok, _ := togRes["ok"].(bool); !ok {
		t.Fatalf("toggle failed: %+v", togRes)
	}
	if reg.HasEnabledAlarms() {
		t.Fatalf("expected alarm to be disabled")
	}

	// Format Telegram HTML
	tgHTML := reg.FormatAlarmsForTelegram()
	if !strings.Contains(tgHTML, "08:00") || !strings.Contains(tgHTML, "по будням") || !strings.Contains(tgHTML, "Ассаи") {
		t.Fatalf("unexpected telegram alarm list: %s", tgHTML)
	}

	// Delete
	delRes := reg.alarmsManage(context.Background(), map[string]any{"action": "delete", "match": "Работа"})
	if ok, _ := delRes["ok"].(bool); !ok {
		t.Fatalf("delete failed: %+v", delRes)
	}
	if len(reg.ListAlarms()) != 0 {
		t.Fatalf("expected empty alarm list after delete")
	}
}

func TestAlarmsAliceEngineDisablesZhoraSchedulerAndTool(t *testing.T) {
	reg, _, _ := newTestAlarmRegistry(t, false)
	reg.cfg.Alarms.Engine = "alice"
	reg.alarmChimePlayer = func(ctx context.Context) { <-ctx.Done() }

	loc := reg.userLocation()
	now := time.Date(2026, 12, 28, 8, 0, 10, 0, loc)
	reg.saveJSON(reg.alarmsPath(), []AlarmItem{
		{ID: "a_alice", Time: "08:00", Date: "2026-12-28", SoundType: "chime", Enabled: true},
	})

	if n := reg.checkDueAlarms(context.Background(), now); n != 0 {
		t.Fatalf("expected scheduler to skip alarms in alice mode, got %d", n)
	}
	if reg.IsAlarmRinging() {
		t.Fatalf("expected no ringing alarm in alice mode")
	}
	for _, d := range reg.SelectForQuery("Жора поставь будильник на 8 утра") {
		if d.Function.Name == "alarms_manage" {
			t.Fatalf("expected alarms_manage omitted in alice mode")
		}
	}
	tgHTML := reg.FormatAlarmsForTelegram()
	if !strings.Contains(tgHTML, "Алис") {
		t.Fatalf("expected telegram message to mention Alice mode, got %s", tgHTML)
	}
}
