package tools

import (
	"bytes"
	"context"
	"encoding/base64"
	"encoding/json"
	"encoding/xml"
	"fmt"
	"html"
	"io"
	"net/http"
	"net/url"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"strings"
	"sync"
	"time"

	"github.com/alexukenov/zhora_assistant/standalone/internal/config"
)

type ToolDef struct {
	Type     string       `json:"type"`
	Function ToolFunction `json:"function"`
}

type ToolFunction struct {
	Name        string         `json:"name"`
	Description string         `json:"description"`
	Parameters  map[string]any `json:"parameters"`
}

type cacheEntry struct {
	value   string
	expires time.Time
}

type RecentLink struct {
	Title     string
	URL       string
	Source    string
	CreatedAt time.Time
}

type Registry struct {
	cfg          config.Config
	vpnClient    func(timeout time.Duration) *http.Client
	directClient func(timeout time.Duration) *http.Client

	curator         func(ctx context.Context, systemPrompt, userPrompt string) (string, error)
	soloistLogPaths []string
	soloistExec     func(ctx context.Context, args ...string) (string, error)
	spotifyAPIBase  string
	spotifyAuthURL  string
	yandexAPIBase   string
	quasarAPIBase   string
	glagolWSURL     string
	pcBridgeBaseURL string
	deezerAPIBase   string
	lrclibBaseURL   string
	youtubeBaseURL  string
	ddgBaseURL        string
	itunesBaseURL     string
	quasarConvLogPath string
	closeIdle         func()
	onTransportErr    func(error)
	music             *musicEngine
	duck              *musicDucker

	mu           sync.Mutex
	cache        map[string]cacheEntry
	recentLinks  []RecentLink
	spToken      string
	spExpiry     time.Time
	spUserToken  string
	spUserExpiry time.Time
	glagolToken  string
	glagolExpiry time.Time
	glagolDevID       string
	glagolPlat        string
	pendingSpoken     []pendingSpokenReminder
	firedCalReminders map[string]time.Time
	alarmMu           sync.Mutex
	activeAlarm       *activeAlarmState
	alarmChimePlayer  func(ctx context.Context)
	fileMu            sync.Mutex
}

func NewRegistry(
	cfg config.Config,
	vpnClient func(timeout time.Duration) *http.Client,
	directClient func(timeout time.Duration) *http.Client,
) *Registry {
	return &Registry{
		cfg:             cfg,
		vpnClient:       vpnClient,
		directClient:    directClient,
		soloistLogPaths: []string{"/tmp/soloist-run/soloist.log.1", "/tmp/soloist-run/soloist.log"},
		music:           newMusicEngine(),
		duck:            newMusicDucker(cfg.Spotify.EffectiveDuckVolumePct()),
		cache:           map[string]cacheEntry{},
	}
}

func (r *Registry) SetCurator(fn func(ctx context.Context, systemPrompt, userPrompt string) (string, error)) {
	r.curator = fn
}

func (r *Registry) SetCloseIdle(fn func()) {
	r.closeIdle = fn
}

func (r *Registry) SetOnTransportErr(fn func(error)) {
	r.onTransportErr = fn
}

func (r *Registry) SetSoloistExec(fn func(ctx context.Context, args ...string) (string, error)) {
	r.soloistExec = fn
}

func isFastTransportErr(err error) bool {
	if err == nil {
		return false
	}
	low := strings.ToLower(err.Error())
	return strings.Contains(low, "x509") ||
		strings.Contains(low, "eof") ||
		strings.Contains(low, "reset") ||
		strings.Contains(low, "handshake") ||
		strings.Contains(low, "closed")
}

func (r *Registry) doVPNRequest(ctx context.Context, timeout time.Duration, buildReq func() (*http.Request, error)) (*http.Response, error) {
	var lastErr error
	for attempt := 0; attempt < 3; attempt++ {
		req, err := buildReq()
		if err != nil {
			return nil, err
		}
		resp, err := r.vpnClient(timeout).Do(req)
		if err == nil || ctx.Err() != nil {
			return resp, err
		}
		lastErr = err
		if r.onTransportErr != nil {
			r.onTransportErr(err)
		} else if r.closeIdle != nil {
			r.closeIdle()
		}
		if attempt == 1 && !isFastTransportErr(err) {
			break
		}
		if attempt < 2 {
			select {
			case <-ctx.Done():
				return nil, ctx.Err()
			case <-time.After(120 * time.Millisecond):
			}
		}
	}
	return nil, lastErr
}

var (
	trackerKeyRe      = regexp.MustCompile(`(?i)\b[a-z][a-z0-9_]{1,15}-\d+\b`)
	gitlabShortWordRe = regexp.MustCompile(`(?i)\b(pr|mr|ci)\b`)
)

func (r *Registry) CalendarEnabled() bool {
	return r.calendarEnabled()
}

func (r *Registry) TrackerEnabled() bool {
	return r.trackerEnabled()
}

func (r *Registry) UseYandexMusic() bool {
	return r.cfg.YandexMusic.Enabled && strings.TrimSpace(r.cfg.YandexMusic.OAuthToken) != "" && !r.cfg.Spotify.Enabled
}

func (r *Registry) MusicEnabled() bool {
	return r.cfg.Spotify.Enabled || r.UseYandexMusic()
}

func (r *Registry) musicServiceLocative() string {
	if r.UseYandexMusic() {
		return "Яндекс Музыке"
	}
	return "Spotify"
}

func (r *Registry) EnabledIntegrations() []string {
	var mods []string
	if r.calendarEnabled() {
		mods = append(mods, "Календарь")
	}
	if r.PCControlEnabled() {
		mods = append(mods, "Управление компьютером")
	}
	if r.cfg.Spotify.Enabled {
		mods = append(mods, "Spotify")
	} else if r.UseYandexMusic() {
		mods = append(mods, "Яндекс Музыка")
	}
	if r.cfg.Telegram.Enabled && r.cfg.Telegram.BotToken != "" && r.cfg.Telegram.ChatID != "" {
		mods = append(mods, "Telegram")
	}
	if r.trackerEnabled() {
		mods = append(mods, "Яндекс Трекер")
	}
	if r.gitlabEnabled() {
		mods = append(mods, "GitLab")
	}
	return mods
}

