package config

import (
	"encoding/json"
	"os"
	"path/filepath"
	"sort"
	"strings"
)

const (
	DefaultListen      = "127.0.0.1:8787"
	DefaultDataDir     = "/data/opt/zhora-standalone"
	DefaultProxyListen = "127.0.0.1:10808"
	DefaultModel       = "gemini-3.1-flash-lite"
	DefaultBaseURL     = "https://generativelanguage.googleapis.com/v1beta/openai"
	DefaultTimezone    = "Europe/Moscow"
	DefaultVoice       = "ermil"
)

var DefaultFallbackModels = []string{
	"gemini-flash-lite-latest",
	"gemini-3.1-flash-lite-preview",
	"gemini-3-flash-preview",
	"gemini-3.5-flash-lite",
}

var deadGeminiModels = map[string]bool{
	"gemini-2.5-flash-lite": true,
	"gemini-2.5-flash":      true,
}

var deferredGeminiModels = map[string]bool{
	"gemini-3.5-flash-lite": true,
	"gemini-3.5-flash":      true,
}

type Config struct {
	Listen    string          `json:"listen"`
	DataDir   string          `json:"data_dir"`
	Assistant AssistantConfig `json:"assistant"`
	LLM         LLMConfig         `json:"llm"`
	Spotify     SpotifyConfig     `json:"spotify"`
	YandexMusic YandexMusicConfig `json:"yandex_music"`
	Telegram    TelegramConfig    `json:"telegram_bot"`
	Tracker   TrackerConfig   `json:"tracker"`
	GitLab    GitLabConfig    `json:"gitlab"`
	Calendar    CalendarConfig    `json:"calendar"`
	Reminders   RemindersConfig   `json:"reminders"`
	Alarms      AlarmsConfig      `json:"alarms"`
	PCControl   PCControlConfig   `json:"pc_control"`
	VPN         VPNConfig         `json:"vpn"`
}

type AssistantConfig struct {
	Name                 string `json:"name"`
	UserName             string `json:"user_name"`
	City                 string `json:"city"`
	Timezone             string `json:"timezone"`
	Voice                string `json:"voice"`
	PersonaStyle         string `json:"persona_style"`
	AllowProfanityMirror bool   `json:"allow_profanity_mirror"`
	KidsMode             bool   `json:"kids_mode"`
	CustomPrompt         string `json:"custom_prompt"`
}

type LLMConfig struct {
	Provider       string   `json:"provider"`
	APIKey         string   `json:"api_key"`
	BaseURL        string   `json:"base_url"`
	Model          string   `json:"model"`
	FallbackModels []string `json:"fallback_models"`
	ForceIPv4      bool     `json:"force_ipv4"`
}

type SpotifyConfig struct {
	Enabled       bool   `json:"enabled"`
	ClientID      string `json:"client_id"`
	ClientSecret  string `json:"client_secret"`
	RefreshToken  string `json:"refresh_token,omitempty"`
	SoloistDir    string `json:"soloist_dir"`
	DuckVolumePct *int   `json:"duck_volume_pct,omitempty"`
}

// EffectiveDuckVolumePct returns Spotify ducking level in 15..100 (100 = disabled). Defaults to 50.
func (s SpotifyConfig) EffectiveDuckVolumePct() int {
	if s.DuckVolumePct == nil {
		return 50
	}
	v := *s.DuckVolumePct
	if v >= 100 {
		return 100
	}
	if v < 15 {
		return 15
	}
	return v
}

type YandexMusicConfig struct {
	Enabled        bool   `json:"enabled"`
	OAuthToken     string `json:"oauth_token"`
	SessionCookie  string `json:"session_cookie,omitempty"`
	UserID         string `json:"user_id,omitempty"`
	AccountName    string `json:"account_name,omitempty"`
	DeviceID       string `json:"device_id,omitempty"`
	DevicePlatform string `json:"device_platform,omitempty"`
	GlagolAddr     string `json:"glagol_addr,omitempty"`
}

type TelegramConfig struct {
	Enabled  bool   `json:"enabled"`
	BotToken string `json:"bot_token"`
	ChatID   string `json:"chat_id"`
}

