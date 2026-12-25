package tools

import (
	"context"
	"encoding/json"
	"fmt"
	"html"
	"log"
	"net/http"
	"regexp"
	"sort"
	"strconv"
	"strings"
	"time"
)

var (
	isoDurationRe = regexp.MustCompile(`^P(?:(\d+)W)?(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?$`)
	leadSymbolRe  = regexp.MustCompile(`^[^\p{L}\p{N}]+\s*`)
)

var digestExcludedStatuses = map[string]bool{
	"требуется информация": true,
	"need info":            true,
	"needs info":           true,
}

var digestPriorityRank = map[string]int{
	"blocker":  0,
	"critical": 1,
	"major":    2,
	"normal":   3,
	"minor":    4,
	"trivial":  5,
}

var digestRuMonths = [...]string{
	"", "января", "февраля", "марта", "апреля", "мая", "июня",
	"июля", "августа", "сентября", "октября", "ноября", "декабря",
}

var digestRuWeekdays = [...]string{
	"Воскресенье", "Понедельник", "Вторник", "Среда", "Четверг", "Пятница", "Суббота",
}

type digestTask struct {
	Key      string
	Status   string
	Project  string
	Summary  string
	Deadline string
	EstMin   int
	SpentMin int
	RemMin   int
	PrioRank int
}

type digestStats struct {
	SkippedInfo        int
	SkippedUnestimated int
	SkippedOtherSprint int
}

func shortProjectName(raw string) string {
	s := strings.TrimSpace(raw)
	if s == "" || strings.EqualFold(s, "без проекта") {
		return "Без проекта"
	}
	if i := strings.Index(s, "//"); i >= 0 {
		s = s[:i]
	}
	if i := strings.Index(s, "/"); i >= 0 {
		s = s[:i]
	}
	s = strings.TrimSpace(s)
	if s == "" {
		return "Без проекта"
	}
	return "📁 " + s
}

func parseISODurationMin(val string) int {
	v := strings.TrimSpace(val)
	if v == "" {
		return 0
	}
	m := isoDurationRe.FindStringSubmatch(v)
	if m == nil {
		return 0
	}
	w, _ := strconv.Atoi(m[1])
	d, _ := strconv.Atoi(m[2])
	h, _ := strconv.Atoi(m[3])
	mi, _ := strconv.Atoi(m[4])
	sec, _ := strconv.Atoi(m[5])
	total := w*40*60 + d*8*60 + h*60 + mi
	if sec >= 30 {
		total++
	}
	return total
}

func fmtMinutes(mins int) string {
	if mins <= 0 {
		return "без оценки"
	}
	h := mins / 60
	m := mins % 60
	if h > 0 && m > 0 {
		return fmt.Sprintf("%d ч %d мин", h, m)
	}
	if h > 0 {
		return fmt.Sprintf("%d ч", h)
	}
	return fmt.Sprintf("%d мин", m)
}

func currentSprintBounds(now time.Time) (time.Time, time.Time) {
	loc := now.Location()
	offset := (int(now.Weekday()) + 6) % 7 // Monday = 0
	monday := time.Date(now.Year(), now.Month(), now.Day()-offset, 0, 0, 0, 0, loc)
	sunday := monday.AddDate(0, 0, 6)
	return monday, sunday
}