func (r *Registry) SelectForQuery(query string) []ToolDef {
	q := strings.ToLower(query)
	var out []ToolDef

	if containsAny(q, "погод", "температур", "дожд", "снег", "градус", "ветер", "прогноз", "холодн", "тепл") {
		out = append(out, weatherTool())
	}
	if containsAny(q, "курс", "доллар", "евро", "юан", "валют", "рубл", "usd", "eur", "cny") {
		out = append(out, currencyTool())
	}
	hasScheduleAsk := containsAny(q, "план на", "планы на", "мои дела", "дела на", "что я завтра", "что я сегодня", "что завтра", "что сегодня", "на завтра", "на сегодня", "расписан")
	if hasScheduleAsk || containsAny(q, "заметк", "запиши", "список", "покуп") {
		out = append(out, notesTool())
	}
	if hasScheduleAsk || r.HasActiveReminders() || containsAny(q, "напомн", "напоминан", "сохран", "запомн", "не забыт", "не забуд", "перенес", "перестав", "поменяй время", "удали", "отмени", "убери", "запиши", "заметк") {
		out = append(out, remindersTool())
	}
	if r.IsAlarmRinging() || (!r.cfg.Alarms.UseAlice() && ((hasScheduleAsk && r.HasEnabledAlarms()) || containsAny(q, "будильник", "разбуд", "побудк", "просыпа", "проснут", "подъём", "подъем", "отлож"))) {
		out = append(out, alarmsTool())
	}
	if r.MusicEnabled() {
		fullMusic := containsAny(q,
			"spotify", "спотиф", "яндекс музык", "музык", "трек", "песн", "песен", "треки", "альбом", "плейлист",
			"поставь", "постав", "ставь", "включи", "включай", "запусти", "что играет", "кто поёт", "кто поет", "танцев",
			"исполнител", "артист", "групп", "рэпер", "певец", "певиц", "музыкант", "дискограф",
			"стил", "вкус", "слуша", "любим", "топ", "пробужден", "утренн", "бодр", "потанц", "весел", "спокойн", "расслаб",
			"фон", "работ", "спорт", "трениров", "вечер", "романт", "новинк", "новеньк", "свеж",
			"другое", "другую", "повтор", "подбор", "микс", "выруби", "выключи",
			"поётся", "поется", "поют", "поёт", "поет", "слова", "строчк", "припев", "напев", "за песня", "за трек", "как называется", "вспомн",
		)
		if fullMusic {
			out = append(out, spotifyControlTool(), spotifyNowPlayingTool(), spotifyPlayMixTool())
			if r.UseYandexMusic() || (r.cfg.Spotify.ClientID != "" && r.cfg.Spotify.ClientSecret != "") {
				out = append(out, spotifySearchPlayTool(), spotifyFindByLyricsTool())
			}
		} else if containsAny(q, "пауз", "скип", "следующ", "предыдущ") {
			out = append(out, spotifyControlTool())
		}
	}
	hasNews := containsAny(q, "новост", "свежи", "происшеств", "случил", "последни", "умер", "погиб", "скончал", "слышал", "правда", "что с ", "проверь", "в мире", "сегодня про", "жив ли", "живой ли")
	hasTG := r.cfg.Telegram.Enabled && r.cfg.Telegram.BotToken != "" && r.cfg.Telegram.ChatID != "" &&
		containsAny(q, "телеграм", "telegram", "тг", "отправ", "пришл", "скин", "напиши мне", "ссылк")
	if hasNews {
		out = append(out, newsTool())
	}
	// Always attach web_search so the assistant never guesses about fresh facts or events.
	out = append(out, webSearchTool())
	if hasTG {
		out = append(out, telegramSendTool())
		if !hasNews && containsAny(q, "новост") {
			out = append(out, newsTool())
		}
	}
	if r.trackerEnabled() {
		out = append(out, trackerMyTasksTool(), sendWorkdayPlanTool())
		if trackerKeyRe.MatchString(q) || containsAny(q, "задач", "трекер", "тикет", "таск", "спринт", "очеред", "studio", "issue", "task", "ticket", "sprint", "план", "дайджест", "сводк", "работ") {
			out = append(out, trackerIssueDetailsTool(), trackerSearchTool())
		}
	}
	if r.gitlabEnabled() && (gitlabShortWordRe.MatchString(q) || containsAny(q, "гитлаб", "gitlab", "пайплайн", "pipeline", "сборк", "билд", "build", "мр", "мердж", "merge", "ветк", "коммит", "деплой", "deploy")) {
		out = append(out, gitlabPipelinesTool(), gitlabMergeRequestsTool(), gitlabOverviewTool())
	}
	if r.calendarEnabled() {
		out = append(out, calendarScheduleTool())
	}
	if r.PCControlEnabled() {
		explicitPC := containsAny(q, "комп", "пк", "ноут", "мак")
		if explicitPC || containsAny(q,
			"экран", "открой", "запусти", "браузер", "сайт",
			"ютуб", "youtube", "озон", "ozon", "wildberries", "вб", "гугл", "google",
			"кинопоиск", "хабр", "github", "гитхаб", "figma", "дискорд", "discord",
			"блокнот", "калькулятор", "заблокируй", "сон", "усыпи", "батаре", "диск",
			"статус пк", "статус комп",
		) {
			out = append(out, pcOpenSiteTool(), pcOpenAppTool(), pcStatusTool(), pcPowerTool())
			if explicitPC {
				out = append(out, pcVolumeTool())
			}
		}
	}
	return out
}

func (r *Registry) Execute(ctx context.Context, name string, rawArgs string) string {
	var args map[string]any
	if strings.TrimSpace(rawArgs) != "" {
		_ = json.Unmarshal([]byte(rawArgs), &args)
	}
	if args == nil {
		args = map[string]any{}
	}

	var res map[string]any
	switch name {
	case "get_weather":
		res = r.getWeather(ctx, strArg(args, "city"))
	case "get_currency_rates":
		res = r.getCurrencyRates(ctx)
	case "get_news":
		res = r.getNews(ctx, strArg(args, "topic"))
	case "web_search":
		res = r.webSearch(ctx, strArg(args, "query"))
	case "notes_manage":
		res = r.notesManage(strArg(args, "action"), strArg(args, "text"), intArg(args, "index", -1))
	case "reminders_manage":
		var leadPtr *int
		if v, ok := args["lead_minutes"].(float64); ok {
			n := int(v)
			leadPtr = &n
		}
		isExact, _ := args["is_exact_time"].(bool)
		res = r.remindersManage(
			strArg(args, "action"),
			strArg(args, "text"),
			strArg(args, "at"),
			intArg(args, "in_minutes", 0),
			leadPtr,
			isExact,
			strArg(args, "id"),
			strArg(args, "match"),
		)
	case "alarms_manage":
		res = r.alarmsManage(ctx, args)
	case "spotify_control":
		res = r.spotifyControl(ctx, strArg(args, "action"))
	case "spotify_now_playing":
		res = r.spotifyNowPlaying(ctx)
	case "spotify_play_search":
		res = r.spotifyPlaySearchWithContext(ctx, strArg(args, "query"), strArg(args, "kind"), strArg(args, "sort"), strArg(args, "query"))
	case "spotify_find_by_lyrics":
		wantPlay := true
		if v, ok := args["play"].(bool); ok {
			wantPlay = v
		}
		var req LyricsRequest
		_ = json.Unmarshal([]byte(rawArgs), &req)
		if !wantPlay {
			res = r.findSongByLyrics(ctx, req, false)
		} else {
			ok, outcome, msg := r.StartSpotifyLyricsVoice(ctx, req, 0)
			res = map[string]any{"ok": ok, "outcome": outcome, "summary": msg}
			if !ok {
				res["error"] = msg
			}
		}
	case "spotify_play_mix":
		var intent MixIntent
		_ = json.Unmarshal([]byte(rawArgs), &intent)
		ok, outcome, msg := r.StartSpotifyMixAsync(ctx, intent)
		res = map[string]any{"ok": ok, "outcome": outcome, "summary": msg}
		if !ok {
			res["error"] = msg
		}
	case "telegram_send":
		res = r.telegramSend(ctx, strArg(args, "text"))
	case "tracker_my_tasks":
		res = r.trackerMyTasks(ctx, strArg(args, "status_filter"))
	case "send_workday_plan":
		res = r.sendWorkdayPlan(ctx, strArg(args, "day"))
	case "tracker_issue_details":
		res = r.trackerIssueDetails(ctx, strArg(args, "issue_key"))
	case "tracker_search":
		res = r.trackerSearch(ctx, strArg(args, "query"))
	case "gitlab_pipelines":
		res = r.gitlabPipelines(ctx, strArg(args, "project"), intArg(args, "limit", 5))
	case "gitlab_merge_requests":
		res = r.gitlabMergeRequests(ctx, strArg(args, "project"), strArg(args, "state"), intArg(args, "limit", 8))
	case "gitlab_project_overview":
		res = r.gitlabProjectOverview(ctx, strArg(args, "project"))
	case "calendar_schedule":
		res = r.calendarSchedule(ctx, strArg(args, "scope"))
	case "pc_open_site":
		res = r.execPCBridge(ctx, "open_site", args)
	case "pc_open_app":
		res = r.execPCBridge(ctx, "open_app", args)
	case "pc_volume":
		res = r.execPCBridge(ctx, "volume", args)
	case "pc_status":
		res = r.execPCBridge(ctx, "status", args)
	case "pc_power":
		res = r.execPCBridge(ctx, "power", args)
	default:
		res = map[string]any{"ok": false, "error": "неизвестный инструмент: " + name}
	}
	b, _ := json.Marshal(res)
	return string(b)
}

