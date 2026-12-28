package tools

import (
	"context"
	"encoding/binary"
	"encoding/json"
	"fmt"
	"html"
	"log"
	"math"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"sort"
	"strconv"
	"strings"
	"time"
)

// AlarmItem represents a persisted alarm stored in alarms.json.
type AlarmItem struct {
	ID           string `json:"id"`
	Time         string `json:"time"` // "HH:MM" in user timezone
	Date         string `json:"date,omitempty"`
	RepeatDays   []int  `json:"repeat_days,omitempty"` // ISO 1=Mon..7=Sun
	Label        string `json:"label,omitempty"`
	SoundType    string `json:"sound_type,omitempty"` // "default" | "music" | "chime"
	MusicQuery   string `json:"music_query,omitempty"`
	MusicKind    string `json:"music_kind,omitempty"` // "auto" | "track" | "artist" | "playlist" | "mix"
	Enabled      bool   `json:"enabled"`
	SnoozeUntil  string `json:"snooze_until,omitempty"`   // RFC3339 UTC
	LastFiredAt  string `json:"last_fired_at,omitempty"`  // RFC3339 UTC
	LastFiredKey string `json:"last_fired_key,omitempty"` // idempotency key
	CreatedAt    string `json:"created_at,omitempty"`     // RFC3339 UTC
}

type activeAlarmState struct {
	Alarm      AlarmItem
	StartedAt  time.Time
	Mode       string // "music" | "chime"
	TrackTitle string
	Cancel     context.CancelFunc
	RestoreVol int
}

const alarmCatchUpWindow = 5 * time.Minute

var (
	alarmMinutesRe = regexp.MustCompile(`(\d{1,2})\s*(?:мин|минут|минуты|минутку|м\b)`)
	alarmExtraRe   = regexp.MustCompile(`(?i)(?:ещё|еще|плюс|дай)\s+(\d{1,2})\b`)
	alarmRuDayAbbr = [...]string{"", "Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"}
)

func (r *Registry) alarmsPath() string {
	return filepath.Join(r.cfg.DataDir, "alarms.json")
}

func normalizeRepeatDays(days []int) []int {
	if len(days) == 0 {
		return nil
	}
	seen := make(map[int]bool, len(days))
	out := make([]int, 0, len(days))
	for _, d := range days {
		if d >= 1 && d <= 7 && !seen[d] {
			seen[d] = true
			out = append(out, d)
		}
	}
	sort.Ints(out)
	if len(out) == 0 {
		return nil
	}
	return out
}

func parseRepeatDaysArg(raw any) []int {
	if raw == nil {
		return nil
	}
	switch v := raw.(type) {
	case []int:
		return normalizeRepeatDays(v)
	case []any:
		var nums []int
		for _, item := range v {
			switch n := item.(type) {
			case float64:
				nums = append(nums, int(n))
			case int:
				nums = append(nums, n)
			case string:
				if p, err := strconv.Atoi(strings.TrimSpace(n)); err == nil {
					nums = append(nums, p)
				}
			}
		}
		return normalizeRepeatDays(nums)
	case string:
		s := strings.ToLower(strings.TrimSpace(v))
		switch s {
		case "", "none", "once", "один раз":
			return nil
		case "daily", "everyday", "каждый день", "ежедневно":
			return []int{1, 2, 3, 4, 5, 6, 7}
		case "weekdays", "workdays", "будни", "по будням":
			return []int{1, 2, 3, 4, 5}
		case "weekends", "выходные", "по выходным":
			return []int{6, 7}
		}
		var nums []int
		for _, tok := range strings.FieldsFunc(s, func(r rune) bool { return r == ',' || r == ' ' || r == ';' }) {
			if p, err := strconv.Atoi(tok); err == nil {
				nums = append(nums, p)
			}
		}
		return normalizeRepeatDays(nums)
	default:
		return nil
	}
}

func formatRepeatDaysRu(days []int) string {
	norm := normalizeRepeatDays(days)
	if len(norm) == 0 {
		return "один раз"
	}
	if len(norm) == 7 {
		return "каждый день"
	}
	if len(norm) == 5 && norm[0] == 1 && norm[1] == 2 && norm[2] == 3 && norm[3] == 4 && norm[4] == 5 {
		return "по будням"
	}
	if len(norm) == 2 && norm[0] == 6 && norm[1] == 7 {
		return "по выходным"
	}
	parts := make([]string, 0, len(norm))
	for _, d := range norm {
		parts = append(parts, alarmRuDayAbbr[d])
	}
	return strings.Join(parts, ", ")
}

func isoWeekday(w time.Weekday) int {
	if w == time.Sunday {
		return 7
	}
	return int(w)
}

func containsInt(slice []int, target int) bool {
	for _, v := range slice {
		if v == target {
			return true
		}
	}
	return false
}

func normalizeAlarmSoundType(s string) string {
	switch strings.ToLower(strings.TrimSpace(s)) {
	case "music":
		return "music"
	case "chime", "bell", "ring", "melody":
		return "chime"
	case "", "default":
		return "default"
	default:
		return "default"
	}
}

func normalizeAlarmMusicKind(s string) string {
	switch strings.ToLower(strings.TrimSpace(s)) {
	case "track", "artist", "playlist", "mix", "auto":
		return strings.ToLower(strings.TrimSpace(s))
	default:
		return "auto"
	}
}