func (r *Registry) fetchSprintTasks(ctx context.Context, weekStart, weekEnd time.Time) ([]digestTask, []digestTask, digestStats, error) {
	type apiIssue struct {
		Key                string `json:"key"`
		Summary            string `json:"summary"`
		Deadline           string `json:"deadline"`
		Estimation         string `json:"estimation"`
		OriginalEstimation string `json:"originalEstimation"`
		Spent              string `json:"spent"`
		Status             struct {
			Display string `json:"display"`
		} `json:"status"`
		StatusType struct {
			Key string `json:"key"`
		} `json:"statusType"`
		Project struct {
			Primary struct {
				Display string `json:"display"`
			} `json:"primary"`
		} `json:"project"`
		Priority struct {
			Key string `json:"key"`
		} `json:"priority"`
	}

	var rawAll []apiIssue
	for page := 1; page <= 5; page++ {
		raw, err := r.trackerRequest(ctx, http.MethodPost, fmt.Sprintf("/issues/_search?perPage=100&page=%d", page), map[string]any{
			"query": `Assignee: me() "Status Type": !"done" "Status Type": !"cancelled" "Sort by": Updated DESC`,
		})
		if err != nil {
			return nil, nil, digestStats{}, err
		}
		var chunk []apiIssue
		if err := json.Unmarshal(raw, &chunk); err != nil {
			return nil, nil, digestStats{}, fmt.Errorf("ошибка разбора ответа Трекера: %w", err)
		}
		rawAll = append(rawAll, chunk...)
		if len(chunk) < 100 {
			break
		}
	}

	wsStr := weekStart.Format("2006-01-02")
	weStr := weekEnd.Format("2006-01-02")
	var tasks []digestTask
	var fallback []digestTask
	var stats digestStats

	for _, it := range rawAll {
		if it.StatusType.Key == "done" || it.StatusType.Key == "cancelled" {
			continue
		}
		st := firstNonEmpty(it.Status.Display, "Открыт")
		dl := it.Deadline
		if len(dl) > 10 {
			dl = dl[:10]
		}
		estStr := firstNonEmpty(it.Estimation, it.OriginalEstimation)
		estMin := parseISODurationMin(estStr)
		spentMin := parseISODurationMin(it.Spent)
		remMin := estMin - spentMin
		if remMin < 0 {
			remMin = 0
		}
		prioKey := strings.ToLower(strings.TrimSpace(it.Priority.Key))
		prioRank, ok := digestPriorityRank[prioKey]
		if !ok {
			prioRank = 3
		}
		dt := digestTask{
			Key:      it.Key,
			Status:   st,
			Project:  shortProjectName(it.Project.Primary.Display),
			Summary:  strings.TrimSpace(it.Summary),
			Deadline: dl,
			EstMin:   estMin,
			SpentMin: spentMin,
			RemMin:   remMin,
			PrioRank: prioRank,
		}

		if dl == "" || dl < wsStr || dl > weStr {
			stats.SkippedOtherSprint++
			if !digestExcludedStatuses[strings.ToLower(strings.TrimSpace(st))] && len(fallback) < 10 {
				fallback = append(fallback, dt)
			}
			continue
		}
		if digestExcludedStatuses[strings.ToLower(strings.TrimSpace(st))] {
			stats.SkippedInfo++
			continue
		}
		if estMin <= 0 {
			stats.SkippedUnestimated++
			continue
		}
		tasks = append(tasks, dt)
	}
	return tasks, fallback, stats, nil
}

func selectWorkdayPlan(tasks []digestTask, meetingsMin, targetDayMin int) (plan []digestTask, usedMin int, inTest []digestTask, backlog []digestTask) {
	if targetDayMin <= 0 {
		targetDayMin = 8 * 60
	}
	var inProgress, opened []digestTask
	for _, t := range tasks {
		low := strings.ToLower(t.Status)
		if low == "в работе" {
			inProgress = append(inProgress, t)
		} else if strings.Contains(low, "тест") || strings.Contains(low, "ревью") {
			inTest = append(inTest, t)
		} else {
			opened = append(opened, t)
		}
	}

	dlOrMax := func(dl string) string {
		if dl == "" {
			return "9999-99-99"
		}
		return dl
	}

	sort.SliceStable(opened, func(i, j int) bool {
		ri, rj := 1, 1
		if opened[i].RemMin > 0 {
			ri = 0
		}
		if opened[j].RemMin > 0 {
			rj = 0
		}
		if ri != rj {
			return ri < rj
		}
		di, dj := dlOrMax(opened[i].Deadline), dlOrMax(opened[j].Deadline)
		if di != dj {
			return di < dj
		}
		if opened[i].PrioRank != opened[j].PrioRank {
			return opened[i].PrioRank < opened[j].PrioRank
		}
		return opened[i].RemMin < opened[j].RemMin
	})

	sort.SliceStable(inProgress, func(i, j int) bool {
		di, dj := dlOrMax(inProgress[i].Deadline), dlOrMax(inProgress[j].Deadline)
		if di != dj {
			return di < dj
		}
		return inProgress[i].PrioRank < inProgress[j].PrioRank
	})

	usedMin = meetingsMin
	for _, t := range inProgress {
		plan = append(plan, t)
		usedMin += t.RemMin
	}

	for _, t := range opened {
		cost := t.RemMin
		if cost == 0 {
			plan = append(plan, t)
		} else if usedMin+cost <= targetDayMin || (len(plan) == 0 && usedMin < targetDayMin) {
			plan = append(plan, t)
			usedMin += cost
		} else {
			backlog = append(backlog, t)
		}
	}

	if usedMin < targetDayMin {
		var stillBacklog []digestTask
		for _, t := range backlog {
			if usedMin+t.RemMin <= targetDayMin {
				plan = append(plan, t)
				usedMin += t.RemMin
			} else {
				stillBacklog = append(stillBacklog, t)
			}
		}
		backlog = stillBacklog
	}
	return plan, usedMin, inTest, backlog
}