func (r *Registry) RememberLinks(items []RecentLink) {
	if len(items) == 0 {
		return
	}
	now := time.Now()
	cutoff := now.Add(-30 * time.Minute)
	r.mu.Lock()
	defer r.mu.Unlock()
	kept := make([]RecentLink, 0, 6)
	seen := map[string]bool{}
	for _, it := range items {
		u := strings.TrimSpace(it.URL)
		if u == "" || seen[u] {
			continue
		}
		seen[u] = true
		if it.CreatedAt.IsZero() {
			it.CreatedAt = now
		}
		kept = append(kept, it)
		if len(kept) >= 6 {
			break
		}
	}
	for _, old := range r.recentLinks {
		if old.CreatedAt.Before(cutoff) || seen[old.URL] {
			continue
		}
		seen[old.URL] = true
		kept = append(kept, old)
		if len(kept) >= 6 {
			break
		}
	}
	r.recentLinks = kept
}

func (r *Registry) HasRecentLinks() bool {
	cutoff := time.Now().Add(-30 * time.Minute)
	r.mu.Lock()
	defer r.mu.Unlock()
	for _, it := range r.recentLinks {
		if !it.CreatedAt.Before(cutoff) {
			return true
		}
	}
	return false
}

func (r *Registry) RecentLinksPrompt() string {
	cutoff := time.Now().Add(-30 * time.Minute)
	r.mu.Lock()
	defer r.mu.Unlock()
	var lines []string
	for _, it := range r.recentLinks {
		if it.CreatedAt.Before(cutoff) {
			continue
		}
		lines = append(lines, fmt.Sprintf("- %s: %s", it.Title, it.URL))
	}
	if len(lines) == 0 {
		return ""
	}
	return "Недавние ссылки из поиска/новостей/календаря (если пользователь просит скинуть ссылку в Telegram — используй именно эти URL): " + strings.Join(lines, " | ")
}

func (r *Registry) getCached(key string) (string, bool) {
	r.mu.Lock()
	defer r.mu.Unlock()
	ent, ok := r.cache[key]
	if !ok || time.Now().After(ent.expires) {
		return "", false
	}
	return ent.value, true
}

func (r *Registry) setCached(key, val string, ttl time.Duration) {
	r.mu.Lock()
	defer r.mu.Unlock()
	r.cache[key] = cacheEntry{value: val, expires: time.Now().Add(ttl)}
}

// --- Weather (Open-Meteo, direct or via VPN fallback) ---

func formatDigestWeather(temp, apparent float64, curCode int, dailyMin, dailyMax []float64, dailyPrec, dailyCode []int, dayOffset int) string {
	if dayOffset == 1 {
		if len(dailyMin) <= 1 || len(dailyMax) <= 1 {
			return ""
		}
		code := curCode
		if len(dailyCode) > 1 {
			code = dailyCode[1]
		}
		s := fmt.Sprintf("%.0f…%.0f°C, %s", dailyMin[1], dailyMax[1], wmoLabel(code))
		if len(dailyPrec) > 1 && dailyPrec[1] > 0 {
			s += fmt.Sprintf(", осадки %d%%", dailyPrec[1])
		}
		return s
	}
	cond := wmoLabel(curCode)
	s := fmt.Sprintf("%.0f°C (ощущается %.0f°C), %s", temp, apparent, cond)
	if len(dailyMin) > 0 && len(dailyMax) > 0 {
		s += fmt.Sprintf(", днём %.0f…%.0f°C", dailyMin[0], dailyMax[0])
	}
	if len(dailyPrec) > 0 && dailyPrec[0] > 0 {
		s += fmt.Sprintf(", осадки %d%%", dailyPrec[0])
	}
	return s
}

