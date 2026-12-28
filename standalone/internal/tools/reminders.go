package tools

import (
	"context"
	"encoding/json"
	"fmt"
	"html"
	"log"
	"os"
	"path/filepath"
	"sort"
	"strconv"
	"strings"
	"time"
)

type ReminderItem struct {
	ID          string `json:"id"`
	Text        string `json:"text"`
	EventAt     string `json:"event_at,omitempty"`
	RemindAt    string `json:"remind_at"`
	LeadMinutes int    `json:"lead_minutes,omitempty"`
	Fired       bool   `json:"fired"`
	FiredAt     string `json:"fired_at,omitempty"`
	CreatedAt   string `json:"created_at,omitempty"`
}

type pendingSpokenReminder struct {
	text      string
	expiresAt time.Time
}

var remRuMonthsGen = [...]string{
	"", "января", "февраля", "марта", "апреля", "мая", "июня",
	"июля", "августа", "сентября", "октября", "ноября", "декабря",
}

func (r *Registry) remindersPath() string {
	return filepath.Join(r.cfg.DataDir, "reminders.json")
}

func (r *Registry) userLocation() *time.Location {
	tz := strings.TrimSpace(r.cfg.Assistant.Timezone)
	if tz != "" {
		if loc, err := time.LoadLocation(tz); err == nil {
			return loc
		}
	}
	return time.UTC
}

func parseReminderTime(raw string, loc *time.Location, now time.Time) (time.Time, error) {
	s := strings.TrimSpace(raw)
	if s == "" {
		return time.Time{}, fmt.Errorf("пустое время")
	}
	if t, err := time.Parse(time.RFC3339, s); err == nil {
		return t.In(loc), nil
	}
	for _, layout := range []string{
		"2006-01-02T15:04:05",
		"2006-01-02T15:04",
		"2006-01-02 15:04:05",
		"2006-01-02 15:04",
	} {
		if t, err := time.ParseInLocation(layout, s, loc); err == nil {
			return t, nil
		}
	}
	if t, err := time.ParseInLocation("15:04", s, loc); err == nil {
		n := now.In(loc)
		cand := time.Date(n.Year(), n.Month(), n.Day(), t.Hour(), t.Minute(), 0, 0, loc)
		if cand.Before(n.Add(-1 * time.Minute)) {
			cand = cand.AddDate(0, 0, 1)
		}
		return cand, nil
	}
	return time.Time{}, fmt.Errorf("не удалось распознать дату и время: %s", s)
}

func formatReminderTime(t, now time.Time, loc *time.Location) string {
	tl := t.In(loc)
	nl := now.In(loc)
	tDay := time.Date(tl.Year(), tl.Month(), tl.Day(), 0, 0, 0, 0, loc)
	nDay := time.Date(nl.Year(), nl.Month(), nl.Day(), 0, 0, 0, 0, loc)
	diffDays := int(tDay.Sub(nDay).Hours() / 24)
	hm := fmt.Sprintf("%02d:%02d", tl.Hour(), tl.Minute())
	switch diffDays {
	case 0:
		return "сегодня в " + hm
	case 1:
		return "завтра в " + hm
	case -1:
		return "вчера в " + hm
	default:
		return fmt.Sprintf("%d %s в %s", tl.Day(), remRuMonthsGen[tl.Month()], hm)
	}
}

func (r *Registry) readRemindersLocked() []ReminderItem {
	var items []ReminderItem
	if raw, err := os.ReadFile(r.remindersPath()); err == nil {
		_ = json.Unmarshal(raw, &items)
	}
	return items
}

func sortRemindersByDue(items []ReminderItem) {
	sort.SliceStable(items, func(i, j int) bool {
		ti, ei := time.Parse(time.RFC3339, items[i].RemindAt)
		tj, ej := time.Parse(time.RFC3339, items[j].RemindAt)
		if ei != nil || ej != nil {
			return items[i].RemindAt < items[j].RemindAt
		}
		return ti.Before(tj)
	})
}

func (r *Registry) HasActiveReminders() bool {
	r.fileMu.Lock()
	defer r.fileMu.Unlock()
	for _, it := range r.readRemindersLocked() {
		if !it.Fired {
			return true
		}
	}
	return false
}