type TrackerConfig struct {
	Enabled      bool   `json:"enabled"`
	OAuthToken   string `json:"oauth_token"`
	OrgID        string `json:"org_id"`
	OrgType      string `json:"org_type"`
	DefaultQueue string `json:"default_queue"`
	DailyHours   int    `json:"daily_hours"`
}

type GitLabProject struct {
	ID      int      `json:"id"`
	Name    string   `json:"name"`
	Path    string   `json:"path"`
	Aliases []string `json:"aliases"`
}

type GitLabConfig struct {
	Enabled  bool            `json:"enabled"`
	Host     string          `json:"host"`
	Token    string          `json:"token"`
	Projects []GitLabProject `json:"projects"`
}

type CalendarFeed struct {
	Name string `json:"name,omitempty"`
	URL  string `json:"url"`
}

type CalendarConfig struct {
	Enabled        bool           `json:"enabled"`
	ICSURL         string         `json:"ics_url"`
	ICSURLs        []CalendarFeed `json:"ics_urls,omitempty"`
	UserEmailHint  string         `json:"user_email_hint"`
	RemindLeads    []int          `json:"remind_leads,omitempty"`
	QuietStart     string         `json:"quiet_start,omitempty"`
	QuietEnd       string         `json:"quiet_end,omitempty"`
	SpeakReminders *bool          `json:"speak_reminders,omitempty"`
}

func (c CalendarConfig) EffectiveSpeak() bool {
	if c.SpeakReminders == nil {
		return true
	}
	return *c.SpeakReminders
}

type RemindersConfig struct {
	DefaultLeadMinutes *int  `json:"default_lead_minutes,omitempty"`
	SpeakReminders     *bool `json:"speak_reminders,omitempty"`
}

func (r RemindersConfig) EffectiveLeadMinutes() int {
	if r.DefaultLeadMinutes == nil {
		return 30
	}
	if *r.DefaultLeadMinutes < 0 {
		return 0
	}
	return *r.DefaultLeadMinutes
}

func (r RemindersConfig) EffectiveSpeak() bool {
	if r.SpeakReminders == nil {
		return true
	}
	return *r.SpeakReminders
}

type AlarmsConfig struct {
	Engine            string `json:"engine,omitempty"` // "zhora" | "alice"
	DefaultSoundType  string `json:"default_sound_type,omitempty"`
	DefaultMusicQuery string `json:"default_music_query,omitempty"`
	DefaultMusicKind  string `json:"default_music_kind,omitempty"`
	SnoozeMinutes     *int   `json:"snooze_minutes,omitempty"`
	FadeInSeconds     *int   `json:"fade_in_seconds,omitempty"`
	MaxRingMinutes    *int   `json:"max_ring_minutes,omitempty"`
	NotifyTelegram    *bool  `json:"notify_telegram,omitempty"`
}

func (a AlarmsConfig) EffectiveEngine() string {
	if strings.ToLower(strings.TrimSpace(a.Engine)) == "alice" {
		return "alice"
	}
	return "zhora"
}

func (a AlarmsConfig) UseAlice() bool {
	return a.EffectiveEngine() == "alice"
}

func (a AlarmsConfig) EffectiveSoundType() string {
	switch strings.ToLower(strings.TrimSpace(a.DefaultSoundType)) {
	case "chime":
		return "chime"
	default:
		return "music"
	}
}

func (a AlarmsConfig) EffectiveMusicKind() string {
	switch strings.ToLower(strings.TrimSpace(a.DefaultMusicKind)) {
	case "track", "artist", "playlist", "mix", "auto":
		return strings.ToLower(strings.TrimSpace(a.DefaultMusicKind))
	default:
		return "mix"
	}
}

func (a AlarmsConfig) EffectiveSnoozeMinutes() int {
	if a.SnoozeMinutes == nil {
		return 10
	}
	if *a.SnoozeMinutes < 1 {
		return 1
	}
	if *a.SnoozeMinutes > 60 {
		return 60
	}
	return *a.SnoozeMinutes
}

func (a AlarmsConfig) EffectiveFadeInSeconds() int {
	if a.FadeInSeconds == nil {
		return 25
	}
	if *a.FadeInSeconds < 0 {
		return 0
	}
	if *a.FadeInSeconds > 120 {
		return 120
	}
	return *a.FadeInSeconds
}