func (r *Registry) fetchWeather(ctx context.Context, city string) (full, todayShort, tomorrowShort string, err error) {
	city = strings.TrimSpace(city)
	if city == "" {
		city = strings.TrimSpace(r.cfg.Assistant.City)
	}
	if city == "" {
		city = "Москва"
	}
	lc := strings.ToLower(city)
	ckFull := "weather:" + lc
	ck0 := "weather:0:" + lc
	ck1 := "weather:1:" + lc
	vFull, okF := r.getCached(ckFull)
	v0, ok0 := r.getCached(ck0)
	v1, ok1 := r.getCached(ck1)
	if okF && ok0 && ok1 {
		return vFull, v0, v1, nil
	}

	geoURL := "https://geocoding-api.open-meteo.com/v1/search?count=1&language=ru&format=json&name=" + url.QueryEscape(city)
	geoBody, err := r.doGET(ctx, geoURL, 6*time.Second, false)
	if err != nil {
		return "", "", "", fmt.Errorf("не удалось найти город: %w", err)
	}
	var geo struct {
		Results []struct {
			Name      string  `json:"name"`
			Latitude  float64 `json:"latitude"`
			Longitude float64 `json:"longitude"`
		} `json:"results"`
	}
	if err := json.Unmarshal(geoBody, &geo); err != nil || len(geo.Results) == 0 {
		return "", "", "", fmt.Errorf("город не найден: %s", city)
	}
	g := geo.Results[0]
	fcURL := fmt.Sprintf(
		"https://api.open-meteo.com/v1/forecast?latitude=%.4f&longitude=%.4f&current=temperature_2m,apparent_temperature,wind_speed_10m,weather_code&daily=temperature_2m_max,temperature_2m_min,precipitation_probability_max,weather_code&forecast_days=2&timezone=auto",
		g.Latitude, g.Longitude,
	)
	fcBody, err := r.doGET(ctx, fcURL, 6*time.Second, false)
	if err != nil {
		return "", "", "", fmt.Errorf("ошибка прогноза погоды: %w", err)
	}
	var fc struct {
		Current struct {
			Temp     float64 `json:"temperature_2m"`
			Apparent float64 `json:"apparent_temperature"`
			Wind     float64 `json:"wind_speed_10m"`
			Code     int     `json:"weather_code"`
		} `json:"current"`
		Daily struct {
			Max  []float64 `json:"temperature_2m_max"`
			Min  []float64 `json:"temperature_2m_min"`
			Prec []int     `json:"precipitation_probability_max"`
			Code []int     `json:"weather_code"`
		} `json:"daily"`
	}
	if err := json.Unmarshal(fcBody, &fc); err != nil {
		return "", "", "", fmt.Errorf("ошибка разбора погоды")
	}
	cond := wmoLabel(fc.Current.Code)
	full = fmt.Sprintf("%s: %.0f°C (ощущается как %.0f°C), %s, ветер %.0f м/с.", g.Name, fc.Current.Temp, fc.Current.Apparent, cond, fc.Current.Wind/3.6)
	if len(fc.Daily.Min) > 0 && len(fc.Daily.Max) > 0 {
		full += fmt.Sprintf(" Сегодня от %.0f до %.0f°C.", fc.Daily.Min[0], fc.Daily.Max[0])
	}
	if len(fc.Daily.Prec) > 0 && fc.Daily.Prec[0] > 0 {
		full += fmt.Sprintf(" Вероятность осадков %d%%.", fc.Daily.Prec[0])
	}
	todayShort = formatDigestWeather(fc.Current.Temp, fc.Current.Apparent, fc.Current.Code, fc.Daily.Min, fc.Daily.Max, fc.Daily.Prec, fc.Daily.Code, 0)
	tomorrowShort = formatDigestWeather(fc.Current.Temp, fc.Current.Apparent, fc.Current.Code, fc.Daily.Min, fc.Daily.Max, fc.Daily.Prec, fc.Daily.Code, 1)
	r.setCached(ckFull, full, 10*time.Minute)
	r.setCached(ck0, todayShort, 10*time.Minute)
	r.setCached(ck1, tomorrowShort, 10*time.Minute)
	return full, todayShort, tomorrowShort, nil
}

func (r *Registry) getWeatherSummary(ctx context.Context, city string, dayOffset int) (string, error) {
	_, todayShort, tomorrowShort, err := r.fetchWeather(ctx, city)
	if err != nil {
		return "", err
	}
	if dayOffset == 1 {
		return tomorrowShort, nil
	}
	return todayShort, nil
}

func (r *Registry) getWeather(ctx context.Context, city string) map[string]any {
	summary, _, _, err := r.fetchWeather(ctx, city)
	if err != nil {
		return map[string]any{"ok": false, "error": err.Error()}
	}
	return map[string]any{"ok": true, "summary": summary}
}

func wmoLabel(code int) string {
	switch {
	case code == 0:
		return "ясно"
	case code <= 2:
		return "переменная облачность"
	case code == 3:
		return "пасмурно"
	case code == 45 || code == 48:
		return "туман"
	case code >= 51 && code <= 57:
		return "морось"
	case code >= 61 && code <= 67, code >= 80 && code <= 82:
		return "дождь"
	case code >= 71 && code <= 77, code == 85 || code == 86:
		return "снег"
	case code >= 95:
		return "гроза"
	default:
		return "облачно"
	}
}

// --- Currency (CBR daily JSON, direct) ---

func (r *Registry) getCurrencyRates(ctx context.Context) map[string]any {
	const ck = "cbr_rates"
	if v, ok := r.getCached(ck); ok {
		return map[string]any{"ok": true, "summary": v, "cached": true}
	}
	body, err := r.doGET(ctx, "https://www.cbr-xml-daily.ru/daily_json.js", 5*time.Second, false)
	if err != nil {
		return map[string]any{"ok": false, "error": "не удалось получить курсы ЦБ: " + err.Error()}
	}
	var data struct {
		Valute map[string]struct {
			Nominal float64 `json:"Nominal"`
			Value   float64 `json:"Value"`
		} `json:"Valute"`
	}
	if err := json.Unmarshal(body, &data); err != nil {
		return map[string]any{"ok": false, "error": "ошибка разбора курсов ЦБ"}
	}
	parts := []string{}
	for _, code := range []string{"USD", "EUR", "CNY"} {
		if v, ok := data.Valute[code]; ok && v.Nominal > 0 {
			parts = append(parts, fmt.Sprintf("%s %.2f ₽", code, v.Value/v.Nominal))
		}
	}
	summary := "Курсы ЦБ РФ: " + strings.Join(parts, ", ")
	r.setCached(ck, summary, 30*time.Minute)
	return map[string]any{"ok": true, "summary": summary}
}

// --- News (Google News RSS via VPN fallback) ---

type rssFeed struct {
	Channel struct {
		Items []struct {
			Title   string `xml:"title"`
			Link    string `xml:"link"`
			PubDate string `xml:"pubDate"`
			Source  string `xml:"source"`
		} `xml:"item"`
	} `xml:"channel"`
}

func parseGoogleNewsRSS(xmlBytes []byte, maxItems int) []map[string]string {
	var feed rssFeed
	if err := xml.Unmarshal(xmlBytes, &feed); err != nil {
		return nil
	}
	if maxItems <= 0 {
		maxItems = 5
	}
	var out []map[string]string
	for _, it := range feed.Channel.Items {
		title := stripHTML(it.Title)
		link := strings.TrimSpace(it.Link)
		if title == "" {
			continue
		}
		out = append(out, map[string]string{
			"title":  title,
			"url":    link,
			"source": strings.TrimSpace(it.Source),
			"date":   strings.TrimSpace(it.PubDate),
		})
		if len(out) >= maxItems {
			break
		}
	}
	return out
}

func (r *Registry) getNews(ctx context.Context, topic string) map[string]any {
	t := strings.TrimSpace(topic)
	ck := "news:" + strings.ToLower(t)
	if v, ok := r.getCached(ck); ok {
		var items []map[string]string
		if json.Unmarshal([]byte(v), &items) == nil {
			var links []RecentLink
			for _, it := range items {
				links = append(links, RecentLink{Title: it["title"], URL: it["url"], Source: "news"})
			}
			r.RememberLinks(links)
			return map[string]any{"ok": true, "items": items, "cached": true}
		}
	}
	feedURL := "https://news.google.com/rss?hl=ru&gl=RU&ceid=RU:ru"
	if t != "" {
		feedURL = "https://news.google.com/rss/search?q=" + url.QueryEscape(t) + "&hl=ru&gl=RU&ceid=RU:ru"
	}
	body, err := r.doGET(ctx, feedURL, 8*time.Second, true)
	if err != nil {
		return map[string]any{"ok": false, "error": "не удалось загрузить новости: " + err.Error()}
	}
	items := parseGoogleNewsRSS(body, 5)
	if len(items) == 0 {
		return map[string]any{"ok": false, "error": "свежих новостей по запросу не нашлось"}
	}
	var links []RecentLink
	for _, it := range items {
		links = append(links, RecentLink{Title: it["title"], URL: it["url"], Source: "news"})
	}
	r.RememberLinks(links)
	if b, err := json.Marshal(items); err == nil {
		r.setCached(ck, string(b), 5*time.Minute)
	}
	return map[string]any{"ok": true, "items": items}
}