func (r *Registry) ListActiveReminders() []ReminderItem {
	r.fileMu.Lock()
	defer r.fileMu.Unlock()
	var active []ReminderItem
	for _, it := range r.readRemindersLocked() {
		if !it.Fired {
			active = append(active, it)
		}
	}
	sortRemindersByDue(active)
	return active
}

func (r *Registry) reminderDeliveryChannels() []string {
	var out []string
	if r.telegramEnabled() {
		out = append(out, "Telegram")
	}
	if r.cfg.Reminders.EffectiveSpeak() && strings.TrimSpace(r.cfg.YandexMusic.OAuthToken) != "" {
		out = append(out, "голосом на колонке")
	}
	return out
}

func (r *Registry) enrichReminderView(it ReminderItem, now time.Time, loc *time.Location) map[string]any {
	view := map[string]any{
		"id":           it.ID,
		"text":         it.Text,
		"remind_at":    it.RemindAt,
		"lead_minutes": it.LeadMinutes,
		"fired":        it.Fired,
	}
	if it.EventAt != "" {
		view["event_at"] = it.EventAt
		if et, err := time.Parse(time.RFC3339, it.EventAt); err == nil {
			view["event_at_local"] = formatReminderTime(et, now, loc)
		}
	}
	if rt, err := time.Parse(time.RFC3339, it.RemindAt); err == nil {
		view["remind_at_local"] = formatReminderTime(rt, now, loc)
	}
	return view
}

func (r *Registry) FormatRemindersForTelegram() string {
	active := r.ListActiveReminders()
	if len(active) == 0 {
		return "⏰ <b>Активных напоминаний нет</b>\n\nНапиши или надиктуй сюда, например:\n<i>«Напомни завтра в 16:00 ехать на каток»</i>\nили\n<i>«Напомни через 15 минут выключить плиту»</i>."
	}
	loc := r.userLocation()
	now := time.Now().In(loc)
	var b strings.Builder
	b.WriteString(fmt.Sprintf("⏰ <b>Твои напоминания (%d)</b>\n\n", len(active)))
	for i, it := range active {
		b.WriteString(fmt.Sprintf("%d. <b>%s</b>\n", i+1, html.EscapeString(it.Text)))
		rt, rtErr := time.Parse(time.RFC3339, it.RemindAt)
		et, etErr := time.Parse(time.RFC3339, it.EventAt)
		if rtErr == nil && etErr == nil && it.LeadMinutes > 0 {
			b.WriteString(fmt.Sprintf("   Начало: %s · напомню %s (за %d мин)\n",
				html.EscapeString(formatReminderTime(et, now, loc)),
				html.EscapeString(formatReminderTime(rt, now, loc)),
				it.LeadMinutes))
		} else if rtErr == nil {
			b.WriteString(fmt.Sprintf("   Напомню: %s\n", html.EscapeString(formatReminderTime(rt, now, loc))))
		}
	}
	b.WriteString("\n<i>Можно написать или надиктовать: «перенеси каток на 17:00» или «удали напоминание про каток».</i>")
	return strings.TrimSpace(b.String())
}

func findMatchingReminders(items []ReminderItem, id, match string) (idxs []int, activeCount int) {
	wantID := strings.TrimSpace(id)
	wantMatch := strings.ToLower(strings.TrimSpace(match))
	for i, it := range items {
		if it.Fired {
			continue
		}
		activeCount++
		if wantID != "" && it.ID == wantID {
			return []int{i}, activeCount
		}
	}
	if wantID != "" || wantMatch == "" {
		return nil, activeCount
	}
	for i, it := range items {
		if it.Fired {
			continue
		}
		if strings.Contains(strings.ToLower(it.Text), wantMatch) {
			idxs = append(idxs, i)
		}
	}
	return idxs, activeCount
}

