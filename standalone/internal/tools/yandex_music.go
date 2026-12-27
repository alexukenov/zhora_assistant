package tools

import (
	"context"
	"crypto/rand"
	"crypto/tls"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io"
	"log"
	"net/http"
	"net/url"
	"regexp"
	"sort"
	"strconv"
	"strings"
	"time"

	"github.com/coder/websocket"
)

const (
	yandexHistoryFileName  = "yandex_history.json"
	yandexTasteDNAFileName = "taste_dna_yandex.json"
	yandexClientHeader     = "YandexMusicAndroid/24023621"
)

var (
	yandexTrackURIRe    = regexp.MustCompile(`^yandex:track:[0-9]+$`)
	spotifyOpTrackRe    = regexp.MustCompile(`(?i)\b(?:track|artist|album|genre):("([^"]+)"|(\S+))`)
	spotifyOpYearRe     = regexp.MustCompile(`(?i)\byear:\d{4}(?:-\d{4})?\b`)
)

func parseYandexURI(uri string) (kind, id string, ok bool) {
	u := strings.TrimSpace(uri)
	if !strings.HasPrefix(u, "yandex:") {
		return "", "", false
	}
	parts := strings.SplitN(u, ":", 3)
	if len(parts) != 3 {
		return "", "", false
	}
	k := strings.ToLower(strings.TrimSpace(parts[1]))
	id = strings.TrimSpace(parts[2])
	if id == "" {
		return "", "", false
	}
	switch k {
	case "track", "album", "artist", "playlist":
		return k, id, true
	default:
		return "", "", false
	}
}

func (r *Registry) yandexBaseURL() string {
	if r.yandexAPIBase != "" {
		return strings.TrimRight(r.yandexAPIBase, "/")
	}
	return "https://api.music.yandex.net"
}

func (r *Registry) quasarBaseURL() string {
	if r.quasarAPIBase != "" {
		return strings.TrimRight(r.quasarAPIBase, "/")
	}
	return "https://quasar.yandex.net"
}

func (r *Registry) glagolEndpoint() string {
	if r.glagolWSURL != "" {
		return r.glagolWSURL
	}
	if addr := strings.TrimSpace(r.cfg.YandexMusic.GlagolAddr); addr != "" {
		if strings.HasPrefix(addr, "ws://") || strings.HasPrefix(addr, "wss://") {
			return addr
		}
		return "wss://" + addr
	}
	return "wss://127.0.0.1:1961/"
}

func (r *Registry) yandexGetJSON(ctx context.Context, path string, out any) error {
	tok := strings.TrimSpace(r.cfg.YandexMusic.OAuthToken)
	if tok == "" {
		return fmt.Errorf("не выполнен вход в Яндекс Музыку")
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, r.yandexBaseURL()+path, nil)
	if err != nil {
		return err
	}
	req.Header.Set("Authorization", "OAuth "+tok)
	req.Header.Set("X-Yandex-Music-Client", yandexClientHeader)
	req.Header.Set("User-Agent", "StationZhora/2.0")
	resp, err := r.directClient(8 * time.Second).Do(req)
	if err != nil {
		return err
	}
	defer resp.Body.Close()
	if resp.StatusCode >= 400 {
		body, _ := io.ReadAll(io.LimitReader(resp.Body, 512))
		return fmt.Errorf("yandex music HTTP %d: %s", resp.StatusCode, strings.TrimSpace(string(body)))
	}
	return json.NewDecoder(io.LimitReader(resp.Body, 4*1024*1024)).Decode(out)
}