// --- Web search (DuckDuckGo Lite HTML + Wikipedia/News fallback via VPN) ---

var (
	ddgAnchorRe  = regexp.MustCompile(`(?is)<a[^>]+href=['"]([^'"]+)['"][^>]+class=['"]result-link['"][^>]*>(.*?)</a>|<a[^>]+class=['"]result-link['"][^>]+href=['"]([^'"]+)['"][^>]*>(.*?)</a>`)
	ddgSnippetRe = regexp.MustCompile(`(?is)<td[^>]+class=['"]result-snippet['"][^>]*>(.*?)</td>`)
	htmlTagRe    = regexp.MustCompile(`(?s)<[^>]+>`)
	wsRe         = regexp.MustCompile(`\s+`)
)

func extractDDGHref(rawHref string) string {
	h := html.UnescapeString(strings.TrimSpace(rawHref))
	if strings.HasPrefix(h, "//") {
		h = "https:" + h
	}
	if u, err := url.Parse(h); err == nil {
		if uddg := u.Query().Get("uddg"); uddg != "" {
			if strings.HasPrefix(uddg, "http://") || strings.HasPrefix(uddg, "https://") {
				return uddg
			}
		}
	}
	if strings.HasPrefix(h, "http://") || strings.HasPrefix(h, "https://") {
		return h
	}
	return ""
}

func parseDDGLiteResults(page string, maxItems int) []map[string]string {
	if maxItems <= 0 {
		maxItems = 5
	}
	anchors := ddgAnchorRe.FindAllStringSubmatch(page, maxItems)
	snips := ddgSnippetRe.FindAllStringSubmatch(page, maxItems)
	var items []map[string]string
	for i, m := range anchors {
		href := firstNonEmpty(m[1], m[3])
		rawTitle := firstNonEmpty(m[2], m[4])
		title := stripHTML(rawTitle)
		if title == "" {
			continue
		}
		snip := ""
		if i < len(snips) {
			snip = stripHTML(snips[i][1])
		}
		items = append(items, map[string]string{
			"title":   title,
			"url":     extractDDGHref(href),
			"snippet": snip,
		})
	}
	return items
}

func (r *Registry) webSearch(ctx context.Context, query string) map[string]any {
	q := strings.TrimSpace(query)
	if q == "" {
		return map[string]any{"ok": false, "error": "пустой поисковый запрос"}
	}
	low := strings.ToLower(q)
	if containsAny(low, "новост", "происшеств", "случил", "умер", "погиб", "скончал") {
		return r.getNews(ctx, q)
	}
	ck := "ddg:" + low
	if v, ok := r.getCached(ck); ok {
		var items []map[string]string
		if json.Unmarshal([]byte(v), &items) == nil {
			var links []RecentLink
			for _, it := range items {
				links = append(links, RecentLink{Title: it["title"], URL: it["url"], Source: "search"})
			}
			r.RememberLinks(links)
			return map[string]any{"ok": true, "items": items, "cached": true}
		}
	}

	var items []map[string]string
	form := url.Values{"q": {q}, "kl": {"ru-ru"}}.Encode()
	for attempt := 0; attempt < 2; attempt++ {
		req, err := http.NewRequestWithContext(ctx, http.MethodPost, "https://lite.duckduckgo.com/lite/", strings.NewReader(form))
		if err != nil {
			break
		}
		req.Header.Set("Content-Type", "application/x-www-form-urlencoded")
		req.Header.Set("User-Agent", "Mozilla/5.0 (compatible; StationZhora/2.0)")
		resp, err := r.vpnClient(8 * time.Second).Do(req)
		if err != nil {
			continue
		}
		raw, _ := io.ReadAll(io.LimitReader(resp.Body, 256*1024))
		resp.Body.Close()
		items = parseDDGLiteResults(string(raw), 5)
		if len(items) > 0 {
			break
		}
	}

	// Fallback 1: Wikipedia RU opensearch API
	if len(items) == 0 {
		wikiURL := "https://ru.wikipedia.org/w/api.php?action=opensearch&limit=4&namespace=0&format=json&search=" + url.QueryEscape(q)
		if body, err := r.doGET(ctx, wikiURL, 6*time.Second, true); err == nil {
			var arr []json.RawMessage
			if json.Unmarshal(body, &arr) == nil && len(arr) >= 4 {
				var titles, descs, urls []string
				_ = json.Unmarshal(arr[1], &titles)
				_ = json.Unmarshal(arr[2], &descs)
				_ = json.Unmarshal(arr[3], &urls)
				for i := range titles {
					u := ""
					if i < len(urls) {
						u = urls[i]
					}
					d := ""
					if i < len(descs) {
						d = descs[i]
					}
					items = append(items, map[string]string{
						"title":   titles[i],
						"url":     u,
						"snippet": d,
					})
				}
			}
		}
	}

	// Fallback 2: Google News RSS
	if len(items) == 0 {
		newsRes := r.getNews(ctx, q)
		if ok, _ := newsRes["ok"].(bool); ok {
			return newsRes
		}
		return map[string]any{"ok": false, "error": "ничего не найдено"}
	}

	var links []RecentLink
	for _, it := range items {
		links = append(links, RecentLink{Title: it["title"], URL: it["url"], Source: "search"})
	}
	r.RememberLinks(links)
	if b, err := json.Marshal(items); err == nil {
		r.setCached(ck, string(b), 5*time.Minute)
	}
	return map[string]any{"ok": true, "items": items}
}

func stripHTML(s string) string {
	s = htmlTagRe.ReplaceAllString(s, " ")
	s = html.UnescapeString(s)
	return strings.TrimSpace(wsRe.ReplaceAllString(s, " "))
}

// --- Notes & Reminders (local JSON files) ---

type noteItem struct {
	Text      string `json:"text"`
	CreatedAt string `json:"created_at"`
}

func (r *Registry) notesPath() string {
	return filepath.Join(r.cfg.DataDir, "notes.json")
}

func (r *Registry) notesManage(action, text string, idx int) map[string]any {
	r.fileMu.Lock()
	defer r.fileMu.Unlock()

	var notes []noteItem
	if raw, err := os.ReadFile(r.notesPath()); err == nil {
		_ = json.Unmarshal(raw, &notes)
	}
	switch strings.ToLower(strings.TrimSpace(action)) {
	case "add":
		t := strings.TrimSpace(text)
		if t == "" {
			return map[string]any{"ok": false, "error": "пустая заметка"}
		}
		notes = append(notes, noteItem{Text: t, CreatedAt: time.Now().Format(time.RFC3339)})
		r.saveJSON(r.notesPath(), notes)
		return map[string]any{"ok": true, "count": len(notes), "added": t}
	case "delete":
		if idx < 0 || idx >= len(notes) {
			return map[string]any{"ok": false, "error": "неверный номер заметки"}
		}
		rem := notes[idx].Text
		notes = append(notes[:idx], notes[idx+1:]...)
		r.saveJSON(r.notesPath(), notes)
		return map[string]any{"ok": true, "deleted": rem, "count": len(notes)}
	case "clear":
		notes = nil
		r.saveJSON(r.notesPath(), notes)
		return map[string]any{"ok": true, "count": 0}
	default:
		return map[string]any{"ok": true, "notes": notes, "count": len(notes)}
	}
}