func parseAlarmTimeInput(raw string) (hhmm string, hour, minute int, err error) {
	s := strings.TrimSpace(raw)
	if s == "" {
		return "", 0, 0, fmt.Errorf("пустое время будильника")
	}
	s = strings.ReplaceAll(s, ".", ":")
	total, ok := parseHHMM(s)
	if !ok {
		return "", 0, 0, fmt.Errorf("некорректное время: %s (нужен формат HH:MM)", raw)
	}
	return fmt.Sprintf("%02d:%02d", total/60, total%60), total / 60, total % 60, nil
}

func parseAlarmHHMM(s string) (hour, minute int, ok bool) {
	total, ok := parseHHMM(strings.ReplaceAll(strings.TrimSpace(s), ".", ":"))
	if !ok {
		return 0, 0, false
	}
	return total / 60, total % 60, true
}

func (r *Registry) readAlarmsLocked() []AlarmItem {
	var items []AlarmItem
	if raw, err := os.ReadFile(r.alarmsPath()); err == nil {
		_ = json.Unmarshal(raw, &items)
	}
	return items
}

func sortAlarmsByTime(items []AlarmItem) {
	sort.SliceStable(items, func(i, j int) bool {
		if items[i].Enabled != items[j].Enabled {
			return items[i].Enabled
		}
		if items[i].Time != items[j].Time {
			return items[i].Time < items[j].Time
		}
		return items[i].CreatedAt < items[j].CreatedAt
	})
}

func (r *Registry) HasEnabledAlarms() bool {
	r.fileMu.Lock()
	defer r.fileMu.Unlock()
	for _, it := range r.readAlarmsLocked() {
		if it.Enabled {
			return true
		}
	}
	return false
}

func (r *Registry) ListAlarms() []AlarmItem {
	r.fileMu.Lock()
	defer r.fileMu.Unlock()
	items := r.readAlarmsLocked()
	sortAlarmsByTime(items)
	return items
}

func (r *Registry) resolveAlarmSoundMode(it AlarmItem) string {
	st := normalizeAlarmSoundType(it.SoundType)
	if st == "chime" {
		return "chime"
	}
	if st == "default" && r.cfg.Alarms.EffectiveSoundType() == "chime" {
		return "chime"
	}
	if !r.MusicEnabled() {
		return "chime"
	}
	return "music"
}

func (r *Registry) alarmSoundLabel(it AlarmItem) string {
	mode := r.resolveAlarmSoundMode(it)
	if mode == "chime" {
		return "Встроенная мелодия"
	}
	q := strings.TrimSpace(it.MusicQuery)
	if q == "" {
		q = strings.TrimSpace(r.cfg.Alarms.DefaultMusicQuery)
	}
	if q != "" {
		return q
	}
	return "Бодрый микс"
}

func (r *Registry) FormatAlarmsForTelegram() string {
	if r.cfg.Alarms.UseAlice() {
		return "⏰ <b>Сейчас активен встроенный будильник Алисы</b>\n\nВсе команды с будильниками уходят напрямую в Алису (выключается кнопкой на колонке). Переключить обратно на будильник Жоры с музыкой можно в приложении «Станция Жора»."
	}
	items := r.ListAlarms()
	if len(items) == 0 {
		return "⏰ <b>Будильников пока нет</b>\n\nНапиши или скажи, например:\n<i>«Разбуди меня завтра в 8:00»</i>\nили\n<i>«Поставь будильник по будням в 7:30 под Ассаи»</i>."
	}
	loc := r.userLocation()
	now := time.Now().In(loc)
	var b strings.Builder
	b.WriteString("⏰ <b>Твои будильники</b>\n")
	for _, it := range items {
		state := "🟢"
		if !it.Enabled {
			state = "⚪"
		}
		sched := formatRepeatDaysRu(it.RepeatDays)
		if len(it.RepeatDays) == 0 && it.Date != "" {
			if dt, err := time.ParseInLocation("2006-01-02", it.Date, loc); err == nil {
				h, m, _ := parseAlarmHHMM(it.Time)
				sched = formatReminderTime(time.Date(dt.Year(), dt.Month(), dt.Day(), h, m, 0, 0, loc), now, loc)
			} else {
				sched = it.Date
			}
		}
		b.WriteString(fmt.Sprintf("\n%s <b>%s</b> — %s", state, html.EscapeString(it.Time), html.EscapeString(sched)))
		if strings.TrimSpace(it.Label) != "" {
			b.WriteString(" · " + html.EscapeString(strings.TrimSpace(it.Label)))
		}
		icon := "🎵"
		if r.resolveAlarmSoundMode(it) == "chime" {
			icon = "🔔"
		}
		b.WriteString(fmt.Sprintf("\n    %s %s", icon, html.EscapeString(r.alarmSoundLabel(it))))
		if it.SnoozeUntil != "" {
			if su, err := time.Parse(time.RFC3339, it.SnoozeUntil); err == nil && su.After(now) {
				sul := su.In(loc)
				b.WriteString(fmt.Sprintf(" · отложен до %02d:%02d", sul.Hour(), sul.Minute()))
			}
		}
	}
	return b.String()
}