func (r *Registry) yandexPostFormJSON(ctx context.Context, path string, form url.Values, out any) error {
	tok := strings.TrimSpace(r.cfg.YandexMusic.OAuthToken)
	if tok == "" {
		return fmt.Errorf("не выполнен вход в Яндекс Музыку")
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, r.yandexBaseURL()+path, strings.NewReader(form.Encode()))
	if err != nil {
		return err
	}
	req.Header.Set("Authorization", "OAuth "+tok)
	req.Header.Set("X-Yandex-Music-Client", yandexClientHeader)
	req.Header.Set("Content-Type", "application/x-www-form-urlencoded")
	req.Header.Set("User-Agent", "StationZhora/2.0")
	resp, err := r.directClient(10 * time.Second).Do(req)
	if err != nil {
		return err
	}
	defer resp.Body.Close()
	if resp.StatusCode >= 400 {
		body, _ := io.ReadAll(io.LimitReader(resp.Body, 512))
		return fmt.Errorf("yandex music HTTP %d: %s", resp.StatusCode, strings.TrimSpace(string(body)))
	}
	return json.NewDecoder(io.LimitReader(resp.Body, 4*1024*1024)).Decode(out)
}

// cleanYandexSearchQuery removes Spotify-specific query operators like track:"..." artist:"..." genre:"..." year:2025.
func cleanYandexSearchQuery(q string) string {
	s := strings.TrimSpace(q)
	s = spotifyOpYearRe.ReplaceAllString(s, " ")
	s = spotifyOpTrackRe.ReplaceAllStringFunc(s, func(m string) string {
		sm := spotifyOpTrackRe.FindStringSubmatch(m)
		if len(sm) >= 4 {
			if sm[2] != "" {
				return " " + sm[2] + " "
			}
			return " " + sm[3] + " "
		}
		return " "
	})
	s = strings.ReplaceAll(s, `"`, " ")
	return strings.TrimSpace(spacesRe.ReplaceAllString(s, " "))
}

type ymArtist struct {
	ID   json.RawMessage `json:"id"`
	Name string          `json:"name"`
}

func isYandexExplicit(explicit bool, contentWarning string, disclaimers []string) bool {
	if explicit {
		return true
	}
	if strings.EqualFold(strings.TrimSpace(contentWarning), "explicit") {
		return true
	}
	for _, d := range disclaimers {
		dl := strings.ToLower(strings.TrimSpace(d))
		if dl == "explicit" || dl == "r18" || strings.HasPrefix(dl, "explicit:") || strings.HasPrefix(dl, "r18:") {
			return true
		}
	}
	return false
}

type ymAlbum struct {
	ID             json.RawMessage `json:"id"`
	Title          string          `json:"title"`
	Year           int             `json:"year"`
	Artists        []ymArtist      `json:"artists"`
	Explicit       bool            `json:"explicit"`
	ContentWarning string          `json:"contentWarning"`
	Disclaimers    []string        `json:"disclaimers"`
}

type ymTrack struct {
	ID             json.RawMessage `json:"id"`
	Title          string          `json:"title"`
	Artists        []ymArtist      `json:"artists"`
	Albums         []ymAlbum       `json:"albums"`
	Explicit       bool            `json:"explicit"`
	ContentWarning string          `json:"contentWarning"`
	Disclaimers    []string        `json:"disclaimers"`
}

type ymPlaylist struct {
	Kind  int    `json:"kind"`
	Title string `json:"title"`
	Owner struct {
		UID  json.RawMessage `json:"uid"`
		Name string          `json:"name"`
	} `json:"owner"`
}

func ymRawID(raw json.RawMessage) string {
	s := strings.TrimSpace(string(raw))
	s = strings.Trim(s, `"`)
	return s
}