func (r *Registry) remindersManage(
	action string,
	text string,
	atStr string,
	inMinutes int,
	leadPtr *int,
	isExact bool,
	id string,
	match string,
) map[string]any {
	r.fileMu.Lock()
	defer r.fileMu.Unlock()

	loc := r.userLocation()
	now := time.Now().In(loc)
	items := r.readRemindersLocked()

	computeDue := func(rawAt string, inMin int, lp *int, exact bool) (eventAt, remindAt time.Time, lead int, clamped bool, errMsg string) {
		if strings.TrimSpace(rawAt) != "" {
			ev, err := parseReminderTime(rawAt, loc, now)
			if err != nil {
				return time.Time{}, time.Time{}, 0, false, err.Error()
			}
			if !ev.After(now.Add(-30 * time.Second)) {
				return time.Time{}, time.Time{}, 0, false, "Это время уже прошло. Уточни дату и время."
			}
			if exact {
				lead = 0
			} else if lp != nil && *lp >= 0 {
				lead = *lp
			} else {
				lead = r.cfg.Reminders.EffectiveLeadMinutes()
			}
			rem := ev.Add(-time.Duration(lead) * time.Minute)
			if lead > 0 && !rem.After(now) {
				clamped = true
				rem = now.Add(1 * time.Minute)
				if !rem.Before(ev) {
					rem = ev
				}
				lead = int(ev.Sub(rem).Round(time.Minute) / time.Minute)
				if lead < 0 {
					lead = 0
				}
			}
			return ev, rem, lead, clamped, ""
		}
		if inMin > 0 {
			ev := now.Add(time.Duration(inMin) * time.Minute)
			return ev, ev, 0, false, ""
		}
		return time.Time{}, time.Time{}, 0, false, ""
	}

	switch strings.ToLower(strings.TrimSpace(action)) {
	case "add":
		t := strings.TrimSpace(text)
		if t == "" {
			return map[string]any{"ok": false, "error": "пустое напоминание"}
		}
		if strings.TrimSpace(atStr) == "" && inMinutes <= 0 {
			return map[string]any{
				"ok":        false,
				"need_time": true,
				"error":     "Не указано время напоминания. Уточни у пользователя, в какой день и во сколько напомнить.",
			}
		}
		ev, rem, lead, clamped, errMsg := computeDue(atStr, inMinutes, leadPtr, isExact)
		if errMsg != "" {
			return map[string]any{"ok": false, "error": errMsg}
		}
		it := ReminderItem{
			ID:          fmt.Sprintf("%d", now.UnixNano()),
			Text:        t,
			EventAt:     ev.UTC().Format(time.RFC3339),
			RemindAt:    rem.UTC().Format(time.RFC3339),
			LeadMinutes: lead,
			CreatedAt:   now.UTC().Format(time.RFC3339),
		}
		items = append(items, it)
		r.saveJSON(r.remindersPath(), items)
		res := map[string]any{
			"ok":              true,
			"reminder":        it,
			"event_at_local":  formatReminderTime(ev, now, loc),
			"remind_at_local": formatReminderTime(rem, now, loc),
			"lead_minutes":    lead,
			"delivery":        r.reminderDeliveryChannels(),
		}
		if clamped {
			res["note"] = "событие уже скоро, поэтому напоминание сдвинуто ближе к текущему времени"
		}
		return res

	case "update":
		idxs, _ := findMatchingReminders(items, id, match)
		if len(idxs) == 0 {
			return map[string]any{"ok": false, "error": "Такое напоминание не найдено."}
		}
		if len(idxs) > 1 {
			cands := make([]map[string]any, 0, len(idxs))
			for _, idx := range idxs {
				cands = append(cands, r.enrichReminderView(items[idx], now, loc))
			}
			return map[string]any{
				"ok":         false,
				"ambiguous":  true,
				"candidates": cands,
				"error":      "Нашлось несколько похожих напоминаний — уточни, какое именно изменить.",
			}
		}
		idx := idxs[0]
		it := items[idx]
		if nt := strings.TrimSpace(text); nt != "" {
			it.Text = nt
		}
		hasTimeChange := strings.TrimSpace(atStr) != "" || inMinutes > 0 || leadPtr != nil || isExact
		if hasTimeChange {
			effAt := atStr
			if strings.TrimSpace(effAt) == "" && inMinutes <= 0 {
				effAt = it.EventAt
				if effAt == "" {
					effAt = it.RemindAt
				}
			}
			ev, rem, lead, clamped, errMsg := computeDue(effAt, inMinutes, leadPtr, isExact)
			if errMsg != "" {
				return map[string]any{"ok": false, "error": errMsg}
			}
			it.EventAt = ev.UTC().Format(time.RFC3339)
			it.RemindAt = rem.UTC().Format(time.RFC3339)
			it.LeadMinutes = lead
			it.Fired = false
			it.FiredAt = ""
			items[idx] = it
			r.saveJSON(r.remindersPath(), items)
			res := map[string]any{
				"ok":              true,
				"reminder":        it,
				"event_at_local":  formatReminderTime(ev, now, loc),
				"remind_at_local": formatReminderTime(rem, now, loc),
				"lead_minutes":    lead,
			}
			if clamped {
				res["note"] = "событие уже скоро, поэтому напоминание сдвинуто ближе к текущему времени"
			}
			return res
		}
		items[idx] = it
		r.saveJSON(r.remindersPath(), items)
		view := r.enrichReminderView(it, now, loc)
		view["ok"] = true
		view["reminder"] = it
		return view

	case "delete":
		idxs, _ := findMatchingReminders(items, id, match)
		if len(idxs) == 0 {
			return map[string]any{"ok": false, "error": "Такое напоминание не найдено."}
		}
		if len(idxs) > 1 {
			cands := make([]map[string]any, 0, len(idxs))
			for _, idx := range idxs {
				cands = append(cands, r.enrichReminderView(items[idx], now, loc))
			}
			return map[string]any{
				"ok":         false,
				"ambiguous":  true,
				"candidates": cands,
				"error":      "Нашлось несколько похожих напоминаний — уточни, какое именно удалить.",
			}
		}
		delIdx := idxs[0]
		removed := items[delIdx]
		items = append(items[:delIdx], items[delIdx+1:]...)
		r.saveJSON(r.remindersPath(), items)
		remCount := 0
		for _, it := range items {
			if !it.Fired {
				remCount++
			}
		}
		return map[string]any{"ok": true, "deleted": removed, "count": remCount}

	case "clear":
		var kept []ReminderItem
		for _, it := range items {
			if it.Fired {
				kept = append(kept, it)
			}
		}
		r.saveJSON(r.remindersPath(), kept)
		return map[string]any{"ok": true, "count": 0}

	default:
		var active []ReminderItem
		for _, it := range items {
			if !it.Fired {
				active = append(active, it)
			}
		}
		sortRemindersByDue(active)
		views := make([]map[string]any, 0, len(active))
		for _, it := range active {
			views = append(views, r.enrichReminderView(it, now, loc))
		}
		return map[string]any{"ok": true, "reminders": views, "count": len(views)}
	}
}

