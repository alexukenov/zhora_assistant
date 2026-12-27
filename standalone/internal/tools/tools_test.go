package tools

import (
	"context"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	"github.com/alexukenov/zhora_assistant/standalone/internal/config"
)

func TestParseGoogleNewsRSS(t *testing.T) {
	xmlData := []byte(`<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel>
  <item>
    <title>Новость дня - РБК</title>
    <link>https://example.com/news/1</link>
    <pubDate>Tue, 22 Dec 2026 19:00:00 GMT</pubDate>
    <source>РБК</source>
  </item>
</channel></rss>`)
	items := parseGoogleNewsRSS(xmlData, 5)
	if len(items) != 1 {
		t.Fatalf("expected 1 news item, got %d", len(items))
	}
	if items[0]["title"] != "Новость дня - РБК" || items[0]["url"] != "https://example.com/news/1" {
		t.Fatalf("unexpected item: %+v", items[0])
	}
}

func TestExtractDDGHrefAndParseResults(t *testing.T) {
	page := `<a rel="nofollow" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.org%2Fpage%3Fa%3D1&amp;rut=abc" class='result-link'>Пример <b>сайта</b></a>
	<td class='result-snippet'>Краткое описание страницы</td>`
	items := parseDDGLiteResults(page, 5)
	if len(items) != 1 {
		t.Fatalf("expected 1 result, got %d", len(items))
	}
	if items[0]["url"] != "https://example.org/page?a=1" {
		t.Fatalf("unexpected decoded url: %q", items[0]["url"])
	}
	if items[0]["title"] != "Пример сайта" {
		t.Fatalf("unexpected title: %q", items[0]["title"])
	}
}

func TestParseICSEventsBetween(t *testing.T) {
	ics := strings.Join([]string{
		"BEGIN:VCALENDAR",
		"BEGIN:VEVENT",
		"SUMMARY:Дейли команды",
		"DTSTART:20261221T070000Z",
		"DTEND:20261221T073000Z",
		"RRULE:FREQ=WEEKLY;BYDAY=MO,WE,FR",
		"DESCRIPTION:Созвон https://telemost.yandex.ru/j/123456",
		"END:VEVENT",
		"BEGIN:VEVENT",
		"SUMMARY:Отменённая встреча",
		"STATUS:CANCELLED",
		"DTSTART:20261223T090000Z",
		"DTEND:20261223T100000Z",
		"END:VEVENT",
		"BEGIN:VEVENT",
		"SUMMARY:Отклонённая встреча",
		"DTSTART:20261223T110000Z",
		"DTEND:20261223T120000Z",
		"ATTENDEE;PARTSTAT=DECLINED:mailto:me@example.com",
		"END:VEVENT",
		"END:VCALENDAR",
	}, "\r\n")

	loc := time.UTC
	ws := time.Date(2026, 12, 23, 0, 0, 0, 0, loc)
	we := time.Date(2026, 12, 23, 23, 59, 59, 0, loc)
	events := parseICSEventsBetween(ics, ws, we, loc, "me@example.com")
	if len(events) != 1 {
		t.Fatalf("expected 1 event on Wednesday, got %d: %+v", len(events), events)
	}
	if events[0].Summary != "Дейли команды" {
		t.Fatalf("unexpected summary: %q", events[0].Summary)
	}
	if events[0].MeetingLink != "https://telemost.yandex.ru/j/123456" {
		t.Fatalf("unexpected link: %q", events[0].MeetingLink)
	}
}