func (r *Registry) saveJSON(path string, v any) {
	_ = os.MkdirAll(filepath.Dir(path), 0o700)
	b, _ := json.MarshalIndent(v, "", "  ")
	tmp := path + ".tmp"
	if os.WriteFile(tmp, b, 0o600) == nil {
		_ = os.Rename(tmp, path)
	}
}

// --- Spotify (local soloist ctl + Web API search via VPN) ---

func (r *Registry) runSoloistCtl(ctx context.Context, args ...string) (string, error) {
	dir := r.cfg.Spotify.SoloistDir
	ld := filepath.Join(dir, "lib", "ld-linux-armhf.so.3")
	libDir := filepath.Join(dir, "lib")
	bin := filepath.Join(dir, "bin", "soloist")
	dataDir := filepath.Join(dir, "data")
	if _, err := os.Stat(bin); err != nil {
		return "", fmt.Errorf("soloist_not_installed")
	}
	ctlTimeout := 5 * time.Second
	if len(args) > 0 && (args[0] == "play" || args[0] == "activate") {
		ctlTimeout = 8 * time.Second
	}
	cmdCtx, cancel := context.WithTimeout(ctx, ctlTimeout)
	defer cancel()
	full := append([]string{"--library-path", libDir, bin, "ctl"}, args...)
	full = append(full, "-D", dataDir)
	cmd := exec.CommandContext(cmdCtx, ld, full...)
	var out bytes.Buffer
	cmd.Stdout = &out
	cmd.Stderr = &out
	err := cmd.Run()
	return strings.TrimSpace(out.String()), err
}

func (r *Registry) spotifyControl(ctx context.Context, action string) map[string]any {
	if r.UseYandexMusic() {
		return r.yandexControl(ctx, action)
	}
	act := strings.ToLower(strings.TrimSpace(action))
	var beforeURI string
	if (act == "next" || act == "skip") && r.hasActiveMusicSession() {
		if st := r.cachedSoloistNow(ctx); st != nil {
			beforeURI = strings.TrimSpace(st.Item.URI)
		}
	}
	r.invalidateNowCache()
	var ctlArgs []string
	switch act {
	case "pause", "stop":
		ctlArgs = []string{"pause"}
	case "play", "resume":
		ctlArgs = []string{"play"}
	case "next", "skip":
		ctlArgs = []string{"next"}
	case "prev", "previous":
		ctlArgs = []string{"prev"}
	case "restart", "replay":
		out, err := r.execSoloist(ctx, "seek", "0")
		if err != nil {
			code, msg := classifySoloistError(out, err)
			return map[string]any{"ok": false, "outcome": code, "error": msg}
		}
		if st, _, serr := r.querySoloistNow(ctx); serr == nil && st != nil && st.Status == "paused" {
			_, _ = r.execSoloist(ctx, "play")
		}
		r.markPreflightOK()
		r.invalidateNowCache()
		return map[string]any{"ok": true, "outcome": "confirmed", "output": out}
	case "cancel":
		prev := r.getRecentMusicJobStatus(5 * time.Minute)
		r.CancelMusicJobs()
		toolName := "spotify_play_mix"
		reqText := ""
		if prev != nil {
			toolName = prev.Tool
			reqText = prev.Request
		}
		r.setMusicJobStatus(MusicJobStatus{Tool: toolName, Request: reqText, State: "canceled"})
		return map[string]any{"ok": true, "outcome": "confirmed"}
	default:
		return map[string]any{"ok": false, "error": "неизвестное действие Spotify: " + act}
	}
	if (act == "next" || act == "skip") && r.hasActiveMusicSession() && r.hasActiveWaveQueue() {
		qCtx, qCancel := context.WithTimeout(ctx, 2*time.Second)
		qOut, qErr := r.execSoloist(qCtx, "queue", "1")
		qCancel()
		if qErr != nil || !strings.Contains(qOut, "[queue]") {
			if next, ok := r.popActiveWaveNext(); ok {
				out, err := r.execSoloistPlayWithRetry(ctx, next.URI)
				if err != nil {
					code, msg := classifySoloistError(out, err)
					if code == "not_logged_in" || code == "soloist_not_installed" {
						r.markPreflightIssue(code, msg)
					}
					return map[string]any{"ok": false, "outcome": code, "error": msg}
				}
				r.markPreflightOK()
				r.invalidateNowCache()
				r.recordPlayedURI(next.URI)
				r.rememberRecommended(next)
				if pivoted := r.onSpotifyNextControlForURI(ctx, beforeURI); !pivoted {
					r.advanceSessionTrack(next)
					r.restartContinueMixForTrack(next)
				}
				return map[string]any{"ok": true, "outcome": "confirmed", "output": out, "title": next.Title, "artist": next.Artist}
			}
		}
	}

	var out string
	var err error
	if act == "prev" || act == "previous" {
		out, err = r.spotifyPrev(ctx)
	} else {
		out, err = r.execSoloist(ctx, ctlArgs...)
	}
	if err != nil {
		code, msg := classifySoloistError(out, err)
		if code == "not_logged_in" || code == "soloist_not_installed" {
			r.markPreflightIssue(code, msg)
		}
		return map[string]any{"ok": false, "outcome": code, "error": msg}
	}
	r.markPreflightOK()
	r.invalidateNowCache()
	if act == "next" || act == "skip" {
		r.onSpotifyNextControlForURI(ctx, beforeURI)
	}
	return map[string]any{"ok": true, "outcome": "confirmed", "output": out}
}

func (r *Registry) spotifyNowPlaying(ctx context.Context) map[string]any {
	if r.UseYandexMusic() {
		return r.yandexNowPlaying(ctx)
	}
	out, err := r.execSoloist(ctx, "now", "--json")
	if err != nil {
		code, msg := classifySoloistError(out, err)
		return map[string]any{"ok": false, "outcome": code, "error": msg}
	}
	return map[string]any{"ok": true, "now": out}
}

func (r *Registry) spotifyToken(ctx context.Context) (string, error) {
	if r.UseYandexMusic() {
		return strings.TrimSpace(r.cfg.YandexMusic.OAuthToken), nil
	}
	r.mu.Lock()
	if r.spToken != "" && time.Now().Before(r.spExpiry) {
		tok := r.spToken
		r.mu.Unlock()
		return tok, nil
	}
	r.mu.Unlock()

	auth := base64.StdEncoding.EncodeToString([]byte(r.cfg.Spotify.ClientID + ":" + r.cfg.Spotify.ClientSecret))
	resp, err := r.doVPNRequest(ctx, 8*time.Second, func() (*http.Request, error) {
		req, err := http.NewRequestWithContext(ctx, http.MethodPost, r.spotifyAuthEndpoint(), strings.NewReader("grant_type=client_credentials"))
		if err != nil {
			return nil, err
		}
		req.Header.Set("Authorization", "Basic "+auth)
		req.Header.Set("Content-Type", "application/x-www-form-urlencoded")
		return req, nil
	})
	if err != nil {
		return "", err
	}
	defer resp.Body.Close()
	var parsed struct {
		AccessToken string `json:"access_token"`
		ExpiresIn   int    `json:"expires_in"`
	}
	if err := json.NewDecoder(resp.Body).Decode(&parsed); err != nil || parsed.AccessToken == "" {
		return "", fmt.Errorf("spotify token error (HTTP %d)", resp.StatusCode)
	}
	ttl := time.Duration(parsed.ExpiresIn-60) * time.Second
	if ttl < time.Minute {
		ttl = 5 * time.Minute
	}
	r.mu.Lock()
	r.spToken = parsed.AccessToken
	r.spExpiry = time.Now().Add(ttl)
	r.mu.Unlock()
	return parsed.AccessToken, nil
}