func (r *Registry) SpeakReminderOnStation(ctx context.Context, spokenText string) error {
	msg := strings.TrimSpace(spokenText)
	if msg == "" {
		return nil
	}
	if strings.TrimSpace(r.cfg.YandexMusic.OAuthToken) == "" {
		return fmt.Errorf("нет Яндекс OAuth токена для озвучки")
	}
	now := time.Now()
	r.mu.Lock()
	// Prune expired entries first
	var kept []pendingSpokenReminder
	for _, p := range r.pendingSpoken {
		if p.expiresAt.After(now) {
			kept = append(kept, p)
		}
	}
	kept = append(kept, pendingSpokenReminder{text: msg, expiresAt: now.Add(20 * time.Second)})
	r.pendingSpoken = kept
	r.mu.Unlock()

	_, err := r.glagolSendCommand(ctx, map[string]any{
		"command": "sendText",
		"text":    "Повтори за мной: " + msg,
	})
	return err
}

func (r *Registry) ConsumePendingSpokenReminder(incomingText string) (string, bool) {
	cleaned := strings.TrimSpace(incomingText)
	if cleaned == "" {
		return "", false
	}
	low := strings.ToLower(cleaned)
	for _, pfx := range []string{"повтори за мной:", "повтори за мной "} {
		if strings.HasPrefix(low, pfx) {
			cleaned = strings.TrimSpace(cleaned[len(pfx):])
			break
		}
	}
	now := time.Now()
	r.mu.Lock()
	defer r.mu.Unlock()
	for i := 0; i < len(r.pendingSpoken); i++ {
		p := r.pendingSpoken[i]
		if !p.expiresAt.After(now) {
			continue
		}
		if strings.EqualFold(cleaned, p.text) {
			r.pendingSpoken = append(r.pendingSpoken[:i], r.pendingSpoken[i+1:]...)
			return p.text, true
		}
	}
	return "", false
}