func (r *Registry) checkDueAlarms(ctx context.Context, now time.Time) int {
	if r.cfg.Alarms.UseAlice() {
		return 0
	}
	loc := r.userLocation()
	nl := now.In(loc)

	r.fileMu.Lock()
	items := r.readAlarmsLocked()
	var due []AlarmItem
	changed := false

	for i := range items {
		it := &items[i]

		// 1. Snoozed alarm takes priority over regular schedule.
		if strings.TrimSpace(it.SnoozeUntil) != "" {
			su, err := time.Parse(time.RFC3339, it.SnoozeUntil)
			if err != nil {
				it.SnoozeUntil = ""
				changed = true
			} else if !su.After(now) {
				dueKey := "snooze:" + it.SnoozeUntil
				it.SnoozeUntil = ""
				changed = true
				if now.Sub(su) <= alarmCatchUpWindow && it.LastFiredKey != dueKey {
					it.LastFiredKey = dueKey
					it.LastFiredAt = now.UTC().Format(time.RFC3339)
					if len(it.RepeatDays) == 0 {
						it.Enabled = false
					}
					due = append(due, *it)
				}
				continue
			} else {
				// Still waiting for snooze timestamp; skip regular slot until snooze clears.
				continue
			}
		}

		if !it.Enabled {
			continue
		}
		h, m, ok := parseAlarmHHMM(it.Time)
		if !ok {
			continue
		}

		if len(it.RepeatDays) > 0 {
			// Check today and, shortly after midnight, yesterday for rollover catch-up.
			candDates := []time.Time{time.Date(nl.Year(), nl.Month(), nl.Day(), h, m, 0, 0, loc)}
			if nl.Hour() == 0 && nl.Minute() <= int(alarmCatchUpWindow/time.Minute) {
				y := nl.AddDate(0, 0, -1)
				candDates = append(candDates, time.Date(y.Year(), y.Month(), y.Day(), h, m, 0, 0, loc))
			}
			for _, sched := range candDates {
				if !containsInt(it.RepeatDays, isoWeekday(sched.Weekday())) {
					continue
				}
				diff := nl.Sub(sched)
				if diff >= 0 && diff <= alarmCatchUpWindow {
					dueKey := sched.Format("2006-01-02 15:04")
					if it.LastFiredKey != dueKey {
						it.LastFiredKey = dueKey
						it.LastFiredAt = now.UTC().Format(time.RFC3339)
						changed = true
						due = append(due, *it)
					}
					break
				}
			}
			continue
		}

		// One-shot alarm.
		var sched time.Time
		if strings.TrimSpace(it.Date) != "" {
			dt, err := time.ParseInLocation("2006-01-02", strings.TrimSpace(it.Date), loc)
			if err != nil {
				continue
			}
			sched = time.Date(dt.Year(), dt.Month(), dt.Day(), h, m, 0, 0, loc)
		} else {
			sched = time.Date(nl.Year(), nl.Month(), nl.Day(), h, m, 0, 0, loc)
		}
		diff := nl.Sub(sched)
		if diff >= 0 && diff <= alarmCatchUpWindow {
			dueKey := sched.Format("2006-01-02 15:04")
			if it.LastFiredKey != dueKey {
				it.LastFiredKey = dueKey
				it.LastFiredAt = now.UTC().Format(time.RFC3339)
				it.Enabled = false
				changed = true
				due = append(due, *it)
			}
		} else if diff > alarmCatchUpWindow && strings.TrimSpace(it.Date) != "" {
			// Stale one-shot alarm far in the past: disable so it stays clean.
			it.Enabled = false
			changed = true
		}
	}

	if changed {
		r.saveJSON(r.alarmsPath(), items)
	}
	r.fileMu.Unlock()

	for _, it := range due {
		alarmCopy := it
		go r.fireAlarm(ctx, alarmCopy)
	}
	return len(due)
}