func formatTaskLineHTML(t digestTask, showStatus, isTest bool) string {
	k := html.EscapeString(t.Key)
	s := html.EscapeString(t.Summary)
	var timeStr string
	switch {
	case t.EstMin <= 0:
		timeStr = fmt.Sprintf("<b>%s</b>", fmtMinutes(0))
	case isTest || t.SpentMin == 0:
		timeStr = fmt.Sprintf("<b>%s</b>", fmtMinutes(t.EstMin))
	case t.RemMin > 0:
		timeStr = fmt.Sprintf("<b>ост. %s</b> из %s", fmtMinutes(t.RemMin), fmtMinutes(t.EstMin))
	default:
		timeStr = fmt.Sprintf("<b>%s</b> · списано %s", fmtMinutes(t.EstMin), fmtMinutes(t.SpentMin))
	}
	st := ""
	if showStatus && strings.EqualFold(t.Status, "в работе") {
		st = fmt.Sprintf(" · <i>%s</i>", html.EscapeString(t.Status))
	}
	return fmt.Sprintf("• <a href=\"https://tracker.yandex.ru/%s\">%s</a> [%s]%s — %s", k, k, timeStr, st, s)
}

func groupByProjectHTML(items []digestTask, showStatus, isTest bool) []string {
	type projGroup struct {
		name  string
		tasks []digestTask
		rem   int
		est   int
	}
	byProj := map[string]*projGroup{}
	for _, t := range items {
		g, ok := byProj[t.Project]
		if !ok {
			g = &projGroup{name: t.Project}
			byProj[t.Project] = g
		}
		g.tasks = append(g.tasks, t)
		g.rem += t.RemMin
		g.est += t.EstMin
	}
	groups := make([]*projGroup, 0, len(byProj))
	for _, g := range byProj {
		groups = append(groups, g)
	}
	sort.SliceStable(groups, func(i, j int) bool {
		if groups[i].rem != groups[j].rem {
			return groups[i].rem > groups[j].rem
		}
		if groups[i].est != groups[j].est {
			return groups[i].est > groups[j].est
		}
		return len(groups[i].tasks) > len(groups[j].tasks)
	})

	blocks := make([]string, 0, len(groups))
	for _, g := range groups {
		var sumTag string
		if isTest {
			if g.est > 0 {
				sumTag = fmt.Sprintf(" (%s)", fmtMinutes(g.est))
			}
		} else {
			if g.rem > 0 && g.rem != g.est {
				sumTag = fmt.Sprintf(" (ост. %s · оценка %s)", fmtMinutes(g.rem), fmtMinutes(g.est))
			} else if g.rem > 0 {
				sumTag = fmt.Sprintf(" (%s)", fmtMinutes(g.rem))
			} else if g.est > 0 {
				sumTag = fmt.Sprintf(" (оценка %s, списано)", fmtMinutes(g.est))
			}
		}
		lines := make([]string, 0, len(g.tasks)+1)
		lines = append(lines, fmt.Sprintf("<b>%s</b>%s:", html.EscapeString(g.name), sumTag))
		for _, t := range g.tasks {
			lines = append(lines, formatTaskLineHTML(t, showStatus, isTest))
		}
		blocks = append(blocks, strings.Join(lines, "\n"))
	}
	return blocks
}