func (r *Registry) buildReminderSpokenText(it ReminderItem) string {
	uname := strings.TrimSpace(r.cfg.Assistant.UserName)
	leadPrefix := "Напоминаю: "
	if uname != "" {
		leadPrefix = uname + ", напоминаю: "
	}
	if it.LeadMinutes > 0 {
		return fmt.Sprintf("%sчерез %d минут — %s.", leadPrefix, it.LeadMinutes, strings.TrimSpace(it.Text))
	}
	return leadPrefix + strings.TrimSpace(it.Text) + "."
}

func (r *Registry) buildReminderTelegramHTML(it ReminderItem, loc *time.Location) string {
	var b strings.Builder
	b.WriteString("⏰ <b>Напоминание</b>\n\n")
	b.WriteString(html.EscapeString(strings.TrimSpace(it.Text)))
	if it.EventAt != "" && it.LeadMinutes > 0 {
		if et, err := time.Parse(time.RFC3339, it.EventAt); err == nil {
			el := et.In(loc)
			b.WriteString(fmt.Sprintf("\n<i>Начало в %02d:%02d (за %d мин)</i>", el.Hour(), el.Minute(), it.LeadMinutes))
		}
	}
	return b.String()
}

func (r *Registry) checkDueReminders(ctx context.Context, now time.Time) int {
	loc := r.userLocation()
	r.fileMu.Lock()
	items := r.readRemindersLocked()
	var due []ReminderItem
	changed := false
	for i := range items {
		if items[i].Fired {
			continue
		}
		rt, err := time.Parse(time.RFC3339, items[i].RemindAt)
		if err != nil {
			continue
		}
		if !rt.After(now) {
			items[i].Fired = true
			items[i].FiredAt = now.UTC().Format(time.RFC3339)
			changed = true
			if now.Sub(rt) <= 6*time.Hour {
				due = append(due, items[i])
			} else {
				log.Printf("[reminders] expired stale reminder id=%s text=%q", items[i].ID, items[i].Text)
			}
		}
	}
	if changed {
		r.saveJSON(r.remindersPath(), items)
	}
	r.fileMu.Unlock()

	for _, it := range due {
		log.Printf("[reminders] firing id=%s text=%q", it.ID, it.Text)
		if r.telegramEnabled() {
			if err := r.telegramSendHTML(ctx, r.buildReminderTelegramHTML(it, loc)); err != nil {
				log.Printf("[reminders] telegram send failed: %s", r.cfg.RedactSecrets(err.Error()))
			}
		}
		if r.cfg.Reminders.EffectiveSpeak() && strings.TrimSpace(r.cfg.YandexMusic.OAuthToken) != "" {
			if err := r.SpeakReminderOnStation(ctx, r.buildReminderSpokenText(it)); err != nil {
				log.Printf("[reminders] glagol speak failed: %s", r.cfg.RedactSecrets(err.Error()))
			}
		}
	}
	return len(due)
}

func parseHHMM(s string) (int, bool) {
	parts := strings.Split(strings.TrimSpace(s), ":")
	if len(parts) != 2 {
		return 0, false
	}
	h, err1 := strconv.Atoi(parts[0])
	m, err2 := strconv.Atoi(parts[1])
	if err1 != nil || err2 != nil || h < 0 || h > 23 || m < 0 || m > 59 {
		return 0, false
	}
	return h*60 + m, true
}

func isInQuietHours(now time.Time, startStr, endStr string) bool {
	s, ok1 := parseHHMM(startStr)
	e, ok2 := parseHHMM(endStr)
	if !ok1 || !ok2 || s == e {
		return false
	}
	cur := now.Hour()*60 + now.Minute()
	if s < e {
		return cur >= s && cur < e
	}
	return cur >= s || cur < e
}

