package tools

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"regexp"
	"sort"
	"strconv"
	"strings"
	"time"

	"github.com/alexukenov/zhora_assistant/standalone/internal/config"
)

// --- 1. Yandex Tracker (read-only) ---

func (r *Registry) trackerEnabled() bool {
	tr := r.cfg.Tracker
	return tr.Enabled && strings.TrimSpace(tr.OAuthToken) != "" && strings.TrimSpace(tr.OrgID) != ""
}

func (r *Registry) trackerRequest(ctx context.Context, method, path string, body any) ([]byte, error) {
	tr := r.cfg.Tracker
	endpoint := "https://api.tracker.yandex.net/v3" + path
	orgHeader := "X-Org-ID"
	if strings.EqualFold(strings.TrimSpace(tr.OrgType), "cloud") {
		orgHeader = "X-Cloud-Org-ID"
	}
	run := func(client *http.Client) ([]byte, error) {
		var rd io.Reader
		if body != nil {
			b, _ := json.Marshal(body)
			rd = bytes.NewReader(b)
		}
		req, err := http.NewRequestWithContext(ctx, method, endpoint, rd)
		if err != nil {
			return nil, err
		}
		req.Header.Set("Authorization", "OAuth "+strings.TrimSpace(tr.OAuthToken))
		req.Header.Set(orgHeader, strings.TrimSpace(tr.OrgID))
		req.Header.Set("Accept-Language", "ru")
		if body != nil {
			req.Header.Set("Content-Type", "application/json")
		}
		resp, err := client.Do(req)
		if err != nil {
			return nil, err
		}
		defer resp.Body.Close()
		raw, _ := io.ReadAll(io.LimitReader(resp.Body, 512*1024))
		if resp.StatusCode >= 400 {
			return nil, fmt.Errorf("Tracker HTTP %d", resp.StatusCode)
		}
		return raw, nil
	}
	b, err := run(r.directClient(6 * time.Second))
	if err == nil {
		return b, nil
	}
	return run(r.vpnClient(8 * time.Second))
}

