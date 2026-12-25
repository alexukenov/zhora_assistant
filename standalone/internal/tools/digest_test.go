package tools

import (
	"net/http"
	"strings"
	"testing"
	"time"

	"github.com/alexukenov/zhora_assistant/standalone/internal/config"
)

func TestParseISODurationAndFmtMinutes(t *testing.T) {
	cases := map[string]int{
		"P1W":       2400,
		"P2D":       960,
		"PT1H30M":   90,
		"PT10M":     10,
		"PT30S":     1,
		"P1DT2H15M": 615,
		"":          0,
		"bad":       0,
	}
	for in, want := range cases {
		if got := parseISODurationMin(in); got != want {
			t.Fatalf("parseISODurationMin(%q) = %d, want %d", in, got, want)
		}
	}
	if got := fmtMinutes(0); got != "без оценки" {
		t.Fatalf("fmtMinutes(0) = %q", got)
	}
	if got := fmtMinutes(45); got != "45 мин" {
		t.Fatalf("fmtMinutes(45) = %q", got)
	}
	if got := fmtMinutes(120); got != "2 ч" {
		t.Fatalf("fmtMinutes(120) = %q", got)
	}
	if got := fmtMinutes(195); got != "3 ч 15 мин" {
		t.Fatalf("fmtMinutes(195) = %q", got)
	}
}

func TestCurrentSprintBounds(t *testing.T) {
	// Wednesday 2026-12-23 -> Mon 2026-12-21 .. Sun 2026-12-27
	now := time.Date(2026, 12, 23, 12, 0, 0, 0, time.UTC)
	mon, sun := currentSprintBounds(now)
	if mon.Format("2006-01-02") != "2026-12-21" || sun.Format("2006-01-02") != "2026-12-27" {
		t.Fatalf("unexpected bounds: %s .. %s", mon.Format("2006-01-02"), sun.Format("2006-01-02"))
	}
	// Sunday 2026-12-27 -> still Mon 2026-12-21 .. Sun 2026-12-27
	mon2, sun2 := currentSprintBounds(time.Date(2026, 12, 27, 23, 0, 0, 0, time.UTC))
	if mon2.Format("2006-01-02") != "2026-12-21" || sun2.Format("2006-01-02") != "2026-12-27" {
		t.Fatalf("unexpected sunday bounds: %s .. %s", mon2.Format("2006-01-02"), sun2.Format("2006-01-02"))
	}
}

func TestSelectWorkdayPlan(t *testing.T) {
	tasks := []digestTask{
		{Key: "STUDIO-1", Status: "В работе", Project: "📁 Alpha", Summary: "Active", Deadline: "2026-12-25", EstMin: 180, SpentMin: 0, RemMin: 180, PrioRank: 2},
		{Key: "STUDIO-2", Status: "Открыт", Project: "📁 Beta", Summary: "Fits", Deadline: "2026-12-23", EstMin: 240, SpentMin: 0, RemMin: 240, PrioRank: 2},
		{Key: "STUDIO-3", Status: "Открыт", Project: "📁 Beta", Summary: "Too big", Deadline: "2026-12-24", EstMin: 180, SpentMin: 0, RemMin: 180, PrioRank: 2},
		{Key: "STUDIO-4", Status: "Тест внутренний", Project: "📁 Alpha", Summary: "QA", Deadline: "2026-12-24", EstMin: 60, SpentMin: 0, RemMin: 60, PrioRank: 3},
	}
	// 60m meetings + 180m in progress + 240m open = 480m exact fit; STUDIO-3 goes to backlog, STUDIO-4 to inTest
	plan, usedMin, inTest, backlog := selectWorkdayPlan(tasks, 60, 480)
	if len(plan) != 2 || plan[0].Key != "STUDIO-1" || plan[1].Key != "STUDIO-2" {
		t.Fatalf("unexpected plan: %+v", plan)
	}
	if usedMin != 480 {
		t.Fatalf("expected usedMin=480, got %d", usedMin)
	}
	if len(inTest) != 1 || inTest[0].Key != "STUDIO-4" {
		t.Fatalf("unexpected inTest: %+v", inTest)
	}
	if len(backlog) != 1 || backlog[0].Key != "STUDIO-3" {
		t.Fatalf("unexpected backlog: %+v", backlog)
	}
}

func TestGroupByProjectHTMLAndChunking(t *testing.T) {
	items := []digestTask{
		{Key: "STUDIO-10", Status: "В работе", Project: "📁 Demo", Summary: "Fix <tag> & \"quotes\"", EstMin: 90, SpentMin: 30, RemMin: 60},
		{Key: "STUDIO-11", Status: "Открыт", Project: "📁 Other", Summary: "Second task", EstMin: 120, SpentMin: 0, RemMin: 120},
	}
	blocks := groupByProjectHTML(items, true, false)
	if len(blocks) != 2 {
		t.Fatalf("expected 2 project blocks, got %d", len(blocks))
	}
	joined := strings.Join(blocks, "\n\n")
	if !strings.Contains(joined, `<a href="https://tracker.yandex.ru/STUDIO-10">STUDIO-10</a>`) {
		t.Fatalf("missing clickable tracker link: %s", joined)
	}
	if !strings.Contains(joined, "Fix &lt;tag&gt; &amp; &#34;quotes&#34;") {
		t.Fatalf("summary was not HTML-escaped: %s", joined)
	}
	if !strings.Contains(joined, "ост. 1 ч") {
		t.Fatalf("missing remaining time label: %s", joined)
	}
	msgs := chunkHTMLBlocks("<b>Header</b>", blocks, 120)
	if len(msgs) < 2 {
		t.Fatalf("expected chunking into multiple messages, got %d", len(msgs))
	}
}

func TestSelectForQueryIncludesWorkdayPlan(t *testing.T) {
	hasTool := func(defs []ToolDef, name string) bool {
		for _, d := range defs {
			if d.Function.Name == name {
				return true
			}
		}
		return false
	}
	cfg := config.Default()
	cfg.Tracker = config.TrackerConfig{Enabled: true, OAuthToken: "tok", OrgID: "1"}
	reg := NewRegistry(cfg, func(time.Duration) *http.Client { return http.DefaultClient }, func(time.Duration) *http.Client { return http.DefaultClient })

	for _, q := range []string{"Скинь мои задачи на завтра в телеграм", "Пришли план на день", "Привет"} {
		defs := reg.SelectForQuery(q)
		if !hasTool(defs, "send_workday_plan") {
			t.Fatalf("expected send_workday_plan for %q", q)
		}
		if !hasTool(defs, "tracker_my_tasks") {
			t.Fatalf("expected tracker_my_tasks for %q", q)
		}
	}
}

func TestFormatDigestWeather(t *testing.T) {
	today := formatDigestWeather(-12, -16, 0, []float64{-15, -8}, []float64{-10, -2}, []int{0, 40}, []int{0, 71}, 0)
	if !strings.Contains(today, "-12°C (ощущается -16°C), ясно, днём -15…-10°C") {
		t.Fatalf("unexpected today weather: %q", today)
	}
	tomorrow := formatDigestWeather(-12, -16, 0, []float64{-15, -8}, []float64{-10, -2}, []int{0, 40}, []int{0, 71}, 1)
	if !strings.Contains(tomorrow, "-8…-2°C") || !strings.Contains(tomorrow, "осадки 40%") {
		t.Fatalf("unexpected tomorrow weather: %q", tomorrow)
	}
}