func (r *Registry) fireAlarm(parentCtx context.Context, it AlarmItem) {
	// Cancel any previously ringing alarm cleanly first.
	r.stopRingingInternal(parentCtx, false)

	maxDur := time.Duration(r.cfg.Alarms.EffectiveMaxRingMinutes()) * time.Minute
	ringCtx, cancel := context.WithTimeout(parentCtx, maxDur)

	mode := r.resolveAlarmSoundMode(it)
	fadeSec := r.cfg.Alarms.EffectiveFadeInSeconds()

	st := &activeAlarmState{
		Alarm:     it,
		StartedAt: time.Now(),
		Mode:      mode,
		Cancel:    cancel,
	}

	r.alarmMu.Lock()
	r.activeAlarm = st
	r.alarmMu.Unlock()

	log.Printf("[alarms] firing id=%s time=%s mode=%s label=%q", it.ID, it.Time, mode, it.Label)

	trackTitle := ""
	actualMode := mode

	if mode == "music" {
		query := strings.TrimSpace(it.MusicQuery)
		if query == "" {
			query = strings.TrimSpace(r.cfg.Alarms.DefaultMusicQuery)
		}
		kind := normalizeAlarmMusicKind(it.MusicKind)
		if strings.TrimSpace(it.MusicKind) == "" {
			kind = r.cfg.Alarms.EffectiveMusicKind()
		}
		if query == "" {
			query = "приятная бодрая музыка для пробуждения"
			kind = "mix"
		}

		// Capture and lower Spotify volume for smooth fade-in (only when Soloist/Spotify is active).
		isSpotify := !r.UseYandexMusic() && r.cfg.Spotify.Enabled
		targetVol := 75
		if isSpotify && fadeSec > 0 {
			if cur := r.readCurrentSoloistVolume(ringCtx, nil); cur >= 1 && cur <= 100 {
				st.RestoreVol = cur
				if cur >= 65 {
					targetVol = cur
				}
			}
			vctx, vcancel := context.WithTimeout(ringCtx, 2*time.Second)
			_, _ = r.execSoloist(vctx, "volume", "25")
			vcancel()
		}

		musicOK := false
		if kind == "mix" {
			ok, _, msg := r.StartSpotifyMixAsync(ringCtx, MixIntent{
				Request: query,
				Mode:    "similar",
				Mood:    "energetic",
			})
			if ok {
				musicOK = true
				trackTitle = query
				if strings.TrimSpace(msg) != "" && len([]rune(msg)) < 90 {
					trackTitle = msg
				}
			} else {
				log.Printf("[alarms] music mix failed id=%s err=%s", it.ID, r.cfg.RedactSecrets(msg))
			}
		} else {
			searchKind := kind
			if searchKind == "auto" {
				searchKind = "track"
			}
			pctx, pcancel := context.WithTimeout(ringCtx, 10*time.Second)
			res := r.spotifyPlaySearchWithContext(pctx, query, searchKind, "", query)
			pcancel()
			if ok, _ := res["ok"].(bool); ok {
				musicOK = true
				if ttl, _ := res["title"].(string); strings.TrimSpace(ttl) != "" {
					if art, _ := res["artist"].(string); strings.TrimSpace(art) != "" {
						trackTitle = art + " — " + ttl
					} else {
						trackTitle = ttl
					}
				} else {
					trackTitle = query
				}
			} else {
				log.Printf("[alarms] music search failed id=%s q=%q err=%v", it.ID, query, res["error"])
				if kind == "auto" {
					ok2, _, msg2 := r.StartSpotifyMixAsync(ringCtx, MixIntent{
						Request: query,
						Mode:    "similar",
						Mood:    "energetic",
					})
					if ok2 {
						musicOK = true
						trackTitle = query
					} else {
						log.Printf("[alarms] music fallback mix failed id=%s err=%s", it.ID, r.cfg.RedactSecrets(msg2))
					}
				}
			}
		}

		if musicOK {
			r.alarmMu.Lock()
			if r.activeAlarm == st {
				st.TrackTitle = trackTitle
			}
			r.alarmMu.Unlock()

			if isSpotify && fadeSec > 0 && targetVol > 25 {
				go r.fadeAlarmSpotifyVolume(ringCtx, 25, targetVol, time.Duration(fadeSec)*time.Second)
			}
		} else {
			// Music unavailable (no Wi-Fi/VPN/Spotify) — immediately fall back to local chime!
			actualMode = "chime"
			r.alarmMu.Lock()
			if r.activeAlarm == st {
				st.Mode = "chime"
			}
			r.alarmMu.Unlock()
			log.Printf("[alarms] falling back to local chime for id=%s", it.ID)
			go r.playAlarmChimeLoop(ringCtx, fadeSec)
		}
	} else {
		go r.playAlarmChimeLoop(ringCtx, fadeSec)
	}

	// Send Telegram alert with inline Stop / Snooze buttons.
	if r.telegramEnabled() && r.cfg.Alarms.EffectiveNotifyTelegram() {
		go r.sendAlarmTelegramAlert(parentCtx, it, actualMode, trackTitle)
	}

	// Auto-stop watcher when maxRingMinutes elapses.
	go func() {
		<-ringCtx.Done()
		r.alarmMu.Lock()
		isCurrent := r.activeAlarm == st
		if isCurrent {
			r.activeAlarm = nil
		}
		r.alarmMu.Unlock()
		if isCurrent && parentCtx.Err() == nil && actualMode == "music" {
			stopCtx, scancel := context.WithTimeout(context.Background(), 4*time.Second)
			_ = r.spotifyControl(stopCtx, "cancel")
			_ = r.spotifyControl(stopCtx, "pause")
			scancel()
		}
		cancel()
	}()
}

func (r *Registry) fadeAlarmSpotifyVolume(ctx context.Context, startVol, targetVol int, dur time.Duration) {
	const steps = 6
	if dur <= 0 || targetVol <= startVol {
		return
	}
	stepDelay := dur / steps
	for i := 1; i <= steps; i++ {
		select {
		case <-ctx.Done():
			return
		case <-time.After(stepDelay):
		}
		v := startVol + (targetVol-startVol)*i/steps
		vctx, cancel := context.WithTimeout(ctx, 2*time.Second)
		_, _ = r.execSoloist(vctx, "volume", strconv.Itoa(v))
		cancel()
	}
}