func (r *Registry) searchYandexItems(ctx context.Context, query, kind string, limit int) ([]spSearchItem, error) {
	if limit <= 0 {
		limit = 10
	}
	cleaned := cleanYandexSearchQuery(query)
	if cleaned == "" {
		return nil, nil
	}
	k := strings.ToLower(strings.TrimSpace(kind))
	switch k {
	case "artist", "album", "playlist", "track":
	default:
		k = "track"
	}
	path := fmt.Sprintf("/search?type=%s&text=%s&page=0", k, url.QueryEscape(cleaned))
	var resp struct {
		Result struct {
			Tracks struct {
				Results []ymTrack `json:"results"`
			} `json:"tracks"`
			Artists struct {
				Results []ymArtist `json:"results"`
			} `json:"artists"`
			Albums struct {
				Results []ymAlbum `json:"results"`
			} `json:"albums"`
			Playlists struct {
				Results []ymPlaylist `json:"results"`
			} `json:"playlists"`
		} `json:"result"`
	}
	if err := r.yandexGetJSON(ctx, path, &resp); err != nil {
		return nil, err
	}

	var out []spSearchItem
	switch k {
	case "track":
		for _, t := range resp.Result.Tracks.Results {
			id := ymRawID(t.ID)
			if id == "" || !yandexTrackURIRe.MatchString("yandex:track:"+id) {
				continue
			}
			it := spSearchItem{
				Name:     t.Title,
				URI:      "yandex:track:" + id,
				Explicit: isYandexExplicit(t.Explicit, t.ContentWarning, t.Disclaimers),
			}
			for _, a := range t.Artists {
				if strings.TrimSpace(a.Name) != "" {
					it.Artists = append(it.Artists, struct {
						Name string `json:"name"`
					}{Name: a.Name})
				}
			}
			if len(t.Albums) > 0 && t.Albums[0].Year > 0 {
				it.Album.ReleaseDate = fmt.Sprintf("%04d-01-01", t.Albums[0].Year)
			}
			out = append(out, it)
			if len(out) >= limit {
				break
			}
		}
	case "artist":
		for _, a := range resp.Result.Artists.Results {
			id := ymRawID(a.ID)
			if id == "" || strings.TrimSpace(a.Name) == "" {
				continue
			}
			out = append(out, spSearchItem{
				Name: a.Name,
				URI:  "yandex:artist:" + id,
			})
			if len(out) >= limit {
				break
			}
		}
	case "album":
		for _, al := range resp.Result.Albums.Results {
			id := ymRawID(al.ID)
			if id == "" || strings.TrimSpace(al.Title) == "" {
				continue
			}
			it := spSearchItem{
				Name:     al.Title,
				URI:      "yandex:album:" + id,
				Explicit: isYandexExplicit(al.Explicit, al.ContentWarning, al.Disclaimers),
			}
			for _, a := range al.Artists {
				if strings.TrimSpace(a.Name) != "" {
					it.Artists = append(it.Artists, struct {
						Name string `json:"name"`
					}{Name: a.Name})
				}
			}
			if al.Year > 0 {
				it.Album.ReleaseDate = fmt.Sprintf("%04d-01-01", al.Year)
			}
			out = append(out, it)
			if len(out) >= limit {
				break
			}
		}
	case "playlist":
		for _, pl := range resp.Result.Playlists.Results {
			uid := ymRawID(pl.Owner.UID)
			if uid == "" || pl.Kind <= 0 {
				continue
			}
			it := spSearchItem{
				Name: pl.Title,
				URI:  fmt.Sprintf("yandex:playlist:%s:%d", uid, pl.Kind),
			}
			if strings.TrimSpace(pl.Owner.Name) != "" {
				it.Artists = append(it.Artists, struct {
					Name string `json:"name"`
				}{Name: pl.Owner.Name})
			}
			out = append(out, it)
			if len(out) >= limit {
				break
			}
		}
	}
	return out, nil
}

func (r *Registry) yandexArtistTracks(ctx context.Context, artistID string, limit int) ([]spSearchItem, error) {
	aid := strings.TrimSpace(artistID)
	if aid == "" {
		return nil, nil
	}
	if limit <= 0 {
		limit = 20
	}
	path := fmt.Sprintf("/artists/%s/tracks?page=0&page-size=%d", url.PathEscape(aid), limit)
	var resp struct {
		Result struct {
			Tracks []ymTrack `json:"tracks"`
		} `json:"result"`
	}
	if err := r.yandexGetJSON(ctx, path, &resp); err != nil {
		return nil, err
	}
	out := make([]spSearchItem, 0, len(resp.Result.Tracks))
	for _, t := range resp.Result.Tracks {
		id := ymRawID(t.ID)
		if id == "" || !yandexTrackURIRe.MatchString("yandex:track:"+id) {
			continue
		}
		it := spSearchItem{
			Name:     t.Title,
			URI:      "yandex:track:" + id,
			Explicit: isYandexExplicit(t.Explicit, t.ContentWarning, t.Disclaimers),
		}
		for _, a := range t.Artists {
			if strings.TrimSpace(a.Name) != "" {
				it.Artists = append(it.Artists, struct {
					Name string `json:"name"`
				}{Name: a.Name})
			}
		}
		if len(t.Albums) > 0 && t.Albums[0].Year > 0 {
			it.Album.ReleaseDate = fmt.Sprintf("%04d-01-01", t.Albums[0].Year)
		}
		out = append(out, it)
	}
	return out, nil
}