func (r *Registry) spotifyPlaySearch(ctx context.Context, query, kind string) map[string]any {
	return r.spotifyPlaySearchWithContext(ctx, query, kind, "", query)
}

// --- Telegram send ---

func (r *Registry) telegramEnabled() bool {
	return r.cfg.Telegram.Enabled && strings.TrimSpace(r.cfg.Telegram.BotToken) != "" && strings.TrimSpace(r.cfg.Telegram.ChatID) != ""
}

func (r *Registry) telegramSendHTML(ctx context.Context, htmlText string) error {
	return r.telegramSendHTMLWithMarkup(ctx, htmlText, nil)
}

func (r *Registry) telegramSendHTMLWithMarkup(ctx context.Context, htmlText string, replyMarkup any) error {
	t := strings.TrimSpace(htmlText)
	if t == "" {
		return fmt.Errorf("пустой текст сообщения")
	}
	bodyMap := map[string]any{
		"chat_id":                  r.cfg.Telegram.ChatID,
		"text":                     t,
		"parse_mode":               "HTML",
		"disable_web_page_preview": true,
	}
	if replyMarkup != nil {
		bodyMap["reply_markup"] = replyMarkup
	}
	payload, _ := json.Marshal(bodyMap)
	endpoint := "https://api.telegram.org/bot" + r.cfg.Telegram.BotToken + "/sendMessage"
	resp, err := r.doVPNRequest(ctx, 10*time.Second, func() (*http.Request, error) {
		req, err := http.NewRequestWithContext(ctx, http.MethodPost, endpoint, bytes.NewReader(payload))
		if err != nil {
			return nil, err
		}
		req.Header.Set("Content-Type", "application/json")
		return req, nil
	})
	if err != nil {
		return fmt.Errorf("ошибка отправки в Telegram: %w", err)
	}
	defer resp.Body.Close()
	if resp.StatusCode != 200 {
		body, _ := io.ReadAll(io.LimitReader(resp.Body, 512))
		return fmt.Errorf("Telegram HTTP %d: %s", resp.StatusCode, strings.TrimSpace(string(body)))
	}
	return nil
}

func (r *Registry) telegramSend(ctx context.Context, text string) map[string]any {
	t := strings.TrimSpace(text)
	if t == "" {
		return map[string]any{"ok": false, "error": "пустой текст сообщения"}
	}
	payload, _ := json.Marshal(map[string]any{
		"chat_id":                  r.cfg.Telegram.ChatID,
		"text":                     t,
		"disable_web_page_preview": true,
	})
	endpoint := "https://api.telegram.org/bot" + r.cfg.Telegram.BotToken + "/sendMessage"
	resp, err := r.doVPNRequest(ctx, 8*time.Second, func() (*http.Request, error) {
		req, err := http.NewRequestWithContext(ctx, http.MethodPost, endpoint, bytes.NewReader(payload))
		if err != nil {
			return nil, err
		}
		req.Header.Set("Content-Type", "application/json")
		return req, nil
	})
	if err != nil {
		return map[string]any{"ok": false, "error": "ошибка отправки в Telegram: " + err.Error()}
	}
	defer resp.Body.Close()
	if resp.StatusCode != 200 {
		return map[string]any{"ok": false, "error": fmt.Sprintf("Telegram HTTP %d", resp.StatusCode)}
	}
	return map[string]any{"ok": true, "outcome": "confirmed"}
}

func (r *Registry) doGET(ctx context.Context, targetURL string, timeout time.Duration, viaVPN bool) ([]byte, error) {
	return r.doGETWithLimit(ctx, targetURL, timeout, viaVPN, 512*1024)
}

func (r *Registry) doGETWithLimit(ctx context.Context, targetURL string, timeout time.Duration, viaVPN bool, maxBytes int64) ([]byte, error) {
	if maxBytes <= 0 {
		maxBytes = 512 * 1024
	}
	run := func(client *http.Client) ([]byte, error) {
		req, err := http.NewRequestWithContext(ctx, http.MethodGet, targetURL, nil)
		if err != nil {
			return nil, err
		}
		req.Header.Set("User-Agent", "StationZhora/2.0")
		resp, err := client.Do(req)
		if err != nil {
			return nil, err
		}
		defer resp.Body.Close()
		if resp.StatusCode >= 400 {
			return nil, fmt.Errorf("HTTP %d", resp.StatusCode)
		}
		return io.ReadAll(io.LimitReader(resp.Body, maxBytes))
	}
	if viaVPN {
		resp, err := r.doVPNRequest(ctx, timeout, func() (*http.Request, error) {
			req, err := http.NewRequestWithContext(ctx, http.MethodGet, targetURL, nil)
			if err != nil {
				return nil, err
			}
			req.Header.Set("User-Agent", "StationZhora/2.0")
			return req, nil
		})
		if err != nil {
			return nil, err
		}
		defer resp.Body.Close()
		if resp.StatusCode >= 400 {
			return nil, fmt.Errorf("HTTP %d", resp.StatusCode)
		}
		return io.ReadAll(io.LimitReader(resp.Body, maxBytes))
	}
	b, err := run(r.directClient(timeout))
	if err == nil {
		return b, nil
	}
	return run(r.vpnClient(timeout))
}

func containsAny(s string, subs ...string) bool {
	for _, sub := range subs {
		if strings.Contains(s, sub) {
			return true
		}
	}
	return false
}

func strArg(m map[string]any, key string) string {
	if v, ok := m[key].(string); ok {
		return v
	}
	return ""
}

func intArg(m map[string]any, key string, fallback int) int {
	if v, ok := m[key].(float64); ok {
		return int(v)
	}
	return fallback
}

func firstNonEmpty(a, b string) string {
	if strings.TrimSpace(a) != "" {
		return a
	}
	return b
}

// --- Tool schemas ---

func weatherTool() ToolDef {
	return ToolDef{
		Type: "function",
		Function: ToolFunction{
			Name:        "get_weather",
			Description: "Узнать текущую погоду и прогноз на сегодня для города.",
			Parameters: map[string]any{
				"type": "object",
				"properties": map[string]any{
					"city": map[string]any{"type": "string", "description": "Название города (можно оставить пустым)"},
				},
			},
		},
	}
}

func currencyTool() ToolDef {
	return ToolDef{
		Type: "function",
		Function: ToolFunction{
			Name:        "get_currency_rates",
			Description: "Получить актуальные курсы USD, EUR и CNY от ЦБ РФ.",
			Parameters:  map[string]any{"type": "object", "properties": map[string]any{}},
		},
	}
}