func (a AlarmsConfig) EffectiveMaxRingMinutes() int {
	if a.MaxRingMinutes == nil {
		return 15
	}
	if *a.MaxRingMinutes < 1 {
		return 1
	}
	if *a.MaxRingMinutes > 60 {
		return 60
	}
	return *a.MaxRingMinutes
}

func (a AlarmsConfig) EffectiveNotifyTelegram() bool {
	if a.NotifyTelegram == nil {
		return true
	}
	return *a.NotifyTelegram
}

type PCControlConfig struct {
	Enabled bool   `json:"enabled"`
	Host    string `json:"host"`
	Port    int    `json:"port"`
	Token   string `json:"token"`
}

type VPNConfig struct {
	Enabled         bool     `json:"enabled"`
	Config          string   `json:"config"`
	FallbackConfigs []string `json:"fallback_configs,omitempty"`
	ProxyListen     string   `json:"proxy_listen"`
	BindAddress     string   `json:"bind_address,omitempty"`
}

func Default() Config {
	return Config{
		Listen:  DefaultListen,
		DataDir: DefaultDataDir,
		Assistant: AssistantConfig{
			Name:         "Жора",
			Timezone:     DefaultTimezone,
			Voice:        DefaultVoice,
			PersonaStyle: "friendly",
		},
		LLM: LLMConfig{
			Provider:       "gemini",
			BaseURL:        DefaultBaseURL,
			Model:          DefaultModel,
			FallbackModels: append([]string(nil), DefaultFallbackModels...),
			ForceIPv4:      true,
		},
		Spotify: SpotifyConfig{
			SoloistDir: detectSoloistDir(),
		},
		VPN: VPNConfig{
			ProxyListen: DefaultProxyListen,
		},
	}
}

func detectSoloistDir() string {
	candidates := []string{
		"/bkupgrade/data/local/opt/soloist",
		"/data/local/opt/soloist",
	}
	for _, dir := range candidates {
		if st, err := os.Stat(filepath.Join(dir, "bin", "soloist")); err == nil && !st.IsDir() {
			return dir
		}
	}
	return candidates[0]
}

func Load(path string) (Config, error) {
	cfg := Default()
	if strings.TrimSpace(path) == "" {
		return cfg, nil
	}
	raw, err := os.ReadFile(path)
	if err != nil {
		return cfg, err
	}
	if err := json.Unmarshal(raw, &cfg); err != nil {
		return cfg, err
	}
	ApplyDefaults(&cfg)
	return cfg, nil
}

var supportedStationVoices = map[string]bool{
	"zahar":             true,
	"ermil":             true,
	"valtz":             true,
	"anton_samokhvalov": true,
	"kostya":            true,
	"zahar:pitch_down":  true,
	"ermil:pitch_down":  true,
	"zahar:fast":        true,
}

func NormalizeVoice(v string) string {
	low := strings.ToLower(strings.TrimSpace(v))
	if supportedStationVoices[low] {
		return low
	}
	switch low {
	case "filipp", "dude", "smoky", "robot", "zombie":
		return "ermil"
	case "kolya", "krosh":
		return "kostya"
	default:
		return DefaultVoice
	}
}

func SpeakerTag(v string) string {
	switch NormalizeVoice(v) {
	case "zahar:pitch_down":
		return `<speaker voice="zahar" effect="pitch_down">`
	case "ermil:pitch_down":
		return `<speaker voice="ermil" effect="pitch_down">`
	case "zahar:fast":
		return `<speaker voice="zahar" speed="1.15">`
	default:
		return `<speaker voice="` + NormalizeVoice(v) + `">`
	}
}