// SyncYandexLibrary fetches user's liked tracks from Yandex Music and saves them into yandex_history.json.
func (r *Registry) SyncYandexLibrary(ctx context.Context) error {
	if !r.UseYandexMusic() {
		return nil
	}
	uid := strings.TrimSpace(r.cfg.YandexMusic.UserID)
	if uid == "" {
		var acc struct {
			Result struct {
				Account struct {
					UID json.RawMessage `json:"uid"`
				} `json:"account"`
			} `json:"result"`
		}
		if err := r.yandexGetJSON(ctx, "/account/status", &acc); err != nil {
			return err
		}
		uid = ymRawID(acc.Result.Account.UID)
		if uid == "" {
			return fmt.Errorf("не удалось определить uid аккаунта Яндекса")
		}
	}

	var likes struct {
		Result struct {
			Library struct {
				Tracks []struct {
					ID json.RawMessage `json:"id"`
				} `json:"tracks"`
			} `json:"library"`
		} `json:"result"`
	}
	if err := r.yandexGetJSON(ctx, fmt.Sprintf("/users/%s/likes/tracks", url.PathEscape(uid)), &likes); err != nil {
		return err
	}

	var ids []string
	for _, tr := range likes.Result.Library.Tracks {
		id := ymRawID(tr.ID)
		if id != "" && yandexTrackURIRe.MatchString("yandex:track:"+id) {
			ids = append(ids, id)
		}
		if len(ids) >= 80 {
			break
		}
	}
	if len(ids) == 0 {
		return nil
	}

	form := url.Values{}
	form.Set("track-ids", strings.Join(ids, ","))
	var tracksResp struct {
		Result []ymTrack `json:"result"`
	}
	if err := r.yandexPostFormJSON(ctx, "/tracks", form, &tracksResp); err != nil {
		return err
	}

	var liked []LibraryTrack
	shortCounts := map[string]int{}
	longCounts := map[string]int{}
	for idx, tr := range tracksResp.Result {
		id := ymRawID(tr.ID)
		if id == "" || len(tr.Artists) == 0 || strings.TrimSpace(tr.Title) == "" {
			continue
		}
		art := strings.TrimSpace(tr.Artists[0].Name)
		if art == "" {
			continue
		}
		liked = append(liked, LibraryTrack{
			URI:    "yandex:track:" + id,
			Title:  tr.Title,
			Artist: art,
		})
		longCounts[art]++
		if idx < 25 {
			shortCounts[art]++
		}
	}
	if len(liked) == 0 {
		return nil
	}

	topKeys := func(m map[string]int, limit int) []string {
		type kv struct {
			name  string
			count int
		}
		var arr []kv
		for k, v := range m {
			arr = append(arr, kv{k, v})
		}
		sort.Slice(arr, func(i, j int) bool {
			if arr[i].count != arr[j].count {
				return arr[i].count > arr[j].count
			}
			return arr[i].name < arr[j].name
		})
		if len(arr) > limit {
			arr = arr[:limit]
		}
		out := make([]string, 0, len(arr))
		for _, it := range arr {
			out = append(out, it.name)
		}
		return out
	}

	snap := SpotifyLibrarySnapshot{
		SyncedAt:    time.Now().Unix(),
		TopShortArt: topKeys(shortCounts, 15),
		TopLongArt:  topKeys(longCounts, 20),
		LikedTracks: liked,
	}

	r.music.historyMu.Lock()
	store := r.loadHistoryLocked()
	store.Library = &snap
	err := r.saveHistoryLocked(store)
	r.music.historyMu.Unlock()
	if err != nil {
		return err
	}
	log.Printf("[yandex-music] library synced: liked=%d short_artists=%d long_artists=%d",
		len(snap.LikedTracks), len(snap.TopShortArt), len(snap.TopLongArt))
	return nil
}