func chunkHTMLBlocks(header string, blocks []string, limit int) []string {
	if limit <= 0 {
		limit = 3850
	}
	var msgs []string
	cur := header
	for _, blk := range blocks {
		if blk == "" {
			continue
		}
		cand := blk
		if cur != "" {
			cand = cur + "\n\n" + blk
		}
		if len([]rune(cand)) > limit && cur != "" {
			msgs = append(msgs, cur)
			cur = blk
		} else {
			cur = cand
		}
	}
	if cur != "" {
		msgs = append(msgs, cur)
	}
	return msgs
}

func (r *Registry) sendWorkdayPlan(ctx context.Context, day string) map[string]any {
	if !r.trackerEnabled() {
		return map[string]any{"ok": false, "error": "Яндекс Трекер не настроен"}
	}
	d := strings.ToLower(strings.TrimSpace(day))
	isTomorrow := d == "tomorrow" || d == "завтра"
	dayKey := "today"
	if isTomorrow {
		dayKey = "tomorrow"
	}

	loc, err := time.LoadLocation(r.cfg.Assistant.Timezone)
	if err != nil {
		if msk, err2 := time.LoadLocation("Europe/Moscow"); err2 == nil {
			loc = msk
		} else {
			loc = time.UTC
		}
	}
	now := time.Now().In(loc)
	targetDay := time.Date(now.Year(), now.Month(), now.Day(), 0, 0, 0, 0, loc)
	if isTomorrow {
		targetDay = targetDay.AddDate(0, 0, 1)
	}

	uname := strings.TrimSpace(r.cfg.Assistant.UserName)
	titleWord := "План на день"
	dayWord := "сегодня"
	if isTomorrow {
		titleWord = "План на завтра"
		dayWord = "завтра"
	}
	greet := titleWord
	if uname != "" {
		greet = fmt.Sprintf("%s, %s!", titleWord, html.EscapeString(uname))
	}
	header := fmt.Sprintf("☀️ <b>%s</b>\n<i>%s, %d %s</i>",
		greet, digestRuWeekdays[targetDay.Weekday()], targetDay.Day(), digestRuMonths[targetDay.Month()])

	var blocks []string

	// Weather (for both today and tomorrow)
	dayOffset := 0
	weatherLabel := "Погода"
	if isTomorrow {
		dayOffset = 1
		weatherLabel = "Погода завтра"
	}
	weatherShort, wErr := r.getWeatherSummary(ctx, "", dayOffset)
	if wErr != nil {
		log.Printf("[digest] weather error (day=%s): %v", dayKey, wErr)
	} else if strings.TrimSpace(weatherShort) != "" {
		blocks = append(blocks, fmt.Sprintf("🌡 <b>%s:</b> %s", weatherLabel, html.EscapeString(weatherShort)))
	}

	// Meetings for target day
	meetingsMin := 0
	var meetingsBrief []string
	if r.calendarEnabled() {
		winStart := targetDay
		winEnd := targetDay.AddDate(0, 0, 1).Add(-time.Second)
		evs, err := r.fetchCalendarEvents(ctx, winStart, winEnd, loc)
		if err != nil {
			errMsg := err.Error()
			if len([]rune(errMsg)) > 80 {
				errMsg = string([]rune(errMsg)[:80])
			}
			blocks = append(blocks, fmt.Sprintf("📅 <b>Календарь:</b> ошибка (%s)", html.EscapeString(errMsg)))
		} else {
			var calLines []string
			for _, ev := range evs {
				if ev.AllDay {
					continue
				}
				if !isTomorrow && !ev.End.After(now) {
					continue
				}
				durM := int(ev.End.Sub(ev.Start).Minutes())
				if durM < 15 {
					durM = 15
				}
				meetingsMin += durM
				tr := fmt.Sprintf("%s–%s", ev.Start.Format("15:04"), ev.End.Format("15:04"))
				title := html.EscapeString(ev.Summary)
				meetingsBrief = append(meetingsBrief, fmt.Sprintf("%s %s", ev.Start.Format("15:04"), ev.Summary))
				if ev.MeetingLink != "" {
					link := html.EscapeString(ev.MeetingLink)
					calLines = append(calLines, fmt.Sprintf("• <code>%s</code> (%s) — <a href=\"%s\">%s</a>", tr, fmtMinutes(durM), link, title))
				} else {
					calLines = append(calLines, fmt.Sprintf("• <code>%s</code> (%s) — %s", tr, fmtMinutes(durM), title))
				}
			}
			if len(calLines) > 0 {
				blocks = append(blocks, fmt.Sprintf("📅 <b>Встречи %s (%d, %s):</b>\n%s",
					dayWord, len(calLines), fmtMinutes(meetingsMin), strings.Join(calLines, "\n")))
			} else {
				blocks = append(blocks, fmt.Sprintf("📅 <b>Встречи %s:</b> нет, день полностью под задачи", dayWord))
			}
		}
	}

	// Tracker sprint tasks
	weekStart, weekEnd := currentSprintBounds(targetDay)
	sprintLabel := fmt.Sprintf("%s–%s", weekStart.Format("02.01"), weekEnd.Format("02.01"))
	tasks, fallbackTasks, stats, err := r.fetchSprintTasks(ctx, weekStart, weekEnd)
	if err != nil {
		return map[string]any{"ok": false, "error": "ошибка Яндекс Трекера: " + err.Error()}
	}

	dailyHours := r.cfg.Tracker.DailyHours
	if dailyHours <= 0 {
		dailyHours = 8
	}
	plan, _, inTest, backlog := selectWorkdayPlan(tasks, meetingsMin, dailyHours*60)

	planRemMin, planEstMin := 0, 0
	for _, t := range plan {
		planRemMin += t.RemMin
		planEstMin += t.EstMin
	}
	var planTitle string
	if len(plan) > 0 {
		var timePart string
		if planRemMin > 0 {
			timePart = fmt.Sprintf("ост. %s", fmtMinutes(planRemMin))
		} else {
			timePart = fmt.Sprintf("оценка %s, всё списано", fmtMinutes(planEstMin))
		}
		if meetingsMin > 0 {
			timePart += fmt.Sprintf(" + встречи %s = %s", fmtMinutes(meetingsMin), fmtMinutes(planRemMin+meetingsMin))
		} else if planRemMin > 0 && planRemMin != planEstMin {
			timePart += fmt.Sprintf(" (из %s)", fmtMinutes(planEstMin))
		}
		planTitle = fmt.Sprintf("🎯 <b>План на %s · спринт %s (%d задач · %s):</b>", dayWord, sprintLabel, len(plan), timePart)
	} else {
		planTitle = fmt.Sprintf("🎯 <b>План на %s · спринт %s:</b> открытых оценённых задач нет", dayWord, sprintLabel)
	}
	blocks = append(blocks, planTitle)
	if len(plan) > 0 {
		blocks = append(blocks, groupByProjectHTML(plan, true, false)...)
	} else if len(fallbackTasks) > 0 {
		blocks = append(blocks, fmt.Sprintf("📌 <b>Открытые задачи без дедлайна этой недели (%d):</b>", len(fallbackTasks)))
		blocks = append(blocks, groupByProjectHTML(fallbackTasks, true, false)...)
	}

	// Local notes
	if nm := r.notesManage("list", "", -1); nm != nil {
		if notes, ok := nm["notes"].([]noteItem); ok && len(notes) > 0 {
			start := len(notes) - 6
			if start < 0 {
				start = 0
			}
			nLines := []string{fmt.Sprintf("📝 <b>Твои заметки (%d):</b>", len(notes))}
			for _, n := range notes[start:] {
				nLines = append(nLines, "• "+html.EscapeString(n.Text))
			}
			blocks = append(blocks, strings.Join(nLines, "\n"))
		}
	}

	// Backlog & in_test
	if len(backlog) > 0 {
		bRem, bEst := 0, 0
		for _, t := range backlog {
			bRem += t.RemMin
			bEst += t.EstMin
		}
		bTime := fmtMinutes(bEst)
		if bRem != bEst {
			bTime = fmt.Sprintf("ост. %s", fmtMinutes(bRem))
		}
		blocks = append(blocks, fmt.Sprintf("📋 <b>Остальные задачи спринта %s (%d · %s):</b>", sprintLabel, len(backlog), bTime))
		blocks = append(blocks, groupByProjectHTML(backlog, false, false)...)
	}
	if len(inTest) > 0 {
		tEst := 0
		for _, t := range inTest {
			tEst += t.EstMin
		}
		blocks = append(blocks, fmt.Sprintf("🧪 <b>На внутреннем тесте (%d · %s):</b>", len(inTest), fmtMinutes(tEst)))
		blocks = append(blocks, groupByProjectHTML(inTest, false, true)...)
	}

	filterParts := []string{fmt.Sprintf("спринт %s", sprintLabel), "только оценённые"}
	if stats.SkippedInfo > 0 {
		filterParts = append(filterParts, fmt.Sprintf("скрыто «Требуется информация»: %d", stats.SkippedInfo))
	}
	if stats.SkippedUnestimated > 0 {
		filterParts = append(filterParts, fmt.Sprintf("без оценки в спринте: %d", stats.SkippedUnestimated))
	}
	if stats.SkippedOtherSprint > 0 && len(plan) == 0 && len(fallbackTasks) > 0 {
		filterParts = append(filterParts, fmt.Sprintf("показаны открытые вне спринта: %d", len(fallbackTasks)))
	}
	blocks = append(blocks, fmt.Sprintf("<i>Фильтр: %s</i>", html.EscapeString(strings.Join(filterParts, ", "))))

	messages := chunkHTMLBlocks(header, blocks, 3850)

	sentToTG := false
	sentCount := 0
	var tgErr string
	if r.telegramEnabled() {
		for _, msg := range messages {
			if err := r.telegramSendHTML(ctx, msg); err != nil {
				tgErr = err.Error()
				break
			}
			sentCount++
		}
		sentToTG = sentCount == len(messages) && sentCount > 0
	}

	planByProj := map[string][]string{}
	for _, t := range plan {
		pname := strings.TrimSpace(leadSymbolRe.ReplaceAllString(t.Project, ""))
		if pname == "" {
			pname = "Без проекта"
		}
		durLabel := fmtMinutes(t.RemMin)
		if t.RemMin == 0 {
			durLabel = fmt.Sprintf("оценка %s, списано", fmtMinutes(t.EstMin))
		}
		planByProj[pname] = append(planByProj[pname], fmt.Sprintf("%s %s (%s)", t.Key, t.Summary, durLabel))
	}

	remTotal := "0 мин"
	if planRemMin+meetingsMin > 0 {
		remTotal = fmtMinutes(planRemMin + meetingsMin)
	}
	res := map[string]any{
		"ok":                      tgErr == "",
		"day":                     dayKey,
		"sent_to_telegram":        sentToTG,
		"sent_messages_count":     sentCount,
		"sprint":                  sprintLabel,
		"weather":                 weatherShort,
		"meetings_today":          meetingsBrief,
		"plan_tasks_count":        len(plan),
		"plan_remaining_time":     remTotal,
		"plan_by_project":         planByProj,
		"backlog_in_sprint_count": len(backlog),
		"in_test_count":           len(inTest),
		"skipped_need_info":       stats.SkippedInfo,
	}
	if len(plan) == 0 && len(fallbackTasks) > 0 {
		fb := make([]string, 0, len(fallbackTasks))
		for _, t := range fallbackTasks {
			fb = append(fb, fmt.Sprintf("%s %s", t.Key, t.Summary))
		}
		res["fallback_open_tasks"] = fb
	}
	if tgErr != "" {
		res["telegram_error"] = tgErr
	}
	return res
}

func sendWorkdayPlanTool() ToolDef {
	return ToolDef{
		Type: "function",
		Function: ToolFunction{
			Name:        "send_workday_plan",
			Description: "Собрать реальный план на день или на завтра из Яндекс Трекера (со ссылками, оценками и группировкой по проектам), календаря, заметок и погоды и отправить красиво отформатированным сообщением в Telegram.",
			Parameters: map[string]any{
				"type": "object",
				"properties": map[string]any{
					"day": map[string]any{
						"type":        "string",
						"enum":        []string{"today", "tomorrow"},
						"description": "На какой день собрать план: today (сегодня) или tomorrow (завтра).",
					},
				},
			},
		},
	}
}