func (r *Registry) playAlarmChimeLoop(ctx context.Context, fadeInSec int) {
	if r.alarmChimePlayer != nil {
		r.alarmChimePlayer(ctx)
		return
	}
	if _, err := exec.LookPath("aplay"); err != nil {
		log.Printf("[alarms] aplay not found; chime skipped")
		return
	}
	cmd := exec.CommandContext(ctx, "aplay", "-q", "-f", "S16_LE", "-r", "24000", "-c", "2", "-")
	stdin, err := cmd.StdinPipe()
	if err != nil {
		log.Printf("[alarms] aplay stdin error: %v", err)
		return
	}
	if err := cmd.Start(); err != nil {
		log.Printf("[alarms] aplay start failed: %v", err)
		return
	}
	defer func() {
		_ = stdin.Close()
		_ = cmd.Wait()
	}()

	const sampleRate = 24000
	const chunkFrames = 4096 // 16 KB stereo S16_LE
	buf := make([]byte, chunkFrames*4)
	notes := []float64{523.25, 659.25, 783.99, 987.77, 1174.66} // Cmaj9
	fadeDur := float64(fadeInSec)
	if fadeDur > 20 {
		fadeDur = 20
	}
	// Pattern cycle: 5 notes * 0.45s + 1.35s rest = 3.6s
	const noteStepSec = 0.45
	const cycleSec = 3.6
	var frameIdx int64

	for ctx.Err() == nil {
		for i := 0; i < chunkFrames; i++ {
			t := float64(frameIdx) / sampleRate
			frameIdx++
			cyc := math.Mod(t, cycleSec)
			var sample float64
			for ni, freq := range notes {
				dt := cyc - float64(ni)*noteStepSec
				if dt >= 0 && dt < 1.3 {
					env := math.Min(1, dt/0.015) * math.Exp(-dt*3.0)
					tone := math.Sin(2*math.Pi*freq*dt) + 0.25*math.Sin(4*math.Pi*freq*dt)
					sample += 0.22 * env * tone
				}
			}
			gain := 1.0
			if fadeDur > 0 && t < fadeDur {
				gain = 0.2 + 0.8*(t/fadeDur)
			}
			val := sample * gain
			if val > 0.95 {
				val = 0.95
			} else if val < -0.95 {
				val = -0.95
			}
			pcm := int16(val * 32767)
			off := i * 4
			binary.LittleEndian.PutUint16(buf[off:off+2], uint16(pcm))
			binary.LittleEndian.PutUint16(buf[off+2:off+4], uint16(pcm))
		}
		if _, err := stdin.Write(buf); err != nil {
			return
		}
	}
}

func (r *Registry) sendAlarmTelegramAlert(ctx context.Context, it AlarmItem, mode, trackTitle string) {
	snoozeMin := r.cfg.Alarms.EffectiveSnoozeMinutes()
	var b strings.Builder
	b.WriteString(fmt.Sprintf("⏰ <b>Будильник — %s</b>", html.EscapeString(it.Time)))
	if strings.TrimSpace(it.Label) != "" {
		b.WriteString("\n" + html.EscapeString(strings.TrimSpace(it.Label)))
	}
	if len(it.RepeatDays) > 0 {
		b.WriteString(fmt.Sprintf("\n<i>%s</i>", html.EscapeString(formatRepeatDaysRu(it.RepeatDays))))
	}
	if mode == "music" {
		lbl := strings.TrimSpace(trackTitle)
		if lbl == "" {
			lbl = r.alarmSoundLabel(it)
		}
		b.WriteString(fmt.Sprintf("\n\n🎵 Играет: %s", html.EscapeString(lbl)))
	} else {
		b.WriteString("\n\n🔔 Встроенная мелодия")
	}

	markup := map[string]any{
		"inline_keyboard": [][]map[string]any{
			{
				{
					"text":          "⏹ Выключить",
					"callback_data": "alarm:stop:" + it.ID,
				},
				{
					"text":          fmt.Sprintf("💤 Отложить на %d мин", snoozeMin),
					"callback_data": fmt.Sprintf("alarm:snooze:%s:%d", it.ID, snoozeMin),
				},
			},
		},
	}

	tctx, cancel := context.WithTimeout(ctx, 12*time.Second)
	defer cancel()
	if err := r.telegramSendHTMLWithMarkup(tctx, b.String(), markup); err != nil {
		log.Printf("[alarms] telegram send failed: %s", r.cfg.RedactSecrets(err.Error()))
	}
}

func (r *Registry) IsAlarmRinging() bool {
	r.alarmMu.Lock()
	defer r.alarmMu.Unlock()
	return r.activeAlarm != nil
}

func (r *Registry) ActiveAlarmStatus() map[string]any {
	r.alarmMu.Lock()
	st := r.activeAlarm
	r.alarmMu.Unlock()
	if st == nil {
		return map[string]any{"ringing": false}
	}
	return map[string]any{
		"ringing":     true,
		"alarm":       st.Alarm,
		"mode":        st.Mode,
		"track_title": st.TrackTitle,
		"started_at":  st.StartedAt.UTC().Format(time.RFC3339),
	}
}

func (r *Registry) stopRingingInternal(ctx context.Context, pauseMusic bool) (bool, *activeAlarmState) {
	r.alarmMu.Lock()
	st := r.activeAlarm
	r.activeAlarm = nil
	r.alarmMu.Unlock()
	if st == nil {
		return false, nil
	}
	if st.Cancel != nil {
		st.Cancel()
	}
	if pauseMusic && st.Mode == "music" {
		sctx, cancel := context.WithTimeout(ctx, 4*time.Second)
		_ = r.spotifyControl(sctx, "cancel")
		_ = r.spotifyControl(sctx, "pause")
		if st.RestoreVol >= 1 && st.RestoreVol <= 100 && !r.UseYandexMusic() && r.cfg.Spotify.Enabled {
			_, _ = r.execSoloist(sctx, "volume", strconv.Itoa(st.RestoreVol))
		}
		cancel()
	}
	return true, st
}