// --- Quasar cloud token & local Glagol WebSocket client ---

func (r *Registry) quasarGetJSON(ctx context.Context, path string, out any) error {
	doReq := func(useCookie bool) (*http.Response, error) {
		req, err := http.NewRequestWithContext(ctx, http.MethodGet, r.quasarBaseURL()+path, nil)
		if err != nil {
			return nil, err
		}
		req.Header.Set("User-Agent", "StationZhora/2.0")
		if useCookie {
			req.Header.Set("Cookie", strings.TrimSpace(r.cfg.YandexMusic.SessionCookie))
		} else {
			req.Header.Set("Authorization", "OAuth "+strings.TrimSpace(r.cfg.YandexMusic.OAuthToken))
		}
		return r.directClient(8 * time.Second).Do(req)
	}

	resp, err := doReq(false)
	if err != nil {
		return err
	}
	if (resp.StatusCode == http.StatusUnauthorized || resp.StatusCode == http.StatusForbidden) &&
		strings.TrimSpace(r.cfg.YandexMusic.SessionCookie) != "" {
		resp.Body.Close()
		resp, err = doReq(true)
		if err != nil {
			return err
		}
	}
	defer resp.Body.Close()
	if resp.StatusCode >= 400 {
		body, _ := io.ReadAll(io.LimitReader(resp.Body, 512))
		return fmt.Errorf("quasar HTTP %d: %s", resp.StatusCode, strings.TrimSpace(string(body)))
	}
	return json.NewDecoder(io.LimitReader(resp.Body, 1024*1024)).Decode(out)
}

func (r *Registry) resolveGlagolDevice(ctx context.Context) (deviceID, platform string, err error) {
	r.mu.Lock()
	if r.glagolDevID != "" && r.glagolPlat != "" {
		id, pl := r.glagolDevID, r.glagolPlat
		r.mu.Unlock()
		return id, pl, nil
	}
	r.mu.Unlock()

	if id := strings.TrimSpace(r.cfg.YandexMusic.DeviceID); id != "" {
		pl := strings.TrimSpace(r.cfg.YandexMusic.DevicePlatform)
		if pl != "" {
			r.mu.Lock()
			r.glagolDevID = id
			r.glagolPlat = pl
			r.mu.Unlock()
			return id, pl, nil
		}
	}

	var list struct {
		Devices []struct {
			ID       string `json:"id"`
			Platform string `json:"platform"`
			Name     string `json:"name"`
		} `json:"devices"`
	}
	if err := r.quasarGetJSON(ctx, "/glagol/device_list", &list); err != nil {
		return "", "", err
	}
	if len(list.Devices) == 0 {
		return "", "", fmt.Errorf("на аккаунте Яндекса не найдено ни одной колонки")
	}
	wantPlat := strings.ToLower(strings.TrimSpace(r.cfg.YandexMusic.DevicePlatform))
	pick := list.Devices[0]
	if wantPlat != "" {
		for _, d := range list.Devices {
			if strings.ToLower(d.Platform) == wantPlat {
				pick = d
				break
			}
		}
	}
	r.mu.Lock()
	r.glagolDevID = pick.ID
	r.glagolPlat = pick.Platform
	r.mu.Unlock()
	return pick.ID, pick.Platform, nil
}