func TestSelectForQueryIncludesNewTools(t *testing.T) {
	cfg := config.Default()
	cfg.Telegram = config.TelegramConfig{Enabled: true, BotToken: "tok", ChatID: "123"}
	cfg.Tracker = config.TrackerConfig{Enabled: true, OAuthToken: "tr", OrgID: "1"}
	cfg.GitLab = config.GitLabConfig{Enabled: true, Host: "gitlab.example.com", Token: "gl"}
	cfg.Calendar = config.CalendarConfig{Enabled: true, ICSURL: "https://example.com/cal.ics"}
	reg := NewRegistry(cfg, func(time.Duration) *http.Client { return http.DefaultClient }, func(time.Duration) *http.Client { return http.DefaultClient })

	hasTool := func(defs []ToolDef, name string) bool {
		for _, d := range defs {
			if d.Function.Name == name {
				return true
			}
		}
		return false
	}

	if !hasTool(reg.SelectForQuery("Какие новости в Екатеринбурге?"), "get_news") {
		t.Fatal("expected get_news for news query")
	}
	if !hasTool(reg.SelectForQuery("Какие у меня задачи в трекере?"), "tracker_my_tasks") {
		t.Fatal("expected tracker_my_tasks")
	}
	if !hasTool(reg.SelectForQuery("Что с пайплайном в гитлабе?"), "gitlab_pipelines") {
		t.Fatal("expected gitlab_pipelines")
	}
	if !hasTool(reg.SelectForQuery("Какие встречи сегодня в календаре?"), "calendar_schedule") {
		t.Fatal("expected calendar_schedule")
	}
	if !hasTool(reg.SelectForQuery("А на четверг?"), "calendar_schedule") {
		t.Fatal("expected calendar_schedule for weekday follow-up")
	}
}

func TestParseICSOldRecurringSeriesAndRecurrenceIDOverride(t *testing.T) {
	ics := strings.Join([]string{
		"BEGIN:VCALENDAR",
		"BEGIN:VEVENT",
		"UID:series-2023",
		"SUMMARY:Еженедельный синк",
		"DTSTART:20230104T070000Z",
		"DTEND:20230104T073000Z",
		"RRULE:FREQ=WEEKLY;BYDAY=WE",
		"END:VEVENT",
		// Override Wednesday 2026-12-23 07:00Z -> moved to 11:00Z
		"BEGIN:VEVENT",
		"UID:series-2023",
		"RECURRENCE-ID:20261223T070000Z",
		"SUMMARY:Еженедельный синк (перенесён)",
		"DTSTART:20261223T110000Z",
		"DTEND:20261223T113000Z",
		"END:VEVENT",
		// Cancel Wednesday 2026-12-30
		"BEGIN:VEVENT",
		"UID:series-2023",
		"RECURRENCE-ID:20261230T070000Z",
		"STATUS:CANCELLED",
		"DTSTART:20261230T070000Z",
		"DTEND:20261230T073000Z",
		"END:VEVENT",
		"END:VCALENDAR",
	}, "\r\n")

	loc, err := time.LoadLocation("Europe/Moscow")
	if err != nil {
		t.Fatalf("failed to load Europe/Moscow: %v", err)
	}
	ws := time.Date(2026, 12, 23, 0, 0, 0, 0, loc)
	we := time.Date(2026, 12, 31, 23, 59, 59, 0, loc)
	events := parseICSEventsBetween(ics, ws, we, loc, "")
	if len(events) != 1 {
		t.Fatalf("expected exactly 1 moved event (cancelled one suppressed), got %d: %+v", len(events), events)
	}
	if events[0].Summary != "Еженедельный синк (перенесён)" {
		t.Fatalf("unexpected summary: %q", events[0].Summary)
	}
	if events[0].Start.Hour() != 14 { // 11:00Z == 14:00 MSK
		t.Fatalf("expected 14:00 MSK, got %v", events[0].Start)
	}
}

func TestSelectForQueryIncludesCalendarForDaily(t *testing.T) {
	hasTool := func(defs []ToolDef, name string) bool {
		for _, d := range defs {
			if d.Function.Name == name {
				return true
			}
		}
		return false
	}

	cfg := config.Default()
	cfg.Calendar = config.CalendarConfig{Enabled: true, ICSURL: "https://example.com/cal.ics"}
	reg := NewRegistry(cfg, func(time.Duration) *http.Client { return http.DefaultClient }, func(time.Duration) *http.Client { return http.DefaultClient })

	for _, q := range []string{"Когда у меня каша daily", "Во сколько созвон", "Привет, как дела?"} {
		if !hasTool(reg.SelectForQuery(q), "calendar_schedule") {
			t.Fatalf("expected calendar_schedule for query %q when calendar enabled", q)
		}
	}
	mods := reg.EnabledIntegrations()
	if len(mods) != 1 || mods[0] != "Календарь" {
		t.Fatalf("unexpected enabled integrations: %+v", mods)
	}

	cfgOff := config.Default()
	cfgOff.Calendar = config.CalendarConfig{Enabled: false, ICSURL: "https://example.com/cal.ics"}
	regOff := NewRegistry(cfgOff, func(time.Duration) *http.Client { return http.DefaultClient }, func(time.Duration) *http.Client { return http.DefaultClient })
	if hasTool(regOff.SelectForQuery("Когда у меня каша daily"), "calendar_schedule") {
		t.Fatal("did not expect calendar_schedule when calendar is disabled")
	}
	if len(regOff.EnabledIntegrations()) != 0 {
		t.Fatalf("expected no enabled integrations, got %+v", regOff.EnabledIntegrations())
	}
}