func (r *Registry) StopRingingAlarm(ctx context.Context) (bool, string) {
	ok, _ := r.stopRingingInternal(ctx, true)
	if !ok {
		return false, "Сейчас ни один будильник не звонит."
	}
	log.Printf("[alarms] stopped ringing alarm")
	return true, "Выключил будильник. Доброе утро!"
}

func (r *Registry) SnoozeRingingAlarm(ctx context.Context, minutes int) (bool, string, string) {
	if minutes <= 0 {
		minutes = r.cfg.Alarms.EffectiveSnoozeMinutes()
	}
	if minutes > 60 {
		minutes = 60
	}
	ok, st := r.stopRingingInternal(ctx, true)
	if !ok || st == nil {
		return false, "", "Сейчас ни один будильник не звонит."
	}
	loc := r.userLocation()
	target := time.Now().Add(time.Duration(minutes) * time.Minute)
	targetLocal := target.In(loc)
	hhmm := fmt.Sprintf("%02d:%02d", targetLocal.Hour(), targetLocal.Minute())

	r.fileMu.Lock()
	items := r.readAlarmsLocked()
	found := false
	for i := range items {
		if items[i].ID == st.Alarm.ID {
			items[i].SnoozeUntil = target.UTC().Format(time.RFC3339)
			items[i].Enabled = true
			found = true
			break
		}
	}
	if !found {
		it := st.Alarm
		it.SnoozeUntil = target.UTC().Format(time.RFC3339)
		it.Enabled = true
		items = append(items, it)
	}
	r.saveJSON(r.alarmsPath(), items)
	r.fileMu.Unlock()

	log.Printf("[alarms] snoozed id=%s by %dm until %s", st.Alarm.ID, minutes, hhmm)
	return true, hhmm, fmt.Sprintf("Отложил будильник до %s.", hhmm)
}

func extractSnoozeMinutes(q string, defaultMin int) int {
	if m := alarmMinutesRe.FindStringSubmatch(q); len(m) == 2 {
		if v, err := strconv.Atoi(m[1]); err == nil && v >= 1 && v <= 60 {
			return v
		}
	}
	if m := alarmExtraRe.FindStringSubmatch(q); len(m) == 2 {
		if v, err := strconv.Atoi(m[1]); err == nil && v >= 1 && v <= 60 {
			return v
		}
	}
	return defaultMin
}

func (r *Registry) TryAlarmRingFastPath(ctx context.Context, userText string) (string, bool) {
	if !r.IsAlarmRinging() {
		return "", false
	}
	q := strings.ToLower(strings.TrimSpace(userText))
	if q == "" {
		return "", false
	}
	if containsAny(q, "отлож", "позже", "перенес", "дрем", "подрем") || alarmExtraRe.MatchString(q) || alarmMinutesRe.MatchString(q) {
		mins := extractSnoozeMinutes(q, r.cfg.Alarms.EffectiveSnoozeMinutes())
		if ok, _, msg := r.SnoozeRingingAlarm(ctx, mins); ok {
			return msg, true
		}
	}
	if containsAny(q, "стоп", "выключ", "отключ", "хватит", "тихо", "молчи", "встал", "проснул", "ладно", "ок", "достаточно", "убери") {
		if ok, msg := r.StopRingingAlarm(ctx); ok {
			return msg, true
		}
	}
	return "", false
}

func findMatchingAlarms(items []AlarmItem, id, match string) []int {
	wantID := strings.TrimSpace(id)
	wantMatch := strings.ToLower(strings.TrimSpace(match))
	if wantID != "" {
		for i, it := range items {
			if it.ID == wantID {
				return []int{i}
			}
		}
		return nil
	}
	if wantMatch == "" {
		return nil
	}
	var idxs []int
	for i, it := range items {
		hay := strings.ToLower(it.Time + " " + it.Label + " " + it.MusicQuery + " " + formatRepeatDaysRu(it.RepeatDays))
		if strings.Contains(hay, wantMatch) {
			idxs = append(idxs, i)
		}
	}
	return idxs
}

func (r *Registry) alarmView(it AlarmItem, now time.Time, loc *time.Location) map[string]any {
	v := map[string]any{
		"id":          it.ID,
		"time":        it.Time,
		"date":        it.Date,
		"repeat_days": it.RepeatDays,
		"repeat_text": formatRepeatDaysRu(it.RepeatDays),
		"label":       it.Label,
		"sound_type":  it.SoundType,
		"sound_mode":  r.resolveAlarmSoundMode(it),
		"sound_label": r.alarmSoundLabel(it),
		"music_query": it.MusicQuery,
		"music_kind":  it.MusicKind,
		"enabled":     it.Enabled,
	}
	if it.SnoozeUntil != "" {
		if su, err := time.Parse(time.RFC3339, it.SnoozeUntil); err == nil {
			v["snooze_until"] = it.SnoozeUntil
			v["snooze_until_local"] = formatReminderTime(su, now, loc)
		}
	}
	return v
}