func (r *Registry) glagolConversationToken(ctx context.Context, forceRefresh bool) (string, error) {
	if !forceRefresh {
		r.mu.Lock()
		if r.glagolToken != "" && time.Now().Before(r.glagolExpiry) {
			tok := r.glagolToken
			r.mu.Unlock()
			return tok, nil
		}
		r.mu.Unlock()
	}

	devID, plat, err := r.resolveGlagolDevice(ctx)
	if err != nil {
		return "", err
	}
	q := fmt.Sprintf("/glagol/token?device_id=%s&platform=%s", url.QueryEscape(devID), url.QueryEscape(plat))
	var resp struct {
		Status string `json:"status"`
		Token  string `json:"token"`
	}
	if err := r.quasarGetJSON(ctx, q, &resp); err != nil {
		return "", err
	}
	tok := strings.TrimSpace(resp.Token)
	if tok == "" {
		return "", fmt.Errorf("пустой glagol token (status=%s)", resp.Status)
	}
	r.mu.Lock()
	r.glagolToken = tok
	r.glagolExpiry = time.Now().Add(45 * time.Minute)
	r.mu.Unlock()
	return tok, nil
}

type glagolStateEnvelope struct {
	State struct {
		AliceState  string  `json:"aliceState"`
		CanStop     bool    `json:"canStop"`
		Volume      float64 `json:"volume"`
		PlayerState *struct {
			Playing    bool    `json:"playing"`
			Progress   float64 `json:"progress"`
			Duration   float64 `json:"duration"`
			ID         string  `json:"id"`
			Title      string  `json:"title"`
			Subtitle   string  `json:"subtitle"`
			PlayerType string  `json:"playerType"`
		} `json:"playerState"`
	} `json:"state"`
	Error string `json:"error"`
}

func randomUUIDv4() string {
	var b [16]byte
	_, _ = rand.Read(b[:])
	b[6] = (b[6] & 0x0f) | 0x40
	b[8] = (b[8] & 0x3f) | 0x80
	h := hex.EncodeToString(b[:])
	return fmt.Sprintf("%s-%s-%s-%s-%s", h[0:8], h[8:12], h[12:16], h[16:20], h[20:32])
}

func (r *Registry) glagolSendCommand(ctx context.Context, payload map[string]any) (*glagolStateEnvelope, error) {
	httpClient := &http.Client{
		Timeout: 6 * time.Second,
		Transport: &http.Transport{
			TLSClientConfig: &tls.Config{InsecureSkipVerify: true},
		},
	}

	var lastErr error
	for attempt := 0; attempt < 2; attempt++ {
		tok, err := r.glagolConversationToken(ctx, attempt > 0)
		if err != nil {
			return nil, err
		}
		dctx, cancel := context.WithTimeout(ctx, 6*time.Second)
		conn, _, err := websocket.Dial(dctx, r.glagolEndpoint(), &websocket.DialOptions{
			HTTPClient: httpClient,
		})
		if err != nil {
			cancel()
			return nil, fmt.Errorf("локальный Glagol недоступен: %w", err)
		}

		msg := map[string]any{
			"conversationToken": tok,
			"id":                randomUUIDv4(),
			"sentTime":          time.Now().UnixMilli(),
			"payload":           payload,
		}
		raw, _ := json.Marshal(msg)
		if err := conn.Write(dctx, websocket.MessageText, raw); err != nil {
			_ = conn.Close(websocket.StatusNormalClosure, "")
			cancel()
			lastErr = err
			continue
		}

		_, respBytes, rerr := conn.Read(dctx)
		_ = conn.Close(websocket.StatusNormalClosure, "")
		cancel()
		if rerr != nil {
			lastErr = rerr
			continue
		}

		var env glagolStateEnvelope
		if err := json.Unmarshal(respBytes, &env); err != nil {
			return nil, fmt.Errorf("некорректный ответ Glagol: %w", err)
		}
		if errLow := strings.ToLower(env.Error); strings.Contains(errLow, "token") || strings.Contains(errLow, "auth") {
			lastErr = fmt.Errorf("glagol error: %s", env.Error)
			continue
		}
		return &env, nil
	}
	return nil, lastErr
}