func TestSelectForQueryMusicContextAndSchedulePhrasing(t *testing.T) {
	hasTool := func(defs []ToolDef, name string) bool {
		for _, d := range defs {
			if d.Function.Name == name {
				return true
			}
		}
		return false
	}

	cfg := config.Default()
	cfg.Spotify = config.SpotifyConfig{Enabled: true, ClientID: "id", ClientSecret: "sec"}
	reg := NewRegistry(cfg, func(time.Duration) *http.Client { return http.DefaultClient }, func(time.Duration) *http.Client { return http.DefaultClient })

	// Ambiguous conversational "дальше" must not pull in music tools
	if defs := reg.SelectForQuery("Ладно ты меня успокоила, я пошла дальше плакать"); hasTool(defs, "spotify_play_mix") || hasTool(defs, "spotify_control") {
		t.Fatalf("did not expect music tools for conversational 'дальше', got %+v", defs)
	}

	// Generic "что делать" only includes baseline web_search (no music/schedule tools)
	if defs := reg.SelectForQuery("У меня месячные начались что делать"); len(defs) != 1 || !hasTool(defs, "web_search") {
		t.Fatalf("expected only baseline web_search for generic 'что делать', got %+v", defs)
	}

	// Explicit personal schedule phrasing includes notes & reminders, not spotify_play_mix
	defsSched := reg.SelectForQuery("А что завтра делать буду")
	if !hasTool(defsSched, "notes_manage") || !hasTool(defsSched, "reminders_manage") {
		t.Fatalf("expected notes_manage and reminders_manage for schedule ask, got %+v", defsSched)
	}
	if hasTool(defsSched, "spotify_play_mix") {
		t.Fatalf("did not expect spotify_play_mix for schedule ask, got %+v", defsSched)
	}

	// Same with Calendar enabled -> includes calendar_schedule too
	cfgCal := cfg
	cfgCal.Calendar = config.CalendarConfig{Enabled: true, ICSURL: "https://example.com/cal.ics"}
	regCal := NewRegistry(cfgCal, func(time.Duration) *http.Client { return http.DefaultClient }, func(time.Duration) *http.Client { return http.DefaultClient })
	defsCal := regCal.SelectForQuery("А что завтра делать буду")
	if !hasTool(defsCal, "calendar_schedule") || !hasTool(defsCal, "notes_manage") || !hasTool(defsCal, "reminders_manage") {
		t.Fatalf("expected calendar_schedule, notes_manage, reminders_manage, got %+v", defsCal)
	}

	// Pure playback controls only pull in spotify_control, not spotify_play_mix
	for _, q := range []string{"пауза", "следующий"} {
		defs := reg.SelectForQuery(q)
		if !hasTool(defs, "spotify_control") {
			t.Fatalf("expected spotify_control for %q, got %+v", q, defs)
		}
		if hasTool(defs, "spotify_play_mix") {
			t.Fatalf("did not expect spotify_play_mix for %q, got %+v", q, defs)
		}
	}

	// Expanded news and music triggers
	for _, q := range []string{"слышал про крека, правда умер?", "что с ним случилось сегодня"} {
		defs := reg.SelectForQuery(q)
		if !hasTool(defs, "get_news") || !hasTool(defs, "web_search") {
			t.Fatalf("expected get_news and web_search for %q, got %+v", q, defs)
		}
	}
	for _, q := range []string{"давай включай", "исполнитель krec"} {
		defs := reg.SelectForQuery(q)
		if !hasTool(defs, "spotify_play_search") || !hasTool(defs, "spotify_play_mix") {
			t.Fatalf("expected full music tools for %q, got %+v", q, defs)
		}
	}
}