func (r *Registry) trackerMyTasks(ctx context.Context, statusFilter string) map[string]any {
	if !r.trackerEnabled() {
		return map[string]any{"ok": false, "error": "Яндекс Трекер не настроен"}
	}
	const ck = "tracker_mine"
	var raw []byte
	if v, ok := r.getCached(ck); ok {
		raw = []byte(v)
	} else {
		var err error
		raw, err = r.trackerRequest(ctx, http.MethodPost, "/issues/_search?perPage=50", map[string]any{
			"query": `Assignee: me() "Status Type": !"done" "Status Type": !"cancelled" "Sort by": Updated DESC`,
		})
		if err != nil {
			return map[string]any{"ok": false, "error": "ошибка Яндекс Трекера: " + err.Error()}
		}
		r.setCached(ck, string(raw), 45*time.Second)
	}

	var issues []struct {
		Key        string `json:"key"`
		Summary    string `json:"summary"`
		Deadline   string `json:"deadline"`
		Estimation string `json:"estimation"`
		Status     struct {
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
	}
	if err := json.Unmarshal(raw, &issues); err != nil {
		return map[string]any{"ok": false, "error": "ошибка разбора ответа Трекера"}
	}

	byStatus := map[string]int{}
	sf := strings.ToLower(strings.TrimSpace(statusFilter))
	type taskOut struct {
		Key        string `json:"key"`
		URL        string `json:"url"`
		Project    string `json:"project,omitempty"`
		Status     string `json:"status"`
		Summary    string `json:"summary"`
		Deadline   string `json:"deadline,omitempty"`
		Estimation string `json:"estimation,omitempty"`
	}
	var filtered []taskOut
	totalOpen := 0
	for _, it := range issues {
		if it.StatusType.Key == "done" || it.StatusType.Key == "cancelled" {
			continue
		}
		totalOpen++
		st := firstNonEmpty(it.Status.Display, "Без статуса")
		byStatus[st]++
		if sf == "" || strings.Contains(strings.ToLower(st), sf) {
			estFmt := ""
			if estMin := parseISODurationMin(it.Estimation); estMin > 0 {
				estFmt = fmtMinutes(estMin)
			}
			filtered = append(filtered, taskOut{
				Key:        it.Key,
				URL:        "https://tracker.yandex.ru/" + it.Key,
				Project:    it.Project.Primary.Display,
				Status:     st,
				Summary:    it.Summary,
				Deadline:   it.Deadline,
				Estimation: estFmt,
			})
		}
	}
	order := map[string]int{"в работе": 0, "требуется информация": 1, "тест внутренний": 2, "открыт": 3}
	sort.SliceStable(filtered, func(i, j int) bool {
		oi, ok1 := order[strings.ToLower(filtered[i].Status)]
		if !ok1 {
			oi = 9
		}
		oj, ok2 := order[strings.ToLower(filtered[j].Status)]
		if !ok2 {
			oj = 9
		}
		return oi < oj
	})
	if len(filtered) > 10 {
		filtered = filtered[:10]
	}
	var links []RecentLink
	for i := 0; i < len(filtered) && i < 6; i++ {
		links = append(links, RecentLink{Title: filtered[i].Key + " " + filtered[i].Summary, URL: filtered[i].URL, Source: "tracker"})
	}
	r.RememberLinks(links)
	return map[string]any{
		"ok":               true,
		"total_open_on_me": totalOpen,
		"counts_by_status": byStatus,
		"top_tasks":        filtered,
	}
}

var (
	fullIssueKeyRe = regexp.MustCompile(`(?i)\b([a-z][a-z0-9_]{1,20}-\d{1,7})\b`)
	numOnlyRe      = regexp.MustCompile(`(\d{1,7})`)
)

func (r *Registry) trackerIssueDetails(ctx context.Context, rawKey string) map[string]any {
	if !r.trackerEnabled() {
		return map[string]any{"ok": false, "error": "Яндекс Трекер не настроен"}
	}
	key := ""
	if m := fullIssueKeyRe.FindStringSubmatch(strings.ToUpper(rawKey)); len(m) > 1 {
		key = strings.ToUpper(m[1])
	} else if m := numOnlyRe.FindStringSubmatch(rawKey); len(m) > 1 && r.cfg.Tracker.DefaultQueue != "" {
		key = strings.ToUpper(r.cfg.Tracker.DefaultQueue) + "-" + m[1]
	}
	if key == "" {
		return map[string]any{"ok": false, "error": "не распознан ключ задачи: " + rawKey}
	}
	raw, err := r.trackerRequest(ctx, http.MethodGet, "/issues/"+url.PathEscape(key), nil)
	if err != nil {
		return map[string]any{"ok": false, "error": "не удалось получить " + key + ": " + err.Error()}
	}
	var it struct {
		Key         string `json:"key"`
		Summary     string `json:"summary"`
		Description string `json:"description"`
		Deadline    string `json:"deadline"`
		Status      struct {
			Display string `json:"display"`
		} `json:"status"`
		Priority struct {
			Display string `json:"display"`
		} `json:"priority"`
		Assignee struct {
			Display string `json:"display"`
		} `json:"assignee"`
	}
	_ = json.Unmarshal(raw, &it)
	desc := it.Description
	if len([]rune(desc)) > 400 {
		desc = string([]rune(desc)[:400]) + "…"
	}
	var comments []map[string]string
	if rawC, err := r.trackerRequest(ctx, http.MethodGet, "/issues/"+url.PathEscape(key)+"/comments", nil); err == nil {
		var cs []struct {
			Text      string `json:"text"`
			CreatedBy struct {
				Display string `json:"display"`
			} `json:"createdBy"`
		}
		if json.Unmarshal(rawC, &cs) == nil {
			start := len(cs) - 2
			if start < 0 {
				start = 0
			}
			for _, c := range cs[start:] {
				txt := c.Text
				if len([]rune(txt)) > 200 {
					txt = string([]rune(txt)[:200]) + "…"
				}
				comments = append(comments, map[string]string{"author": c.CreatedBy.Display, "text": txt})
			}
		}
	}
	return map[string]any{
		"ok":            true,
		"key":           it.Key,
		"summary":       it.Summary,
		"status":        it.Status.Display,
		"priority":      it.Priority.Display,
		"assignee":      it.Assignee.Display,
		"deadline":      it.Deadline,
		"description":   desc,
		"last_comments": comments,
	}
}

func (r *Registry) trackerSearch(ctx context.Context, queryText string) map[string]any {
	q := strings.TrimSpace(queryText)
	if q == "" {
		return r.trackerMyTasks(ctx, "")
	}
	searchQ := q
	if !strings.Contains(q, ":") {
		searchQ = fmt.Sprintf(`"%s"`, strings.ReplaceAll(q, `"`, ""))
		if r.cfg.Tracker.DefaultQueue != "" {
			searchQ = fmt.Sprintf(`Queue: %s %s`, r.cfg.Tracker.DefaultQueue, searchQ)
		}
	}
	raw, err := r.trackerRequest(ctx, http.MethodPost, "/issues/_search?perPage=10", map[string]any{"query": searchQ})
	if err != nil {
		return map[string]any{"ok": false, "error": "ошибка поиска в Трекере: " + err.Error()}
	}
	var issues []struct {
		Key     string `json:"key"`
		Summary string `json:"summary"`
		Status  struct {
			Display string `json:"display"`
		} `json:"status"`
	}
	_ = json.Unmarshal(raw, &issues)
	var out []map[string]string
	for _, it := range issues {
		out = append(out, map[string]string{"key": it.Key, "status": it.Status.Display, "summary": it.Summary})
	}
	return map[string]any{"ok": true, "results": out, "count": len(out)}
}

// --- 2. GitLab (read-only REST API v4) ---

func (r *Registry) gitlabEnabled() bool {
	gl := r.cfg.GitLab
	return gl.Enabled && strings.TrimSpace(gl.Host) != "" && strings.TrimSpace(gl.Token) != ""
}

func (r *Registry) gitlabHost() string {
	h := strings.TrimSpace(r.cfg.GitLab.Host)
	h = strings.TrimPrefix(strings.TrimPrefix(h, "https://"), "http://")
	return strings.TrimRight(h, "/")
}

func (r *Registry) gitlabGET(ctx context.Context, endpoint string, ttl time.Duration) ([]byte, error) {
	ck := "gl:" + endpoint
	if ttl > 0 {
		if v, ok := r.getCached(ck); ok {
			return []byte(v), nil
		}
	}
	u := "https://" + r.gitlabHost() + "/api/v4/" + strings.TrimLeft(endpoint, "/")
	run := func(client *http.Client) ([]byte, error) {
		req, err := http.NewRequestWithContext(ctx, http.MethodGet, u, nil)
		if err != nil {
			return nil, err
		}
		req.Header.Set("PRIVATE-TOKEN", strings.TrimSpace(r.cfg.GitLab.Token))
		req.Header.Set("User-Agent", "StationZhoraGitLab/2.0")
		resp, err := client.Do(req)
		if err != nil {
			return nil, err
		}
		defer resp.Body.Close()
		raw, _ := io.ReadAll(io.LimitReader(resp.Body, 512*1024))
		if resp.StatusCode >= 400 {
			return nil, fmt.Errorf("GitLab HTTP %d", resp.StatusCode)
		}
		return raw, nil
	}
	b, err := run(r.directClient(6 * time.Second))
	if err != nil {
		b, err = run(r.vpnClient(8 * time.Second))
		if err != nil {
			return nil, err
		}
	}
	if ttl > 0 {
		r.setCached(ck, string(b), ttl)
	}
	return b, nil
}

type glProj struct {
	ID      int
	Name    string
	Path    string
	Aliases []string
}

func (r *Registry) gitlabProjects(ctx context.Context) []glProj {
	var out []glProj
	for _, p := range r.cfg.GitLab.Projects {
		if p.ID <= 0 || strings.TrimSpace(p.Path) == "" {
			continue
		}
		out = append(out, glProj{ID: p.ID, Name: firstNonEmpty(p.Name, p.Path), Path: p.Path, Aliases: p.Aliases})
	}
	if len(out) > 0 {
		return out
	}
	raw, err := r.gitlabGET(ctx, "projects?membership=true&simple=true&per_page=15&order_by=last_activity_at", 120*time.Second)
	if err != nil {
		return nil
	}
	var list []struct {
		ID                int    `json:"id"`
		Name              string `json:"name"`
		Path              string `json:"path"`
		PathWithNamespace string `json:"path_with_namespace"`
	}
	if json.Unmarshal(raw, &list) == nil {
		for _, p := range list {
			out = append(out, glProj{ID: p.ID, Name: firstNonEmpty(p.Name, p.PathWithNamespace), Path: p.PathWithNamespace, Aliases: []string{p.Name, p.Path}})
		}
	}
	return out
}

func (r *Registry) resolveGitLabProject(ctx context.Context, query string) (glProj, bool) {
	projs := r.gitlabProjects(ctx)
	if len(projs) == 0 {
		return glProj{}, false
	}
	q := strings.ToLower(strings.TrimSpace(query))
	if q == "" {
		return projs[0], true
	}
	for _, p := range projs {
		if strings.Contains(strings.ToLower(p.Name), q) || strings.Contains(strings.ToLower(p.Path), q) {
			return p, true
		}
		for _, a := range p.Aliases {
			if strings.Contains(strings.ToLower(a), q) {
				return p, true
			}
		}
	}
	return projs[0], true
}

func (r *Registry) gitlabPipelines(ctx context.Context, project string, limit int) map[string]any {
	if !r.gitlabEnabled() {
		return map[string]any{"ok": false, "error": "GitLab не настроен"}
	}
	if limit <= 0 || limit > 10 {
		limit = 5
	}
	p, ok := r.resolveGitLabProject(ctx, project)
	if !ok {
		return map[string]any{"ok": false, "error": "не найдено проектов в GitLab"}
	}
	raw, err := r.gitlabGET(ctx, fmt.Sprintf("projects/%d/pipelines?per_page=%d", p.ID, limit), 25*time.Second)
	if err != nil {
		return map[string]any{"ok": false, "error": err.Error()}
	}
	var items []struct {
		ID     int    `json:"id"`
		Status string `json:"status"`
		Ref    string `json:"ref"`
		WebURL string `json:"web_url"`
	}
	_ = json.Unmarshal(raw, &items)
	return map[string]any{"ok": true, "project": p.Name, "pipelines": items}
}

func (r *Registry) gitlabMergeRequests(ctx context.Context, project, state string, limit int) map[string]any {
	if !r.gitlabEnabled() {
		return map[string]any{"ok": false, "error": "GitLab не настроен"}
	}
	if limit <= 0 || limit > 10 {
		limit = 8
	}
	st := strings.ToLower(strings.TrimSpace(state))
	switch st {
	case "opened", "closed", "merged", "all":
	default:
		st = "opened"
	}
	p, ok := r.resolveGitLabProject(ctx, project)
	if !ok {
		return map[string]any{"ok": false, "error": "не найдено проектов в GitLab"}
	}
	raw, err := r.gitlabGET(ctx, fmt.Sprintf("projects/%d/merge_requests?state=%s&per_page=%d", p.ID, st, limit), 25*time.Second)
	if err != nil {
		return map[string]any{"ok": false, "error": err.Error()}
	}
	var mrs []struct {
		IID          int    `json:"iid"`
		Title        string `json:"title"`
		State        string `json:"state"`
		SourceBranch string `json:"source_branch"`
		TargetBranch string `json:"target_branch"`
		WebURL       string `json:"web_url"`
	}
	_ = json.Unmarshal(raw, &mrs)
	return map[string]any{"ok": true, "project": p.Name, "merge_requests": mrs}
}

func (r *Registry) gitlabProjectOverview(ctx context.Context, project string) map[string]any {
	pipes := r.gitlabPipelines(ctx, project, 3)
	mrs := r.gitlabMergeRequests(ctx, project, "opened", 5)
	return map[string]any{"ok": true, "pipelines": pipes, "merge_requests": mrs}
}

// --- 3. ICS Calendar (pure-Go RFC 5545 reader) ---

func normalizeICSURL(raw string) string {
	s := strings.TrimSpace(raw)
	if len(s) >= 9 && strings.EqualFold(s[:9], "webcal://") {
		s = "https://" + s[9:]
	}
	return s
}

func inferCalendarName(rawURL string) string {
	norm := normalizeICSURL(rawURL)
	u, err := url.Parse(norm)
	host := ""
	if err == nil {
		host = strings.ToLower(u.Hostname())
	}
	switch {
	case strings.Contains(host, "google."):
		return "Google"
	case strings.Contains(host, "yandex."):
		return "Яндекс"
	case strings.Contains(host, "icloud.com") || strings.Contains(host, "apple.com"):
		return "Apple iCloud"
	case strings.Contains(host, "outlook.") || strings.Contains(host, "office365.") || strings.Contains(host, "live.com"):
		return "Outlook"
	case strings.Contains(host, "mail.ru"):
		return "Mail.ru"
	default:
		return "Календарь"
	}
}

func (r *Registry) calendarFeeds() []config.CalendarFeed {
	var feeds []config.CalendarFeed
	seen := map[string]bool{}
	for _, f := range r.cfg.Calendar.ICSURLs {
		u := normalizeICSURL(f.URL)
		if u == "" || seen[u] {
			continue
		}
		seen[u] = true
		name := strings.TrimSpace(f.Name)
		if name == "" {
			name = inferCalendarName(u)
		}
		feeds = append(feeds, config.CalendarFeed{Name: name, URL: u})
	}
	if len(feeds) == 0 {
		if u := normalizeICSURL(r.cfg.Calendar.ICSURL); u != "" {
			feeds = append(feeds, config.CalendarFeed{Name: inferCalendarName(u), URL: u})
		}
	}
	return feeds
}

func (r *Registry) calendarEnabled() bool {
	return r.cfg.Calendar.Enabled && len(r.calendarFeeds()) > 0
}

type icsEvent struct {
	Summary     string
	Start       time.Time
	End         time.Time
	AllDay      bool
	MeetingLink string
	Calendar    string
}

var (
	meetingURLRe = regexp.MustCompile(`(?i)https?://(?:[\w.-]*telemost\.[\w.-]*yandex\.[a-z]+|meet\.google\.com|[\w.-]*zoom\.us|[\w.-]*ktalk\.ru|teams\.microsoft\.com|meet\.jit\.si|jazz\.sber\.ru|salutejazz\.ru|[\w.-]*mts-link\.ru|[\w.-]*trueconf\.[a-z]+|[\w.-]*webinar\.ru)/[^\s<>"')]+`)
	anyURLRe     = regexp.MustCompile(`(?i)https?://[^\s<>"')]+`)
)

func unfoldICS(raw string) []string {
	raw = strings.ReplaceAll(raw, "\r\n", "\n")
	raw = strings.ReplaceAll(raw, "\r", "\n")
	rawLines := strings.Split(raw, "\n")
	var out []string
	for _, ln := range rawLines {
		if (strings.HasPrefix(ln, " ") || strings.HasPrefix(ln, "\t")) && len(out) > 0 {
			out[len(out)-1] += ln[1:]
		} else {
			out = append(out, ln)
		}
	}
	return out
}

func parseICSDateTime(params, value string, defaultLoc *time.Location) (time.Time, bool, error) {
	v := strings.TrimSpace(value)
	if len(v) == 8 && !strings.Contains(v, "T") {
		t, err := time.ParseInLocation("20060102", v, defaultLoc)
		return t, true, err
	}
	if strings.HasSuffix(v, "Z") {
		t, err := time.Parse("20060102T150405Z", v)
		return t.In(defaultLoc), false, err
	}
	loc := defaultLoc
	for _, p := range strings.Split(params, ";") {
		if strings.HasPrefix(strings.ToUpper(p), "TZID=") {
			tzName := strings.TrimPrefix(p, p[:5])
			if l, err := time.LoadLocation(tzName); err == nil {
				loc = l
			}
		}
	}
	t, err := time.ParseInLocation("20060102T150405", v, loc)
	return t, false, err
}

func unescapeICSText(s string) string {
	s = strings.ReplaceAll(s, `\n`, " ")
	s = strings.ReplaceAll(s, `\N`, " ")
	s = strings.ReplaceAll(s, `\,`, ",")
	s = strings.ReplaceAll(s, `\;`, ";")
	s = strings.ReplaceAll(s, `\\`, `\`)
	return strings.TrimSpace(wsRe.ReplaceAllString(s, " "))
}

var icsWeekdayMap = map[string]time.Weekday{
	"SU": time.Sunday,
	"MO": time.Monday,
	"TU": time.Tuesday,
	"WE": time.Wednesday,
	"TH": time.Thursday,
	"FR": time.Friday,
	"SA": time.Saturday,
}

var icsWeekdayShort = map[time.Weekday]string{
	time.Sunday:    "вс",
	time.Monday:    "пн",
	time.Tuesday:   "вт",
	time.Wednesday: "ср",
	time.Thursday:  "чт",
	time.Friday:    "пт",
	time.Saturday:  "сб",
}

func parseICSEventsBetween(rawICS string, winStart, winEnd time.Time, loc *time.Location, userEmailHint string) []icsEvent {
	hint := strings.ToLower(strings.TrimSpace(userEmailHint))
	lines := unfoldICS(rawICS)

	type rawEv struct {
		uid       string
		hasRecID  bool
		recID     time.Time
		recAllDay bool
		summary   string
		dtStart   time.Time
		dtEnd     time.Time
		hasStart  bool
		allDay    bool
		status    string
		declined  bool
		rrule     string
		exdates   map[string]bool
		desc      string
		location  string
		url       string
		conf      string
	}
	var cur *rawEv
	var rawEvents []*rawEv
	overridden := map[string]map[string]bool{}
	markOverride := func(uid string, t time.Time, allDay bool) {
		if uid == "" {
			return
		}
		if overridden[uid] == nil {
			overridden[uid] = map[string]bool{}
		}
		overridden[uid][t.UTC().Format("20060102T150405")] = true
		if allDay {
			overridden[uid][t.Format("20060102")] = true
		}
	}

	for _, ln := range lines {
		up := strings.ToUpper(ln)
		if up == "BEGIN:VEVENT" {
			cur = &rawEv{exdates: map[string]bool{}}
			continue
		}
		if up == "END:VEVENT" {
			if cur != nil {
				if cur.hasRecID {
					markOverride(cur.uid, cur.recID, cur.recAllDay)
				}
				if cur.hasStart && strings.ToUpper(cur.status) != "CANCELLED" && !cur.declined {
					rawEvents = append(rawEvents, cur)
				}
			}
			cur = nil
			continue
		}
		if cur == nil {
			continue
		}
		colon := strings.IndexByte(ln, ':')
		if colon <= 0 {
			continue
		}
		left := ln[:colon]
		val := ln[colon+1:]
		name := left
		params := ""
		if semi := strings.IndexByte(left, ';'); semi >= 0 {
			name = left[:semi]
			params = left[semi+1:]
		}
		switch strings.ToUpper(name) {
		case "UID":
			cur.uid = strings.TrimSpace(val)
		case "RECURRENCE-ID":
			if t, ad, err := parseICSDateTime(params, val, loc); err == nil {
				cur.recID = t
				cur.recAllDay = ad
				cur.hasRecID = true
			}
		case "SUMMARY":
			cur.summary = unescapeICSText(val)
		case "STATUS":
			cur.status = strings.TrimSpace(val)
		case "DESCRIPTION":
			cur.desc = unescapeICSText(val)
		case "LOCATION":
			cur.location = unescapeICSText(val)
		case "URL":
			cur.url = strings.TrimSpace(val)
		case "CONFERENCE":
			cur.conf = strings.TrimSpace(val)
		case "RRULE":
			cur.rrule = strings.TrimSpace(val)
		case "DTSTART":
			if t, ad, err := parseICSDateTime(params, val, loc); err == nil {
				cur.dtStart = t
				cur.allDay = ad
				cur.hasStart = true
			}
		case "DTEND":
			if t, _, err := parseICSDateTime(params, val, loc); err == nil {
				cur.dtEnd = t
			}
		case "EXDATE":
			for _, part := range strings.Split(val, ",") {
				if t, _, err := parseICSDateTime(params, part, loc); err == nil {
					cur.exdates[t.UTC().Format("20060102T150405")] = true
					cur.exdates[t.Format("20060102")] = true
				}
			}
		case "ATTENDEE":
			if hint != "" && strings.Contains(strings.ToLower(val), hint) && strings.Contains(strings.ToUpper(params), "PARTSTAT=DECLINED") {
				cur.declined = true
			}
		}
	}

	var out []icsEvent
	seen := map[string]bool{}
	emit := func(ev *rawEv, start time.Time) {
		dur := time.Hour
		if !ev.dtEnd.IsZero() && ev.dtEnd.After(ev.dtStart) {
			dur = ev.dtEnd.Sub(ev.dtStart)
		} else if ev.allDay {
			dur = 24 * time.Hour
		}
		end := start.Add(dur)
		if end.Before(winStart) || start.After(winEnd) {
			return
		}
		if ev.exdates[start.UTC().Format("20060102T150405")] || (ev.allDay && ev.exdates[start.Format("20060102")]) {
			return
		}
		if ev.rrule != "" && !ev.hasRecID && ev.uid != "" {
			if ov := overridden[ev.uid]; ov != nil {
				if ov[start.UTC().Format("20060102T150405")] || (ev.allDay && ov[start.Format("20060102")]) {
					return
				}
			}
		}
		key := ev.summary + "|" + start.Format(time.RFC3339)
		if seen[key] {
			return
		}
		seen[key] = true
		link := ""
		if strings.HasPrefix(strings.ToLower(ev.conf), "http") {
			link = strings.TrimRight(ev.conf, ".,;)")
		} else if m := meetingURLRe.FindString(ev.desc + " " + ev.location + " " + ev.url); m != "" {
			link = strings.TrimRight(m, ".,;)")
		} else if m := anyURLRe.FindString(ev.location); m != "" {
			link = strings.TrimRight(m, ".,;)")
		}
		out = append(out, icsEvent{
			Summary:     firstNonEmpty(ev.summary, "Без названия"),
			Start:       start.In(loc),
			End:         end.In(loc),
			AllDay:      ev.allDay,
			MeetingLink: link,
		})
	}

	for _, ev := range rawEvents {
		if ev.rrule == "" || ev.hasRecID {
			emit(ev, ev.dtStart)
			continue
		}
		expandRRULE(ev.rrule, ev.dtStart, winStart, winEnd, loc, func(occ time.Time) {
			emit(ev, occ)
		})
	}
	sort.Slice(out, func(i, j int) bool { return out[i].Start.Before(out[j].Start) })
	return out
}

func expandRRULE(rrule string, dtStart, winStart, winEnd time.Time, loc *time.Location, fn func(time.Time)) {
	parts := map[string]string{}
	for _, kv := range strings.Split(rrule, ";") {
		if k, v, ok := strings.Cut(kv, "="); ok {
			parts[strings.ToUpper(strings.TrimSpace(k))] = strings.TrimSpace(v)
		}
	}
	freq := strings.ToUpper(parts["FREQ"])
	interval := 1
	if n, err := strconv.Atoi(parts["INTERVAL"]); err == nil && n > 0 {
		interval = n
	}
	maxCount := 0
	if n, err := strconv.Atoi(parts["COUNT"]); err == nil && n > 0 {
		maxCount = n
	}
	until := winEnd
	if uRaw := parts["UNTIL"]; uRaw != "" {
		if ut, _, err := parseICSDateTime("", uRaw, loc); err == nil && ut.Before(until) {
			until = ut
		}
	}
	if until.Before(winStart) {
		return
	}

	totalSteps := 0
	emittedInWin := 0
	const maxTotalSteps = 4000
	const maxInWin = 400
	padStart := winStart.AddDate(0, 0, -2)

	emit := func(t time.Time) bool {
		if t.After(until) || t.After(winEnd) {
			return false
		}
		totalSteps++
		if maxCount > 0 && totalSteps > maxCount {
			return false
		}
		if totalSteps > maxTotalSteps || emittedInWin >= maxInWin {
			return false
		}
		if !t.Before(padStart) {
			emittedInWin++
			fn(t)
		}
		return true
	}

	switch freq {
	case "DAILY":
		cur := dtStart
		if maxCount == 0 && cur.Before(padStart) {
			days := int(padStart.Sub(cur).Hours() / 24)
			if days > 0 {
				steps := days / interval
				cur = cur.AddDate(0, 0, steps*interval)
			}
		}
		for !cur.After(until) {
			if !emit(cur) {
				break
			}
			cur = cur.AddDate(0, 0, interval)
		}
	case "WEEKLY":
		var days []time.Weekday
		if bd := parts["BYDAY"]; bd != "" {
			for _, tok := range strings.Split(bd, ",") {
				tok = strings.ToUpper(strings.TrimSpace(tok))
				if wd, ok := icsWeekdayMap[tok]; ok {
					days = append(days, wd)
				}
			}
		}
		if len(days) == 0 {
			cur := dtStart
			stepDays := 7 * interval
			if maxCount == 0 && cur.Before(padStart) {
				daysDiff := int(padStart.Sub(cur).Hours() / 24)
				if daysDiff > 0 {
					steps := daysDiff / stepDays
					cur = cur.AddDate(0, 0, steps*stepDays)
				}
			}
			for !cur.After(until) {
				if !emit(cur) {
					break
				}
				cur = cur.AddDate(0, 0, stepDays)
			}
			return
		}
		// Start of dtStart's week (Monday-based)
		offset := (int(dtStart.Weekday()) + 6) % 7
		weekStart := time.Date(dtStart.Year(), dtStart.Month(), dtStart.Day()-offset, dtStart.Hour(), dtStart.Minute(), dtStart.Second(), 0, dtStart.Location())
		if maxCount == 0 && weekStart.Before(padStart) {
			weeksDiff := int(padStart.Sub(weekStart).Hours() / (24 * 7))
			if weeksDiff > 0 {
				steps := weeksDiff / interval
				weekStart = weekStart.AddDate(0, 0, steps*interval*7)
			}
		}
		for w := weekStart; !w.After(until); w = w.AddDate(0, 0, 7*interval) {
			for d := 0; d < 7; d++ {
				cand := w.AddDate(0, 0, d)
				if cand.Before(dtStart) {
					continue
				}
				match := false
				for _, wd := range days {
					if cand.Weekday() == wd {
						match = true
						break
					}
				}
				if match {
					if !emit(cand) {
						return
					}
				}
			}
		}
	case "MONTHLY":
		for m := 0; m < maxTotalSteps; m++ {
			cur := dtStart.AddDate(0, m*interval, 0)
			if cur.After(until) || !emit(cur) {
				break
			}
		}
	case "YEARLY":
		for y := 0; y < maxTotalSteps; y++ {
			cur := dtStart.AddDate(y*interval, 0, 0)
			if cur.After(until) || !emit(cur) {
				break
			}
		}
	default:
		emit(dtStart)
	}
}

func (r *Registry) fetchCalendarEvents(ctx context.Context, ws, we time.Time, loc *time.Location) ([]icsEvent, error) {
	feeds := r.calendarFeeds()
	if len(feeds) == 0 {
		return nil, fmt.Errorf("no calendar feeds configured")
	}
	var merged []icsEvent
	seen := map[string]int{}
	okCount := 0
	var lastErr error
	for _, f := range feeds {
		ck := fmt.Sprintf("ics_raw:%x", sha256.Sum256([]byte(f.URL)))
		var raw string
		if v, ok := r.getCached(ck); ok {
			raw = v
		} else {
			b, err := r.doGETWithLimit(ctx, f.URL, 10*time.Second, false, 4*1024*1024)
			if err != nil {
				lastErr = err
				continue
			}
			raw = string(b)
			r.setCached(ck, raw, 60*time.Second)
		}
		okCount++
		for _, ev := range parseICSEventsBetween(raw, ws, we, loc, r.cfg.Calendar.UserEmailHint) {
			ev.Calendar = f.Name
			key := strings.ToLower(strings.TrimSpace(ev.Summary)) + "|" + ev.Start.UTC().Format(time.RFC3339)
			if idx, exists := seen[key]; exists {
				if ev.MeetingLink != "" && merged[idx].MeetingLink == "" {
					merged[idx].MeetingLink = ev.MeetingLink
				}
				continue
			}
			seen[key] = len(merged)
			merged = append(merged, ev)
		}
	}
	if okCount == 0 && lastErr != nil {
		return nil, lastErr
	}
	sort.Slice(merged, func(i, j int) bool { return merged[i].Start.Before(merged[j].Start) })
	return merged, nil
}

func (r *Registry) calendarSchedule(ctx context.Context, scope string) map[string]any {
	if !r.calendarEnabled() {
		return map[string]any{"ok": false, "error": "Календарь не настроен"}
	}
	loc := time.UTC
	if l, err := time.LoadLocation(r.cfg.Assistant.Timezone); err == nil {
		loc = l
	}
	now := time.Now().In(loc)
	todayStart := time.Date(now.Year(), now.Month(), now.Day(), 0, 0, 0, 0, loc)
	sc := strings.ToLower(strings.TrimSpace(scope))
	var ws, we time.Time
	switch sc {
	case "today", "сегодня":
		ws, we = todayStart, todayStart.AddDate(0, 0, 1).Add(-time.Second)
	case "tomorrow", "завтра":
		ws, we = todayStart.AddDate(0, 0, 1), todayStart.AddDate(0, 0, 2).Add(-time.Second)
	case "two_weeks", "2 недели":
		ws, we = now.Add(-5*time.Minute), todayStart.AddDate(0, 0, 14)
	case "week", "неделя":
		ws, we = now.Add(-5*time.Minute), todayStart.AddDate(0, 0, 7)
	default:
		ws, we = now.Add(-5*time.Minute), todayStart.AddDate(0, 0, 7)
	}
	events, err := r.fetchCalendarEvents(ctx, ws, we, loc)
	if err != nil {
		return map[string]any{"ok": false, "error": "не удалось загрузить календарь: " + err.Error()}
	}
	if len(events) > 15 {
		events = events[:15]
	}
	var out []map[string]any
	var links []RecentLink
	multiCal := len(r.calendarFeeds()) > 1
	for _, ev := range events {
		wd := icsWeekdayShort[ev.Start.Weekday()]
		timeStr := fmt.Sprintf("%s %s", wd, ev.Start.Format("02.01 15:04"))
		if ev.AllDay {
			timeStr = fmt.Sprintf("%s %s (весь день)", wd, ev.Start.Format("02.01"))
		}
		item := map[string]any{"summary": ev.Summary, "start": timeStr}
		if multiCal && ev.Calendar != "" {
			item["calendar"] = ev.Calendar
		}
		if ev.MeetingLink != "" {
			item["link"] = ev.MeetingLink
			links = append(links, RecentLink{Title: ev.Summary, URL: ev.MeetingLink, Source: "calendar"})
		}
		out = append(out, item)
	}
	r.RememberLinks(links)
	return map[string]any{"ok": true, "scope": sc, "count": len(out), "events": out}
}

// --- Tool schemas for Tracker / GitLab / Calendar ---

func trackerMyTasksTool() ToolDef {
	return ToolDef{
		Type: "function",
		Function: ToolFunction{
			Name:        "tracker_my_tasks",
			Description: "Показать открытые задачи пользователя в Яндекс Трекере.",
			Parameters: map[string]any{
				"type": "object",
				"properties": map[string]any{
					"status_filter": map[string]any{"type": "string", "description": "Фильтр по статусу (например: в работе)"},
				},
			},
		},
	}
}

func trackerIssueDetailsTool() ToolDef {
	return ToolDef{
		Type: "function",
		Function: ToolFunction{
			Name:        "tracker_issue_details",
			Description: "Получить детали задачи и последние комментарии из Яндекс Трекера по ключу.",
			Parameters: map[string]any{
				"type": "object",
				"properties": map[string]any{
					"issue_key": map[string]any{"type": "string"},
				},
				"required": []string{"issue_key"},
			},
		},
	}
}

func trackerSearchTool() ToolDef {
	return ToolDef{
		Type: "function",
		Function: ToolFunction{
			Name:        "tracker_search",
			Description: "Поиск задач в Яндекс Трекере.",
			Parameters: map[string]any{
				"type": "object",
				"properties": map[string]any{
					"query": map[string]any{"type": "string"},
				},
				"required": []string{"query"},
			},
		},
	}
}

func gitlabPipelinesTool() ToolDef {
	return ToolDef{
		Type: "function",
		Function: ToolFunction{
			Name:        "gitlab_pipelines",
			Description: "Проверить последние пайплайны/сборки проекта в GitLab.",
			Parameters: map[string]any{
				"type": "object",
				"properties": map[string]any{
					"project": map[string]any{"type": "string"},
					"limit":   map[string]any{"type": "integer"},
				},
			},
		},
	}
}

func gitlabMergeRequestsTool() ToolDef {
	return ToolDef{
		Type: "function",
		Function: ToolFunction{
			Name:        "gitlab_merge_requests",
			Description: "Список merge requests проекта в GitLab.",
			Parameters: map[string]any{
				"type": "object",
				"properties": map[string]any{
					"project": map[string]any{"type": "string"},
					"state":   map[string]any{"type": "string", "enum": []string{"opened", "closed", "merged", "all"}},
					"limit":   map[string]any{"type": "integer"},
				},
			},
		},
	}
}

func gitlabOverviewTool() ToolDef {
	return ToolDef{
		Type: "function",
		Function: ToolFunction{
			Name:        "gitlab_project_overview",
			Description: "Сводка по проекту GitLab: последние пайплайны и открытые MR.",
			Parameters: map[string]any{
				"type": "object",
				"properties": map[string]any{
					"project": map[string]any{"type": "string"},
				},
			},
		},
	}
}

func calendarScheduleTool() ToolDef {
	return ToolDef{
		Type: "function",
		Function: ToolFunction{
			Name:        "calendar_schedule",
			Description: "Показать встречи и расписание из календаря (today, tomorrow, week, upcoming).",
			Parameters: map[string]any{
				"type": "object",
				"properties": map[string]any{
					"scope": map[string]any{"type": "string", "enum": []string{"upcoming", "today", "tomorrow", "week"}},
				},
			},
		},
	}
}