func (r *Registry) playYandexURI(ctx context.Context, uri string) error {
	kind, id, ok := parseYandexURI(uri)
	if !ok {
		return fmt.Errorf("неподдерживаемый URI Яндекс Музыки: %s", uri)
	}
	_, err := r.glagolSendCommand(ctx, map[string]any{
		"command": "playMusic",
		"id":      id,
		"type":    kind,
	})
	if err != nil {
		return err
	}
	r.recordPlayedURI(uri)
	r.invalidateNowCache()
	return nil
}

func (r *Registry) queryYandexNow(ctx context.Context) (*soloistNowState, string, error) {
	env, err := r.glagolSendCommand(ctx, map[string]any{"command": "ping"})
	if err != nil {
		return nil, "", err
	}
	st := &soloistNowState{Status: "stopped"}
	isActive := true
	st.IsActive = &isActive
	if ps := env.State.PlayerState; ps != nil {
		switch {
		case ps.Playing:
			st.Status = "playing"
		case strings.TrimSpace(ps.ID) != "" || strings.TrimSpace(ps.Title) != "":
			st.Status = "paused"
		}
		if strings.TrimSpace(ps.ID) != "" {
			if _, err := strconv.Atoi(strings.TrimSpace(ps.ID)); err == nil {
				st.Item.URI = "yandex:track:" + strings.TrimSpace(ps.ID)
			} else {
				st.Item.URI = strings.TrimSpace(ps.ID)
			}
		}
		st.Item.Decorations.Identity.Name = strings.TrimSpace(ps.Title)
		st.Item.Decorations.Playback.DurationMS = int(ps.Duration * 1000)
		st.Position.PositionMS = int(ps.Progress * 1000)
		if sub := strings.TrimSpace(ps.Subtitle); sub != "" {
			st.Item.Decorations.Creators = []struct {
				Entity struct {
					Decorations struct {
						Identity struct {
							Name string `json:"name"`
						} `json:"identity"`
					} `json:"decorations"`
				} `json:"entity"`
			}{{}}
			st.Item.Decorations.Creators[0].Entity.Decorations.Identity.Name = sub
		}
	}
	raw, _ := json.Marshal(env)
	return st, string(raw), nil
}

func (r *Registry) hasActiveWaveQueue() bool {
	r.music.mu.Lock()
	defer r.music.mu.Unlock()
	return len(r.music.activeQueue) > 0
}

func (r *Registry) snapshotActiveWaveQueue() []musicTrack {
	r.music.mu.Lock()
	defer r.music.mu.Unlock()
	return append([]musicTrack(nil), r.music.activeQueue...)
}

func (r *Registry) setActiveWaveQueue(tracks []musicTrack) {
	r.music.mu.Lock()
	r.music.activeQueue = append([]musicTrack(nil), tracks...)
	r.music.mu.Unlock()
}

func (r *Registry) popActiveWaveNext() (musicTrack, bool) {
	r.music.mu.Lock()
	defer r.music.mu.Unlock()
	if len(r.music.activeQueue) == 0 {
		return musicTrack{}, false
	}
	next := r.music.activeQueue[0]
	r.music.activeQueue = r.music.activeQueue[1:]
	return next, true
}