func newsTool() ToolDef {
	return ToolDef{
		Type: "function",
		Function: ToolFunction{
			Name:        "get_news",
			Description: "Получить свежие новости (по теме/городу или главные новости России) со ссылками.",
			Parameters: map[string]any{
				"type": "object",
				"properties": map[string]any{
					"topic": map[string]any{"type": "string", "description": "Тема или город (можно оставить пустым для главных новостей)"},
				},
			},
		},
	}
}

func webSearchTool() ToolDef {
	return ToolDef{
		Type: "function",
		Function: ToolFunction{
			Name:        "web_search",
			Description: "Найти свежую информацию и реальные ссылки в интернете.",
			Parameters: map[string]any{
				"type": "object",
				"properties": map[string]any{
					"query": map[string]any{"type": "string", "description": "Поисковый запрос"},
				},
				"required": []string{"query"},
			},
		},
	}
}

func notesTool() ToolDef {
	return ToolDef{
		Type: "function",
		Function: ToolFunction{
			Name:        "notes_manage",
			Description: "Управление локальными заметками и списком покупок.",
			Parameters: map[string]any{
				"type": "object",
				"properties": map[string]any{
					"action": map[string]any{"type": "string", "enum": []string{"add", "list", "delete", "clear"}},
					"text":   map[string]any{"type": "string"},
					"index":  map[string]any{"type": "integer"},
				},
				"required": []string{"action"},
			},
		},
	}
}

func remindersTool() ToolDef {
	return ToolDef{
		Type: "function",
		Function: ToolFunction{
			Name:        "reminders_manage",
			Description: "Создать, посмотреть, изменить/перенести или удалить напоминание (хранится на колонке 24/7, приходит в Telegram и озвучивается голосом). НЕ выдумывай время, если пользователь его не назвал — уточни день и время.",
			Parameters: map[string]any{
				"type": "object",
				"properties": map[string]any{
					"action":        map[string]any{"type": "string", "enum": []string{"add", "list", "update", "delete", "clear"}},
					"text":          map[string]any{"type": "string", "description": "Текст напоминания"},
					"at":            map[string]any{"type": "string", "description": "Точная дата и время события/напоминания в часовом поясе пользователя: YYYY-MM-DD HH:MM (или HH:MM)"},
					"in_minutes":    map[string]any{"type": "integer", "description": "Для относительных таймеров вроде «через 15 минут» (без отступа заранее)"},
					"lead_minutes":  map[string]any{"type": "integer", "description": "За сколько минут до начала события напомнить (например 60 для «за час», 0 для «ровно вовремя»). По умолчанию применяется системный отступ (обычно 30 мин)."},
					"is_exact_time": map[string]any{"type": "boolean", "description": "true — если пользователь просил напомнить ровно в указанное время («напомни ровно в 16:00»), false — если это событие с началом («завтра в 16:00 ехать на каток»)."},
					"id":            map[string]any{"type": "string", "description": "ID напоминания для update/delete"},
					"match":         map[string]any{"type": "string", "description": "Ключевое слово из текста напоминания для поиска при update/delete (например «каток»)"},
				},
				"required": []string{"action"},
			},
		},
	}
}

func EnsureSpotifyControl(selected []ToolDef) []ToolDef {
	for _, t := range selected {
		if t.Function.Name == "spotify_control" {
			return selected
		}
	}
	return append(selected, spotifyControlTool())
}

// EnsureFullMusicTools adds all configured music tools to selected without duplicates.
func EnsureFullMusicTools(selected []ToolDef, r *Registry) []ToolDef {
	seen := make(map[string]bool, len(selected))
	for _, t := range selected {
		seen[t.Function.Name] = true
	}
	add := func(td ToolDef) {
		if !seen[td.Function.Name] {
			seen[td.Function.Name] = true
			selected = append(selected, td)
		}
	}
	add(spotifyControlTool())
	add(spotifyNowPlayingTool())
	add(spotifyPlayMixTool())
	if r != nil && (r.UseYandexMusic() || (r.cfg.Spotify.ClientID != "" && r.cfg.Spotify.ClientSecret != "")) {
		add(spotifySearchPlayTool())
		add(spotifyFindByLyricsTool())
	}
	return selected
}

func spotifyControlTool() ToolDef {
	return ToolDef{
		Type: "function",
		Function: ToolFunction{
			Name:        "spotify_control",
			Description: "Управление воспроизведением Spotify (play/pause/next/prev/restart — начать текущий трек с начала, cancel — отменить текущий фоновый поиск или подборку, не останавливая музыку). Вызывай next/prev только при реальной просьбе переключить трек (НЕ на «ну ладно, пойдёт» или «пусть играет»).",
			Parameters: map[string]any{
				"type": "object",
				"properties": map[string]any{
					"action": map[string]any{"type": "string", "enum": []string{"play", "pause", "resume", "next", "prev", "restart", "cancel"}},
				},
				"required": []string{"action"},
			},
		},
	}
}

func spotifyNowPlayingTool() ToolDef {
	return ToolDef{
		Type: "function",
		Function: ToolFunction{
			Name:        "spotify_now_playing",
			Description: "Узнать, какой трек сейчас играет в Spotify.",
			Parameters:  map[string]any{"type": "object", "properties": map[string]any{}},
		},
	}
}

func spotifySearchPlayTool() ToolDef {
	return ToolDef{
		Type: "function",
		Function: ToolFunction{
			Name:        "spotify_play_search",
			Description: "Найти и включить ОДИН конкретный трек, исполнителя, альбом или явно названный плейлист в Spotify. " +
				"Для запросов конкретного артиста или группы («включи Ассаи», «песни группы Krec», «другие песни Krec», «грустные песни Ассаи») ВСЕГДА вызывай spotify_play_search с kind=\"artist\" и именем артиста в query (НЕ kind=\"track\" и НЕ spotify_play_mix). " +
				"НЕ используй для жанров, эпох, подборок, праздников и тем без конкретного исполнителя (например «советские новогодние песни», «не детские песни», «русский рок») — для них вызывай spotify_play_mix. Для поиска по словам/напеву вызывай spotify_find_by_lyrics.",
			Parameters: map[string]any{
				"type": "object",
				"properties": map[string]any{
					"query": map[string]any{"type": "string"},
					"kind":  map[string]any{"type": "string", "enum": []string{"track", "artist", "album", "playlist"}},
					"sort":  map[string]any{"type": "string", "enum": []string{"relevance", "newest"}, "description": "newest — для запросов «новые песни / последние треки артиста»"},
				},
				"required": []string{"query"},
			},
		},
	}
}

func telegramSendTool() ToolDef {
	return ToolDef{
		Type: "function",
		Function: ToolFunction{
			Name:        "telegram_send",
			Description: "Отправить текстовое сообщение пользователю в Telegram (можно включать реальные ссылки из результатов поиска, новостей или календаря).",
			Parameters: map[string]any{
				"type": "object",
				"properties": map[string]any{
					"text": map[string]any{"type": "string"},
				},
				"required": []string{"text"},
			},
		},
	}
}