func (r *Registry) checkDueCalendarReminders(ctx context.Context, now time.Time) {
	if !r.calendarEnabled() || len(r.cfg.Calendar.RemindLeads) == 0 {
		return
	}
	maxLead := 0
	for _, l := range r.cfg.Calendar.RemindLeads {
		if l > maxLead {
			maxLead = l
		}
	}
	loc := r.userLocation()
	nl := now.In(loc)
	ws := nl
	we := nl.Add(time.Duration(maxLead+2) * time.Minute)
	events, err := r.fetchCalendarEvents(ctx, ws, we, loc)
	if err != nil {
		return
	}

	r.mu.Lock()
	if r.firedCalReminders == nil {
		r.firedCalReminders = map[string]time.Time{}
	}
	for k, ts := range r.firedCalReminders {
		if now.Sub(ts) > 24*time.Hour {
			delete(r.firedCalReminders, k)
		}
	}
	r.mu.Unlock()

	quiet := isInQuietHours(nl, r.cfg.Calendar.QuietStart, r.cfg.Calendar.QuietEnd)
	for _, ev := range events {
		if ev.AllDay {
			continue
		}
		evStart := ev.Start.In(loc)
		minLeft := evStart.Sub(nl).Minutes()
		if minLeft < -1 {
			continue
		}
		for _, lead := range r.cfg.Calendar.RemindLeads {
			if lead < 0 {
				continue
			}
			// Fire within [lead - 1.5, lead + 0.5] minutes window
			if minLeft > float64(lead)+0.5 || minLeft < float64(lead)-1.5 {
				continue
			}
			key := fmt.Sprintf("%s|%d|%d", strings.ToLower(strings.TrimSpace(ev.Summary)), ev.Start.Unix(), lead)
			r.mu.Lock()
			if _, seen := r.firedCalReminders[key]; seen {
				r.mu.Unlock()
				continue
			}
			r.firedCalReminders[key] = now
			r.mu.Unlock()

			log.Printf("[reminders] calendar event due: %q in %dm", ev.Summary, lead)
			if r.telegramEnabled() {
				var b strings.Builder
				if lead == 0 {
					b.WriteString(fmt.Sprintf("📅 <b>Сейчас встреча: %s</b>\n", html.EscapeString(ev.Summary)))
				} else {
					b.WriteString(fmt.Sprintf("📅 <b>Через %d мин: %s</b>\n", lead, html.EscapeString(ev.Summary)))
				}
				b.WriteString(fmt.Sprintf("<i>Начало в %02d:%02d</i>", evStart.Hour(), evStart.Minute()))
				if ev.MeetingLink != "" {
					b.WriteString(fmt.Sprintf("\n<a href=\"%s\">Подключиться к созвону</a>", html.EscapeString(ev.MeetingLink)))
				}
				if err := r.telegramSendHTML(ctx, b.String()); err != nil {
					log.Printf("[reminders] calendar telegram failed: %s", r.cfg.RedactSecrets(err.Error()))
				}
			}
			if !quiet && r.cfg.Calendar.EffectiveSpeak() && strings.TrimSpace(r.cfg.YandexMusic.OAuthToken) != "" {
				uname := strings.TrimSpace(r.cfg.Assistant.UserName)
				pfx := ""
				if uname != "" {
					pfx = uname + ", "
				}
				spoken := fmt.Sprintf("%sчерез %d минут встреча: %s.", pfx, lead, ev.Summary)
				if lead == 0 {
					spoken = fmt.Sprintf("%sсейчас начинается встреча: %s.", pfx, ev.Summary)
				}
				if err := r.SpeakReminderOnStation(ctx, spoken); err != nil {
					log.Printf("[reminders] calendar speak failed: %s", r.cfg.RedactSecrets(err.Error()))
				}
			}
		}
	}
}

func (r *Registry) StartReminderScheduler(ctx context.Context) {
	go func() {
		ticker := time.NewTicker(10 * time.Second)
		defer ticker.Stop()
		var lastCalCheck time.Time
		for {
			select {
			case <-ctx.Done():
				return
			case now := <-ticker.C:
				if now.Year() < 2026 {
					continue
				}
				r.checkDueAlarms(ctx, now)
				r.checkDueReminders(ctx, now)
				if r.calendarEnabled() && len(r.cfg.Calendar.RemindLeads) > 0 && now.Sub(lastCalCheck) >= 60*time.Second {
					lastCalCheck = now
					r.checkDueCalendarReminders(ctx, now)
				}
			}
		}
	}()
}