func (r *Registry) yandexControl(ctx context.Context, action string) map[string]any {
	act := strings.ToLower(strings.TrimSpace(action))
	var beforeURI string
	if (act == "next" || act == "skip") && r.hasActiveMusicSession() {
		if st := r.cachedSoloistNow(ctx); st != nil {
			beforeURI = strings.TrimSpace(st.Item.URI)
		}
	}
	r.invalidateNowCache()

	switch act {
	case "pause", "stop":
		if _, err := r.glagolSendCommand(ctx, map[string]any{"command": "stop"}); err != nil {
			return map[string]any{"ok": false, "error": err.Error()}
		}
		return map[string]any{"ok": true, "outcome": "confirmed"}
	case "play", "resume":
		if _, err := r.glagolSendCommand(ctx, map[string]any{"command": "play"}); err != nil {
			return map[string]any{"ok": false, "error": err.Error()}
		}
		return map[string]any{"ok": true, "outcome": "confirmed"}
	case "restart", "replay":
		if _, err := r.glagolSendCommand(ctx, map[string]any{"command": "rewind", "position": 0}); err != nil {
			return map[string]any{"ok": false, "error": err.Error()}
		}
		if st, _, err := r.queryYandexNow(ctx); err == nil && st != nil && st.Status == "paused" {
			_, _ = r.glagolSendCommand(ctx, map[string]any{"command": "play"})
		}
		return map[string]any{"ok": true, "outcome": "confirmed"}
	case "next", "skip":
		if next, ok := r.popActiveWaveNext(); ok {
			if err := r.playYandexURI(ctx, next.URI); err != nil {
				return map[string]any{"ok": false, "error": err.Error()}
			}
			r.rememberRecommended(next)
			r.advanceSessionTrack(next)
			r.onSpotifyNextControlForURI(ctx, beforeURI)
			return map[string]any{"ok": true, "outcome": "confirmed", "title": next.Title, "artist": next.Artist}
		}
		if _, err := r.glagolSendCommand(ctx, map[string]any{"command": "next"}); err != nil {
			return map[string]any{"ok": false, "error": err.Error()}
		}
		r.onSpotifyNextControlForURI(ctx, beforeURI)
		return map[string]any{"ok": true, "outcome": "confirmed"}
	case "prev", "previous":
		curURI := ""
		if st, _, err := r.queryYandexNow(ctx); err == nil && st != nil {
			curURI = strings.TrimSpace(st.Item.URI)
		}
		if prevURI := r.previousPlayedURI(curURI); strings.HasPrefix(prevURI, "yandex:track:") {
			if err := r.playYandexURI(ctx, prevURI); err == nil {
				return map[string]any{"ok": true, "outcome": "confirmed"}
			}
		}
		if _, err := r.glagolSendCommand(ctx, map[string]any{"command": "prev"}); err != nil {
			return map[string]any{"ok": false, "error": err.Error()}
		}
		return map[string]any{"ok": true, "outcome": "confirmed"}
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
		return map[string]any{"ok": false, "error": "неизвестное действие музыки: " + act}
	}
}

func (r *Registry) yandexNowPlaying(ctx context.Context) map[string]any {
	st, raw, err := r.queryYandexNow(ctx)
	if err != nil {
		return map[string]any{"ok": false, "error": err.Error()}
	}
	if st == nil || st.Status == "stopped" {
		return map[string]any{"ok": true, "now": "сейчас ничего не играет"}
	}
	title := strings.TrimSpace(st.Item.Decorations.Identity.Name)
	artist := ""
	if len(st.Item.Decorations.Creators) > 0 {
		artist = strings.TrimSpace(st.Item.Decorations.Creators[0].Entity.Decorations.Identity.Name)
	}
	if artist != "" && title != "" {
		return map[string]any{"ok": true, "artist": artist, "title": title, "status": st.Status, "now": artist + " — " + title}
	}
	return map[string]any{"ok": true, "now": raw, "status": st.Status}
}

func (r *Registry) recordYandexPlay(t musicTrack, seconds int, rating int) {
	if !r.UseYandexMusic() || !yandexTrackURIRe.MatchString(t.URI) || seconds < 30 {
		return
	}
	r.music.historyMu.Lock()
	defer r.music.historyMu.Unlock()
	store := r.loadHistoryLocked()
	now := time.Now().In(r.assistantLocation())
	store.Plays = append([]ListeningRecord{{
		URI:      t.URI,
		Started:  now.Unix(),
		Title:    t.Title,
		Artist:   t.Artist,
		Seconds:  seconds,
		TimeSlot: timeSlotForTime(now),
		Weekend:  isWeekend(now),
		Rating:   rating,
	}}, store.Plays...)
	if len(store.Plays) > maxHistoryPlays {
		store.Plays = store.Plays[:maxHistoryPlays]
	}
	_ = r.saveHistoryLocked(store)
}