func (r *Registry) alarmsManage(ctx context.Context, args map[string]any) map[string]any {
	action := strings.ToLower(strings.TrimSpace(strArg(args, "action")))
	switch action {
	case "stop", "dismiss":
		ok, msg := r.StopRingingAlarm(ctx)
		return map[string]any{"ok": ok, "summary": msg}
	case "snooze":
		mins := intArg(args, "snooze_minutes", r.cfg.Alarms.EffectiveSnoozeMinutes())
		ok, hhmm, msg := r.SnoozeRingingAlarm(ctx, mins)
		return map[string]any{"ok": ok, "snooze_until_time": hhmm, "summary": msg}
	}

	r.fileMu.Lock()
	defer r.fileMu.Unlock()

	loc := r.userLocation()
	now := time.Now().In(loc)
	items := r.readAlarmsLocked()

	switch action {
	case "list":
		sortAlarmsByTime(items)
		views := make([]map[string]any, 0, len(items))
		for _, it := range items {
			views = append(views, r.alarmView(it, now, loc))
		}
		return map[string]any{
			"ok":     true,
			"count":  len(views),
			"alarms": views,
		}

	case "add", "create", "set":
		inMin := intArg(args, "in_minutes", 0)
		rawTime := strArg(args, "time")
		rawDate := strings.TrimSpace(strArg(args, "date"))
		repeat := parseRepeatDaysArg(args["repeat_days"])
		label := strings.TrimSpace(strArg(args, "label"))
		soundType := normalizeAlarmSoundType(strArg(args, "sound_type"))
		musicQuery := strings.TrimSpace(strArg(args, "music_query"))
		musicKind := normalizeAlarmMusicKind(strArg(args, "music_kind"))
		if musicQuery != "" && strArg(args, "sound_type") == "" {
			soundType = "music"
		}

		var hhmm, dateStr string
		if inMin > 0 {
			t := now.Add(time.Duration(inMin) * time.Minute)
			hhmm = fmt.Sprintf("%02d:%02d", t.Hour(), t.Minute())
			dateStr = t.Format("2006-01-02")
			repeat = nil
		} else {
			if strings.TrimSpace(rawTime) == "" {
				return map[string]any{
					"ok":    false,
					"error": "Нужно указать время будильника (например 08:00). Уточни у пользователя, во сколько разбудить.",
				}
			}
			var h, m int
			var err error
			hhmm, h, m, err = parseAlarmTimeInput(rawTime)
			if err != nil {
				return map[string]any{"ok": false, "error": err.Error()}
			}
			if len(repeat) == 0 {
				if rawDate != "" {
					if dt, err := time.ParseInLocation("2006-01-02", rawDate, loc); err == nil {
						dateStr = dt.Format("2006-01-02")
					} else {
						return map[string]any{"ok": false, "error": "Некорректная дата будильника (нужен YYYY-MM-DD)."}
					}
				} else {
					cand := time.Date(now.Year(), now.Month(), now.Day(), h, m, 0, 0, loc)
					if !cand.After(now.Add(10 * time.Second)) {
						cand = cand.AddDate(0, 0, 1)
					}
					dateStr = cand.Format("2006-01-02")
				}
			}
		}

		it := AlarmItem{
			ID:         strconv.FormatInt(time.Now().UnixNano(), 10),
			Time:       hhmm,
			Date:       dateStr,
			RepeatDays: repeat,
			Label:      label,
			SoundType:  soundType,
			MusicQuery: musicQuery,
			MusicKind:  musicKind,
			Enabled:    true,
			CreatedAt:  time.Now().UTC().Format(time.RFC3339),
		}
		items = append(items, it)
		r.saveJSON(r.alarmsPath(), items)

		schedDesc := formatRepeatDaysRu(it.RepeatDays)
		if len(it.RepeatDays) == 0 && it.Date != "" {
			if dt, err := time.ParseInLocation("2006-01-02", it.Date, loc); err == nil {
				h, m, _ := parseAlarmHHMM(it.Time)
				schedDesc = formatReminderTime(time.Date(dt.Year(), dt.Month(), dt.Day(), h, m, 0, 0, loc), now, loc)
			}
		}
		view := r.alarmView(it, now, loc)
		view["schedule_text"] = schedDesc
		return map[string]any{
			"ok":            true,
			"alarm":         view,
			"summary":       fmt.Sprintf("Поставил будильник на %s (%s).", it.Time, schedDesc),
			"sound_summary": r.alarmSoundLabel(it),
		}

	case "update", "edit", "toggle":
		idxs := findMatchingAlarms(items, strArg(args, "id"), strArg(args, "match"))
		if len(idxs) == 0 {
			return map[string]any{"ok": false, "error": "Не нашёл подходящий будильник."}
		}
		if len(idxs) > 1 {
			return map[string]any{"ok": false, "error": "Нашлось несколько будильников — уточни время или название."}
		}
		it := &items[idxs[0]]
		if action == "toggle" {
			if v, ok := args["enabled"].(bool); ok {
				it.Enabled = v
			} else {
				it.Enabled = !it.Enabled
			}
			it.SnoozeUntil = ""
		} else {
			if rawTime := strArg(args, "time"); strings.TrimSpace(rawTime) != "" {
				hhmm, _, _, err := parseAlarmTimeInput(rawTime)
				if err != nil {
					return map[string]any{"ok": false, "error": err.Error()}
				}
				it.Time = hhmm
				it.LastFiredKey = ""
				it.SnoozeUntil = ""
			}
			if _, hasRepeat := args["repeat_days"]; hasRepeat {
				it.RepeatDays = parseRepeatDaysArg(args["repeat_days"])
				if len(it.RepeatDays) > 0 {
					it.Date = ""
				}
			}
			if rawDate := strings.TrimSpace(strArg(args, "date")); rawDate != "" {
				if dt, err := time.ParseInLocation("2006-01-02", rawDate, loc); err == nil {
					it.Date = dt.Format("2006-01-02")
					it.RepeatDays = nil
					it.LastFiredKey = ""
				}
			}
			if _, hasLabel := args["label"]; hasLabel {
				it.Label = strings.TrimSpace(strArg(args, "label"))
			}
			if _, hasSound := args["sound_type"]; hasSound {
				it.SoundType = normalizeAlarmSoundType(strArg(args, "sound_type"))
			}
			if _, hasQ := args["music_query"]; hasQ {
				it.MusicQuery = strings.TrimSpace(strArg(args, "music_query"))
				if it.MusicQuery != "" && strArg(args, "sound_type") == "" {
					it.SoundType = "music"
				}
			}
			if _, hasK := args["music_kind"]; hasK {
				it.MusicKind = normalizeAlarmMusicKind(strArg(args, "music_kind"))
			}
			if v, ok := args["enabled"].(bool); ok {
				it.Enabled = v
			}
		}
		r.saveJSON(r.alarmsPath(), items)
		return map[string]any{
			"ok":    true,
			"alarm": r.alarmView(*it, now, loc),
		}

	case "delete", "remove":
		idxs := findMatchingAlarms(items, strArg(args, "id"), strArg(args, "match"))
		if len(idxs) == 0 {
			return map[string]any{"ok": false, "error": "Не нашёл такой будильник для удаления."}
		}
		if len(idxs) > 1 {
			return map[string]any{"ok": false, "error": "Нашлось несколько будильников — уточни время или название."}
		}
		removed := items[idxs[0]]
		items = append(items[:idxs[0]], items[idxs[0]+1:]...)
		r.saveJSON(r.alarmsPath(), items)
		return map[string]any{
			"ok":      true,
			"removed": r.alarmView(removed, now, loc),
			"summary": fmt.Sprintf("Удалил будильник на %s.", removed.Time),
		}

	default:
		return map[string]any{"ok": false, "error": "Неизвестное действие с будильником: " + action}
	}
}