func ApplyDefaults(cfg *Config) {
	if strings.TrimSpace(cfg.Listen) == "" {
		cfg.Listen = DefaultListen
	}
	if strings.TrimSpace(cfg.DataDir) == "" {
		cfg.DataDir = DefaultDataDir
	}
	if strings.TrimSpace(cfg.Assistant.Name) == "" {
		cfg.Assistant.Name = "Жора"
	}
	if strings.TrimSpace(cfg.Assistant.Timezone) == "" {
		cfg.Assistant.Timezone = DefaultTimezone
	}
	cfg.Assistant.Voice = NormalizeVoice(cfg.Assistant.Voice)
	if strings.TrimSpace(cfg.Assistant.PersonaStyle) == "" {
		cfg.Assistant.PersonaStyle = "friendly"
	}
	if strings.TrimSpace(cfg.LLM.BaseURL) == "" {
		cfg.LLM.BaseURL = DefaultBaseURL
	}
	cfg.LLM.BaseURL = strings.TrimRight(strings.TrimSpace(cfg.LLM.BaseURL), "/")
	if strings.TrimSpace(cfg.LLM.Model) == "" {
		cfg.LLM.Model = DefaultModel
	}
	if strings.Contains(strings.ToLower(cfg.LLM.BaseURL), "googleapis.com") {
		var cleaned []string
		var deferred []string
		seen := map[string]bool{}
		for _, m := range cfg.LLM.FallbackModels {
			ms := strings.TrimSpace(m)
			low := strings.ToLower(ms)
			if ms == "" || deadGeminiModels[low] || seen[ms] {
				continue
			}
			if deferredGeminiModels[low] {
				deferred = append(deferred, ms)
				seen[ms] = true
				continue
			}
			seen[ms] = true
			cleaned = append(cleaned, ms)
		}
		for _, m := range DefaultFallbackModels {
			if !seen[m] {
				seen[m] = true
				if deferredGeminiModels[strings.ToLower(m)] {
					deferred = append(deferred, m)
				} else {
					cleaned = append(cleaned, m)
				}
			}
		}
		cleaned = append(cleaned, deferred...)
		cfg.LLM.FallbackModels = cleaned
	}
	if strings.TrimSpace(cfg.Spotify.SoloistDir) == "" {
		cfg.Spotify.SoloistDir = detectSoloistDir()
	}
	if strings.TrimSpace(cfg.VPN.ProxyListen) == "" {
		cfg.VPN.ProxyListen = DefaultProxyListen
	}
}

func (c Config) SecretValues() []string {
	raw := []string{
		c.LLM.APIKey,
		c.Spotify.ClientSecret,
		c.Spotify.RefreshToken,
		c.YandexMusic.OAuthToken,
		c.YandexMusic.SessionCookie,
		c.Telegram.BotToken,
		c.Tracker.OAuthToken,
		c.GitLab.Token,
		c.Calendar.ICSURL,
		c.PCControl.Token,
		c.VPN.Config,
	}
	raw = append(raw, c.VPN.FallbackConfigs...)
	for _, f := range c.Calendar.ICSURLs {
		raw = append(raw, f.URL)
	}
	var extras []string
	for _, s := range raw {
		if idx := strings.Index(s, "private_token="); idx >= 0 {
			tok := s[idx+len("private_token="):]
			if amp := strings.IndexByte(tok, '&'); amp >= 0 {
				tok = tok[:amp]
			}
			tok = strings.TrimSpace(tok)
			if len(tok) >= 6 {
				extras = append(extras, tok)
			}
		}
	}
	raw = append(raw, extras...)
	var out []string
	seen := map[string]struct{}{}
	for _, s := range raw {
		s = strings.TrimSpace(s)
		if len(s) < 6 {
			continue
		}
		if _, ok := seen[s]; ok {
			continue
		}
		seen[s] = struct{}{}
		out = append(out, s)
	}
	sort.Slice(out, func(i, j int) bool { return len(out[i]) > len(out[j]) })
	return out
}

func (c Config) RedactSecrets(text string) string {
	if text == "" {
		return text
	}
	out := text
	for _, sec := range c.SecretValues() {
		out = strings.ReplaceAll(out, sec, "***")
	}
	if strings.Contains(out, "PrivateKey") {
		lines := strings.Split(out, "\n")
		for i, ln := range lines {
			if strings.Contains(strings.ToLower(ln), "privatekey") {
				if idx := strings.Index(ln, "="); idx >= 0 {
					lines[i] = ln[:idx+1] + " ***"
				}
			}
		}
		out = strings.Join(lines, "\n")
	}
	return out
}