func TestExtractSingleArtistMixTarget(t *testing.T) {
	cases := []struct {
		intent MixIntent
		want   string
		ok     bool
	}{
		{MixIntent{Mode: "similar", Request: "песни группы Krec"}, "Krec", true},
		{MixIntent{Mode: "similar", Request: "грустные песни Ассаи"}, "Ассаи", true},
		{MixIntent{Mode: "similar", Request: "грустный русский рэп"}, "", false},
		{MixIntent{Mode: "similar", Request: "грустные песни Ассаи в стиле Krec"}, "", false},
		{MixIntent{Mode: "similar", Request: "песни в стиле Krec", ReferenceArtist: "Krec"}, "", false},
		{MixIntent{Mode: "similar", Request: "мою музыку", OwnStyle: true}, "", false},
	}
	for _, tc := range cases {
		got, ok := extractSingleArtistMixTarget(tc.intent)
		if ok != tc.ok || got != tc.want {
			t.Errorf("extractSingleArtistMixTarget(%q) = (%q, %v), want (%q, %v)", tc.intent.Request, got, ok, tc.want, tc.ok)
		}
	}
}

func TestSpotifySearchLimitClampAndHomonymArtistRedirect(t *testing.T) {
	var seenLimits []string
	var playedURI string
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch {
		case r.URL.Path == "/v1/search":
			seenLimits = append(seenLimits, r.URL.Query().Get("limit"))
			kind := r.URL.Query().Get("type")
			q := r.URL.Query().Get("q")
			w.Header().Set("Content-Type", "application/json")
			if kind == "track" && q == "Krec" {
				_, _ = w.Write([]byte(`{"tracks":{"items":[{"name":"Krec","uri":"spotify:track:1111111111111111111111","artists":[{"name":"Metox"}],"popularity":50}]}}`))
				return
			}
			if kind == "artist" {
				_, _ = w.Write([]byte(`{"artists":{"items":[{"name":"KREC","uri":"spotify:artist:2222222222222222222222"}]}}`))
				return
			}
			if kind == "track" {
				_, _ = w.Write([]byte(`{"tracks":{"items":[
					{"name":"Нежность","uri":"spotify:track:3333333333333333333333","artists":[{"name":"KREC"}],"popularity":70},
					{"name":"Куда уходят корабли","uri":"spotify:track:4444444444444444444444","artists":[{"name":"KREC"}],"popularity":65}
				]}}`))
				return
			}
		case r.URL.Path == "/v1/me/player/play":
			playedURI = r.URL.Query().Get("uri")
			w.WriteHeader(http.StatusNoContent)
			return
		}
		w.WriteHeader(http.StatusOK)
		_, _ = w.Write([]byte(`{}`))
	}))
	defer srv.Close()

	cfg := config.Default()
	cfg.DataDir = t.TempDir()
	cfg.Spotify = config.SpotifyConfig{Enabled: true, ClientID: "id", ClientSecret: "sec"}
	reg := NewRegistry(cfg, func(time.Duration) *http.Client { return srv.Client() }, func(time.Duration) *http.Client { return srv.Client() })
	reg.spotifyAPIBase = srv.URL
	reg.spToken = "tok"
	reg.spExpiry = time.Now().Add(time.Hour)
	reg.soloistLogPaths = nil
	reg.SetSoloistExec(func(_ context.Context, args ...string) (string, error) {
		if len(args) >= 2 && args[0] == "play" {
			playedURI = args[1]
		}
		return "ok", nil
	})
	defer reg.CancelMusicJobs()

	// Verify limit > 10 is clamped to 10
	if _, err := reg.searchSpotifyItems(context.Background(), "tok", "KREC", "track", 20); err != nil {
		t.Fatalf("searchSpotifyItems failed: %v", err)
	}
	if len(seenLimits) == 0 || seenLimits[0] != "10" {
		t.Fatalf("expected Spotify limit clamped to 10, got %v", seenLimits)
	}

	// Verify homonym track "Metox - Krec" redirects to artist KREC
	res := reg.spotifyPlaySearchWithContext(context.Background(), "Krec", "track", "", "Я же krec просил его песни")
	if ok, _ := res["ok"].(bool); !ok {
		t.Fatalf("expected ok=true, got %+v", res)
	}
	if playedURI != "spotify:track:3333333333333333333333" {
		t.Fatalf("expected KREC artist track, got URI %q (res=%+v)", playedURI, res)
	}
	if !reg.hasActiveWaveQueue() {
		t.Fatalf("expected activeWaveQueue populated with remaining artist tracks")
	}
}