func alarmsTool() ToolDef {
	return ToolDef{
		Type: "function",
		Function: ToolFunction{
			Name:        "alarms_manage",
			Description: "Управление будильниками колонки Жоры (с музыкой из Spotify/Яндекс Музыки или встроенной мелодией, повторением по дням недели, уведомлением и кнопками в Telegram).",
			Parameters: map[string]any{
				"type": "object",
				"properties": map[string]any{
					"action": map[string]any{
						"type":        "string",
						"enum":        []string{"add", "list", "update", "toggle", "delete", "stop", "snooze"},
						"description": "add — поставить новый; list — показать список; update — изменить; toggle — включить/выключить; delete — удалить; stop — выключить звонящий; snooze — отложить звонящий.",
					},
					"time": map[string]any{
						"type":        "string",
						"description": "Время срабатывания в формате HH:MM (24-часовой формат, локальное время пользователя).",
					},
					"date": map[string]any{
						"type":        "string",
						"description": "Дата для разового будильника в формате YYYY-MM-DD (если не указана, выберется ближайшее подходящее время сегодня или завтра).",
					},
					"in_minutes": map[string]any{
						"type":        "integer",
						"description": "Для разового будильника «разбуди через N минут».",
					},
					"repeat_days": map[string]any{
						"type":        "array",
						"items":       map[string]any{"type": "integer"},
						"description": "Дни повторения по ISO (1=Пн, 2=Вт, 3=Ср, 4=Чт, 5=Пт, 6=Сб, 7=Вс). По будням: [1,2,3,4,5], по выходным: [6,7], каждый день: [1,2,3,4,5,6,7].",
					},
					"label": map[string]any{
						"type":        "string",
						"description": "Короткое название будильника (например «На работу», «Тренировка»).",
					},
					"sound_type": map[string]any{
						"type":        "string",
						"enum":        []string{"default", "music", "chime"},
						"description": "default — настройка по умолчанию; music — музыка (Spotify / Яндекс Музыка); chime — встроенная мелодия без музыки.",
					},
					"music_query": map[string]any{
						"type":        "string",
						"description": "Песня, исполнитель, плейлист или настроение для пробуждения (если пользователь попросил конкретную музыку).",
					},
					"music_kind": map[string]any{
						"type":        "string",
						"enum":        []string{"auto", "track", "artist", "playlist", "mix"},
						"description": "Тип music_query: track, artist, playlist, mix (подборка по настроению/жанру) или auto.",
					},
					"enabled": map[string]any{
						"type":        "boolean",
						"description": "Для toggle/update: включить (true) или выключить (false).",
					},
					"id": map[string]any{
						"type":        "string",
						"description": "ID будильника (из list).",
					},
					"match": map[string]any{
						"type":        "string",
						"description": "Поиск будильника по времени, названию или музыке (например «08:00», «работа», «будни»).",
					},
					"snooze_minutes": map[string]any{
						"type":        "integer",
						"description": "На сколько минут отложить звонящий будильник.",
					},
				},
				"required": []string{"action"},
			},
		},
	}
}
