package tools

import (
	"context"
	"fmt"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	"github.com/alexukenov/zhora_assistant/standalone/internal/config"
)

func buildTestICS(uid, summary string, start, end time.Time, meetingURL string) string {
	desc := ""
	if meetingURL != "" {
		desc = "\nDESCRIPTION:" + meetingURL
	}
	return fmt.Sprintf(
		"BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:%s\r\nSUMMARY:%s\r\nDTSTART:%s\r\nDTEND:%s%s\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n",
		uid,
		summary,
		start.UTC().Format("20060102T150405Z"),
		end.UTC().Format("20060102T150405Z"),
		desc,
	)
}

func TestMultiCalendarMergeAndDedup(t *testing.T) {
	now := time.Now().UTC().Truncate(time.Minute)
	t1 := now.Add(1 * time.Hour)
	t2 := now.Add(2 * time.Hour)
	t3 := now.Add(3 * time.Hour)

	srv1 := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		ics := strings.Join([]string{
			"BEGIN:VCALENDAR\r\nVERSION:2.0\r\n",
			fmt.Sprintf("BEGIN:VEVENT\r\nUID:g1\r\nSUMMARY:Синк команды\r\nDTSTART:%s\r\nDTEND:%s\r\nEND:VEVENT\r\n",
				t2.Format("20060102T150405Z"), t2.Add(30*time.Minute).Format("20060102T150405Z")),
			fmt.Sprintf("BEGIN:VEVENT\r\nUID:g2\r\nSUMMARY:Гугл звонок\r\nDTSTART:%s\r\nDTEND:%s\r\nEND:VEVENT\r\n",
				t3.Format("20060102T150405Z"), t3.Add(30*time.Minute).Format("20060102T150405Z")),
			"END:VCALENDAR\r\n",
		}, "")
		_, _ = w.Write([]byte(ics))
	}))
	defer srv1.Close()

	srv2 := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		ics := strings.Join([]string{
			"BEGIN:VCALENDAR\r\nVERSION:2.0\r\n",
			fmt.Sprintf("BEGIN:VEVENT\r\nUID:y1\r\nSUMMARY:Утренний план\r\nDTSTART:%s\r\nDTEND:%s\r\nEND:VEVENT\r\n",
				t1.Format("20060102T150405Z"), t1.Add(30*time.Minute).Format("20060102T150405Z")),
			// Duplicate of Синк команды with meeting link — link should be preserved on dedupe.
			fmt.Sprintf("BEGIN:VEVENT\r\nUID:y2\r\nSUMMARY:Синк команды\r\nDTSTART:%s\r\nDTEND:%s\r\nDESCRIPTION:https://meet.google.com/abc-defg-hij\r\nEND:VEVENT\r\n",
				t2.Format("20060102T150405Z"), t2.Add(30*time.Minute).Format("20060102T150405Z")),
			"END:VCALENDAR\r\n",
		}, "")
		_, _ = w.Write([]byte(ics))
	}))
	defer srv2.Close()

	cfg := config.Default()
	cfg.Calendar = config.CalendarConfig{
		Enabled: true,
		ICSURLs: []config.CalendarFeed{
			{Name: "Google", URL: srv1.URL + "/google.ics"},
			{Name: "Яндекс", URL: srv2.URL + "/yandex.ics"},
		},
	}
	reg := NewRegistry(cfg, func(time.Duration) *http.Client { return srv1.Client() }, func(time.Duration) *http.Client { return srv1.Client() })

	evs, err := reg.fetchCalendarEvents(context.Background(), now, now.Add(6*time.Hour), time.UTC)
	if err != nil {
		t.Fatalf("unexpected error: %v", err)
	}
	if len(evs) != 3 {
		t.Fatalf("expected 3 merged events, got %d: %+v", len(evs), evs)
	}
	if evs[0].Summary != "Утренний план" || evs[0].Calendar != "Яндекс" {
		t.Fatalf("unexpected first event: %+v", evs[0])
	}
	if evs[1].Summary != "Синк команды" || evs[1].MeetingLink != "https://meet.google.com/abc-defg-hij" {
		t.Fatalf("expected deduplicated event to keep meeting link, got %+v", evs[1])
	}
	if evs[2].Summary != "Гугл звонок" || evs[2].Calendar != "Google" {
		t.Fatalf("unexpected third event: %+v", evs[2])
	}
}

func TestMultiCalendarPartialFailureResilience(t *testing.T) {
	now := time.Now().UTC().Truncate(time.Minute)
	start := now.Add(1 * time.Hour)
	end := start.Add(30 * time.Minute)

	badSrv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		http.Error(w, "upstream down", http.StatusInternalServerError)
	}))
	defer badSrv.Close()

	goodSrv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		_, _ = w.Write([]byte(buildTestICS("ok1", "Личная встреча", start, end, "")))
	}))
	defer goodSrv.Close()

	cfg := config.Default()
	cfg.Calendar = config.CalendarConfig{
		Enabled: true,
		ICSURLs: []config.CalendarFeed{
			{Name: "Сломанный", URL: badSrv.URL + "/broken.ics"},
			{Name: "Apple iCloud", URL: goodSrv.URL + "/icloud.ics"},
		},
	}
	reg := NewRegistry(cfg, func(time.Duration) *http.Client { return goodSrv.Client() }, func(time.Duration) *http.Client { return goodSrv.Client() })

	evs, err := reg.fetchCalendarEvents(context.Background(), now, now.Add(4*time.Hour), time.UTC)
	if err != nil {
		t.Fatalf("expected healthy feed to succeed despite one 500 feed, got error: %v", err)
	}
	if len(evs) != 1 || evs[0].Summary != "Личная встреча" || evs[0].Calendar != "Apple iCloud" {
		t.Fatalf("unexpected events: %+v", evs)
	}
}

func TestConfigRedactMultipleCalendarURLs(t *testing.T) {
	cfg := config.Default()
	cfg.Calendar = config.CalendarConfig{
		Enabled: true,
		ICSURLs: []config.CalendarFeed{
			{Name: "Google", URL: "https://calendar.google.com/calendar/ical/private-SECRETGOOGLE123/basic.ics"},
			{Name: "Яндекс", URL: "https://calendar.yandex.ru/export/ics.xml?private_token=SECRETYANDEX456&tz=UTC"},
		},
	}
	msg := "fetch failed for https://calendar.google.com/calendar/ical/private-SECRETGOOGLE123/basic.ics and SECRETYANDEX456"
	red := cfg.RedactSecrets(msg)
	if strings.Contains(red, "SECRETGOOGLE123") || strings.Contains(red, "SECRETYANDEX456") {
		t.Fatalf("secrets were not redacted: %s", red)
	}
}
