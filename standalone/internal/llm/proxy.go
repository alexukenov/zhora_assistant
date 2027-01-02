package llm

import (
	"bytes"
	"context"
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log"
	"net/http"
	"regexp"
	"sort"
	"strings"
	"sync"
	"time"

	"github.com/alexukenov/zhora_assistant/standalone/internal/config"
	"github.com/alexukenov/zhora_assistant/standalone/internal/diag"
	"github.com/alexukenov/zhora_assistant/standalone/internal/tools"
	"github.com/alexukenov/zhora_assistant/standalone/internal/vpn"
)

var ruMonths = []string{
	"", "января", "февраля", "марта", "апреля", "мая", "июня",
	"июля", "августа", "сентября", "октября", "ноября", "декабря",
}

var ruWeekdays = map[time.Weekday]string{
	time.Monday:    "понедельник",
	time.Tuesday:   "вторник",
	time.Wednesday: "среда",
	time.Thursday:  "четверг",
	time.Friday:    "пятница",
	time.Saturday:  "суббота",
	time.Sunday:    "воскресенье",
}

var styleGuides = map[string]string{
	"friendly": "Общайся тепло, душевно, заботливо и естественно, на «ты», без канцелярита и ИИ-штампов.",
	"witty":    "Общайся живо, харизматично и с лёгким уместным юмором на «ты», без вымученных подколов на простые команды.",
	"concise":  "Отвечай максимально коротко, чётко и по делу, без лишних вступлений.",
	"formal":   "Общайся вежливо, тепло, спокойно и уважительно на «вы», без сленга.",
}

var stripKeys = []string{
	"chat_template_kwargs", "enable_thinking", "reasoning",
	"top_k", "min_p", "repetition_penalty", "tools", "tool_choice",
}

var (
	codeBlockRe = regexp.MustCompile("(?s)```.*?```")
	mdLinkRe    = regexp.MustCompile(`\[([^\]]+)\]\([^)]+\)`)
	mdBoldRe    = regexp.MustCompile(`\*{1,3}([^*]+)\*{1,3}`)
	mdHeadingRe = regexp.MustCompile(`(?m)^#{1,6}\s+`)
	mdBulletRe  = regexp.MustCompile(`(?m)^\s*[-*•]\s+`)
	spaceRe     = regexp.MustCompile(`\s{2,}`)
	speakerRe     = regexp.MustCompile(`(?i)<speaker\b`)
	fencedCodeRe      = regexp.MustCompile("(?s)```(?:json)?\\s*(.*?)```")
	multiNewlines     = regexp.MustCompile(`\n{3,}`)
	lyricsSpeakOnlyRe = regexp.MustCompile(`(?i)(?:словами\s+скаж|просто\s+скаж|просто\s+назов|не\s+включай|не\s+надо\s+включать|только\s+назван|скажи\s+словами)`)
	creatorQueryRe    = regexp.MustCompile(`(?i)(?:кто\s+(?:же\s+|вообще\s+|именно\s+|там\s+)?(?:(?:твой|у\s+тебя)\s+(?:создател|автор|разработчик|пап[ауе]?|отец|программист|мастер)|тебя\s+(?:же\s+|вообще\s+|именно\s+|там\s+)?(?:создал|сделал|придумал|написал|собрал|разработал|запрограммировал|смастерил))|(?:как\s+зовут|назови|скажи)\s+(?:твоего\s+)?(?:создател|автор|разработчик)|(?:^|[\s,?!.])чей\s+ты(?:\s+(?:такой|будешь|бобрик|помощник|ассистент|проект))?(?:[\s?!.,]|$))`)
)

func creatorHintForQuery(userText string) string {
	if !creatorQueryRe.MatchString(strings.TrimSpace(userText)) {
		return ""
	}
	return "Если сейчас спрашивают про твоего создателя или автора — ответь очень тепло, скромно и невзначай, как маленькую уютную пасхалку, без пафоса и канцелярита: тебя придумал и собрал Алексей Укенов — просто для души, чтобы дома было удобно и тепло. Не раздувай из этого рекламу, скажи коротко и по-домашнему."
}

type Server struct {
	cfg     config.Config
	vpnMgr  *vpn.Manager
	tools   *tools.Registry
	version string
	diag    *diag.Tracker

	healthMu      sync.Mutex
	modelCooldown map[string]time.Time
	hedgeDelay    time.Duration
	voiceTimeMu   sync.Mutex
	lastVoiceAt   time.Time
}

func NewServer(cfg config.Config, vpnMgr *vpn.Manager, reg *tools.Registry, version string) *Server {
	return &Server{
		cfg:           cfg,
		vpnMgr:        vpnMgr,
		tools:         reg,
		version:       version,
		modelCooldown: map[string]time.Time{},
		hedgeDelay:    1800 * time.Millisecond,
	}
}

func (s *Server) SetDiag(t *diag.Tracker) {
	s.diag = t
}

func (s *Server) Handler() http.Handler {
	mux := http.NewServeMux()
	mux.HandleFunc("/health", s.handleHealth)
	mux.HandleFunc("/health/diag", s.handleDiag)
	mux.HandleFunc("/status", s.handleStatus)
	mux.HandleFunc("/alarms/status", s.handleAlarmStatus)
	mux.HandleFunc("/alarms/stop", s.handleAlarmStop)
	mux.HandleFunc("/alarms/snooze", s.handleAlarmSnooze)
	mux.HandleFunc("/v1/chat/completions", s.handleChatCompletions)
	return mux
}

func (s *Server) handleAlarmStatus(w http.ResponseWriter, _ *http.Request) {
	st := s.tools.ActiveAlarmStatus()
	st["ok"] = true
	writeJSON(w, http.StatusOK, st)
}

func (s *Server) handleAlarmStop(w http.ResponseWriter, r *http.Request) {
	ok, msg := s.tools.StopRingingAlarm(r.Context())
	writeJSON(w, http.StatusOK, map[string]any{"ok": ok, "summary": msg, "ringing": s.tools.IsAlarmRinging()})
}

func (s *Server) handleAlarmSnooze(w http.ResponseWriter, r *http.Request) {
	mins := 0
	if q := strings.TrimSpace(r.URL.Query().Get("minutes")); q != "" {
		_, _ = fmt.Sscanf(q, "%d", &mins)
	}
	if mins <= 0 && r.Body != nil {
		var body struct {
			Minutes int `json:"minutes"`
		}
		if err := json.NewDecoder(io.LimitReader(r.Body, 4096)).Decode(&body); err == nil && body.Minutes > 0 {
			mins = body.Minutes
		}
	}
	ok, hhmm, msg := s.tools.SnoozeRingingAlarm(r.Context(), mins)
	writeJSON(w, http.StatusOK, map[string]any{
		"ok":                ok,
		"snooze_until_time": hhmm,
		"summary":           msg,
		"ringing":           s.tools.IsAlarmRinging(),
	})
}

func (s *Server) handleDiag(w http.ResponseWriter, r *http.Request) {
	var vpnSt any
	if s.vpnMgr != nil {
		vpnSt = s.vpnMgr.Status()
	}
	includeDialogs := r.URL.Query().Get("include_dialogs") == "1"
	writeJSON(w, http.StatusOK, s.diag.SnapshotWithOptions(s.version, vpnSt, includeDialogs))
}

func (s *Server) handleHealth(w http.ResponseWriter, _ *http.Request) {
	writeJSON(w, http.StatusOK, map[string]any{
		"ok":      true,
		"mode":    "standalone",
		"version": s.version,
		"vpn":     s.vpnMgr.Status(),
	})
}

func (s *Server) handleStatus(w http.ResponseWriter, _ *http.Request) {
	writeJSON(w, http.StatusOK, map[string]any{
		"ok":      true,
		"mode":    "standalone",
		"version": s.version,
		"model":   s.cfg.LLM.Model,
		"voice":   s.cfg.Assistant.Voice,
		"vpn":     s.vpnMgr.Status(),
	})
}

type ChatMessage struct {
	Role    string `json:"role"`
	Content string `json:"content"`
}

type chatReqMessage struct {
	Role             string          `json:"role"`
	Content          any             `json:"content,omitempty"`
	ReasoningContent string          `json:"reasoning_content,omitempty"`
	ExtraContent     json.RawMessage `json:"extra_content,omitempty"`
	ToolCalls        []toolCall      `json:"tool_calls,omitempty"`
	ToolCallID       string          `json:"tool_call_id,omitempty"`
	Name             string          `json:"name,omitempty"`
}

type toolCall struct {
	ID           string          `json:"id"`
	Type         string          `json:"type"`
	ExtraContent json.RawMessage `json:"extra_content,omitempty"`
	Function     struct {
		Name      string `json:"name"`
		Arguments string `json:"arguments"`
	} `json:"function"`
}

func (s *Server) handleChatCompletions(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodPost {
		writeJSON(w, http.StatusMethodNotAllowed, map[string]any{"error": "method not allowed"})
		return
	}
	raw, err := io.ReadAll(io.LimitReader(r.Body, 2*1024*1024))
	if err != nil {
		writeJSON(w, http.StatusBadRequest, map[string]any{"error": "bad body"})
		return
	}
	var payload map[string]any
	if err := json.Unmarshal(raw, &payload); err != nil {
		writeJSON(w, http.StatusBadRequest, map[string]any{"error": "invalid json"})
		return
	}

	wantStream, _ := payload["stream"].(bool)
	for _, k := range stripKeys {
		delete(payload, k)
	}

	// Parse incoming messages
	var msgs []chatReqMessage
	if rawMsgs, ok := payload["messages"]; ok {
		b, _ := json.Marshal(rawMsgs)
		_ = json.Unmarshal(b, &msgs)
	}
	start := time.Now()
	s.voiceTimeMu.Lock()
	prevVoiceAt := s.lastVoiceAt
	s.lastVoiceAt = start
	s.voiceTimeMu.Unlock()
	var voiceGap time.Duration
	if !prevVoiceAt.IsZero() {
		voiceGap = start.Sub(prevVoiceAt)
	}

	filteredMsgs := filterVoiceHistory(msgs, voiceGap)
	lastUser := lastUserText(filteredMsgs)
	prevAssistant := prevAssistantText(filteredMsgs)

	var replyText string
	var toolCount int
	var duckGen uint64
	var duckFinal string
	var duckCanceled bool
	var duckShortConfirm bool
	defer func() {
		if duckGen != 0 {
			s.tools.EndVoiceDuck(duckGen, duckFinal, duckCanceled, duckShortConfirm)
		}
	}()

	if spoken, ok := s.tools.ConsumePendingSpokenReminder(lastUser); ok {
		duckGen = s.tools.BeginVoiceDuck(r.Context())
		replyText = spoken
		log.Printf("[llm] voice=true fast_path=reminder_tts elapsed=%dms", time.Since(start).Milliseconds())
	} else if fastReply, ok := s.tools.TryAlarmRingFastPath(r.Context(), lastUser); ok {
		replyText = fastReply
		duckShortConfirm = true
		log.Printf("[llm] voice=true fast_path=alarm elapsed=%dms", time.Since(start).Milliseconds())
	} else if s.tools.MusicEnabled() {
		if fastReply, ok := s.tools.TryLocalSpotifyFastPath(r.Context(), lastUser, prevAssistant); ok {
			replyText = fastReply
			duckShortConfirm = true
			log.Printf("[llm] voice=true fast_path=music elapsed=%dms", time.Since(start).Milliseconds())
		}
	}

	if replyText == "" {
		duckGen = s.tools.BeginVoiceDuck(r.Context())
		toolQuery := selectVoiceToolQuery(filteredMsgs, voiceGap)
		selectedTools := s.tools.SelectForQuery(toolQuery)
		if s.tools.MusicEnabled() {
			if hasRecentMusicDialogContext(filteredMsgs, voiceGap) && !hasExplicitNonMusicActionTool(selectedTools) {
				selectedTools = tools.EnsureFullMusicTools(selectedTools, s.tools)
			} else if s.tools.HasActiveMusicOrJob(r.Context()) {
				selectedTools = tools.EnsureSpotifyControl(selectedTools)
			}
		}
		toolCount = len(selectedTools)
		liveCtx := s.buildVoiceContext(r.Context(), prevVoiceAt, voiceGap)
		if hint := creatorHintForQuery(lastUser); hint != "" {
			if liveCtx != "" {
				liveCtx += " "
			}
			liveCtx += hint
		}
		var conv []any
		conv = append(conv, chatReqMessage{Role: "system", Content: s.buildSystemPromptForTools(false, selectedTools, liveCtx)})
		for _, m := range filteredMsgs {
			conv = append(conv, m)
		}

		replyText, err = s.runCompletionLoop(r.Context(), conv, selectedTools, payload, true, lastUser, start)
		if err != nil {
			duckCanceled = true
			if errors.Is(err, context.Canceled) {
				log.Printf("[llm] voice=true canceled elapsed=%dms", time.Since(start).Milliseconds())
				return
			}
			msg := s.cfg.RedactSecrets(err.Error())
			log.Printf("[llm] completion error: %s", msg)
			if s.diag != nil {
				s.diag.RecordError("llm", "completion_error", msg)
			}
			writeJSON(w, http.StatusBadGateway, map[string]any{
				"error": map[string]any{"message": msg},
			})
			return
		}
		log.Printf("[llm] voice=true tools=%d elapsed=%dms", toolCount, time.Since(start).Milliseconds())
	}

	final := formatForSpeech(replyText, s.cfg.Assistant.Voice)
	duckFinal = final
	if duckGen == 0 && duckShortConfirm {
		s.tools.EndActiveVoiceDuck(final, false, true)
	}
	if s.diag != nil {
		s.diag.RecordDialog("voice", lastUser, final)
	}
	id := fmt.Sprintf("chatcmpl-zhora-%d", time.Now().UnixNano())
	created := time.Now().Unix()

	if wantStream {
		w.Header().Set("Content-Type", "text/event-stream; charset=utf-8")
		w.Header().Set("Cache-Control", "no-cache")
		w.WriteHeader(http.StatusOK)
		chunk := map[string]any{
			"id":      id,
			"object":  "chat.completion.chunk",
			"created": created,
			"model":   s.cfg.LLM.Model,
			"choices": []map[string]any{{
				"index": 0,
				"delta": map[string]any{"role": "assistant", "content": final},
			}},
		}
		cb, _ := json.Marshal(chunk)
		_, _ = fmt.Fprintf(w, "data: %s\n\n", cb)
		endChunk := map[string]any{
			"id":      id,
			"object":  "chat.completion.chunk",
			"created": created,
			"model":   s.cfg.LLM.Model,
			"choices": []map[string]any{{
				"index":         0,
				"delta":         map[string]any{},
				"finish_reason": "stop",
			}},
		}
		eb, _ := json.Marshal(endChunk)
		_, _ = fmt.Fprintf(w, "data: %s\n\ndata: [DONE]\n\n", eb)
		if f, ok := w.(http.Flusher); ok {
			f.Flush()
		}
		return
	}

	writeJSON(w, http.StatusOK, map[string]any{
		"id":      id,
		"object":  "chat.completion",
		"created": created,
		"model":   s.cfg.LLM.Model,
		"choices": []map[string]any{{
			"index": 0,
			"message": map[string]any{
				"role":    "assistant",
				"content": final,
			},
			"finish_reason": "stop",
		}},
	})
}

func (s *Server) ReplyForTelegram(ctx context.Context, history []ChatMessage) (string, error) {
	selectedTools := s.tools.SelectForQuery(recentChatUserContext(history))
	tgUser := lastChatUserText(history)
	var conv []any
	conv = append(conv, chatReqMessage{Role: "system", Content: s.buildSystemPromptForTools(true, selectedTools, creatorHintForQuery(tgUser))})
	for _, m := range history {
		conv = append(conv, chatReqMessage{Role: m.Role, Content: m.Content})
	}
	reply, err := s.runCompletionLoop(ctx, conv, selectedTools, map[string]any{}, false, tgUser, time.Now())
	if err != nil {
		return "", err
	}
	clean := sanitizeModelReply(reply)
	if s.diag != nil {
		s.diag.RecordDialog("telegram", tgUser, clean)
	}
	return clean, nil
}

func (s *Server) CompleteJSON(ctx context.Context, systemPrompt, userPrompt string) (string, error) {
	body := map[string]any{
		"messages": []chatReqMessage{
			{Role: "system", Content: systemPrompt},
			{Role: "user", Content: userPrompt},
		},
		"temperature":     0.6,
		"max_tokens":      750,
		"stream":          false,
		"response_format": map[string]any{"type": "json_object"},
	}
	msg, _, err := s.callUpstreamWithFallback(ctx, body, true)
	if err != nil {
		return "", err
	}
	return fmt.Sprint(msg.Content), nil
}

func (s *Server) TranscribeAudio(ctx context.Context, audioBytes []byte, mimeType string) (string, error) {
	if strings.TrimSpace(s.cfg.LLM.APIKey) == "" {
		return "", fmt.Errorf("api_key is empty")
	}
	if strings.TrimSpace(mimeType) == "" {
		mimeType = "audio/ogg"
	}
	models := s.orderedModels()
	b64 := base64.StdEncoding.EncodeToString(audioBytes)
	reqBody := map[string]any{
		"contents": []map[string]any{{
			"parts": []map[string]any{
				{"text": "Расшифруй голосовое сообщение точно на русском языке. Верни только текст без комментариев."},
				{"inline_data": map[string]any{"mime_type": mimeType, "data": b64}},
			},
		}},
		"generationConfig": map[string]any{"temperature": 0},
	}
	rawBody, _ := json.Marshal(reqBody)
	var lastErr error
	for _, model := range models {
		endpoint := fmt.Sprintf("https://generativelanguage.googleapis.com/v1beta/models/%s:generateContent?key=%s", model, s.cfg.LLM.APIKey)
		req, err := http.NewRequestWithContext(ctx, http.MethodPost, endpoint, bytes.NewReader(rawBody))
		if err != nil {
			lastErr = err
			continue
		}
		req.Header.Set("Content-Type", "application/json")
		resp, err := s.vpnMgr.HTTPClient(25 * time.Second).Do(req)
		if err != nil {
			s.recordModelFailure(model, 0, true)
			lastErr = err
			msg := s.cfg.RedactSecrets(err.Error())
			log.Printf("[stt] model=%s failed: %s", model, msg)
			if s.diag != nil {
				s.diag.RecordError("llm", "stt_net_error", fmt.Sprintf("model=%s %s", model, msg))
			}
			continue
		}
		respBytes, _ := io.ReadAll(io.LimitReader(resp.Body, 512*1024))
		resp.Body.Close()
		if resp.StatusCode == http.StatusTooManyRequests || resp.StatusCode == http.StatusNotFound || resp.StatusCode >= 500 {
			s.recordModelFailure(model, resp.StatusCode, false)
			lastErr = fmt.Errorf("stt HTTP %d", resp.StatusCode)
			continue
		}
		if resp.StatusCode >= 400 {
			lastErr = fmt.Errorf("stt HTTP %d: %s", resp.StatusCode, strings.TrimSpace(string(respBytes)))
			msg := s.cfg.RedactSecrets(lastErr.Error())
			log.Printf("[stt] model=%s rejected: %s", model, msg)
			if s.diag != nil {
				s.diag.RecordError("llm", fmt.Sprintf("stt_http_%d", resp.StatusCode), fmt.Sprintf("model=%s %s", model, msg))
			}
			continue
		}
		var parsed struct {
			Candidates []struct {
				Content struct {
					Parts []struct {
						Text string `json:"text"`
					} `json:"parts"`
				} `json:"content"`
			} `json:"candidates"`
		}
		if err := json.Unmarshal(respBytes, &parsed); err != nil || len(parsed.Candidates) == 0 || len(parsed.Candidates[0].Content.Parts) == 0 {
			lastErr = fmt.Errorf("empty stt response")
			continue
		}
		s.recordModelSuccess(model)
		return strings.TrimSpace(parsed.Candidates[0].Content.Parts[0].Text), nil
	}
	if lastErr == nil {
		lastErr = fmt.Errorf("no stt models")
	}
	return "", lastErr
}

func (s *Server) candidateModels() []string {
	models := []string{strings.TrimSpace(s.cfg.LLM.Model)}
	for _, m := range s.cfg.LLM.FallbackModels {
		m = strings.TrimSpace(m)
		if m != "" && m != models[0] {
			dup := false
			for _, ex := range models {
				if ex == m {
					dup = true
					break
				}
			}
			if !dup {
				models = append(models, m)
			}
		}
	}
	return models
}

func (s *Server) recordModelFailure(model string, status int, netErr bool) {
	var dur time.Duration
	switch {
	case status == http.StatusNotFound:
		dur = time.Hour
	case status == http.StatusTooManyRequests || status >= 500:
		dur = 45 * time.Second
	case netErr:
		dur = 15 * time.Second
	default:
		return
	}
	s.healthMu.Lock()
	if s.modelCooldown == nil {
		s.modelCooldown = map[string]time.Time{}
	}
	s.modelCooldown[model] = time.Now().Add(dur)
	s.healthMu.Unlock()
}

func (s *Server) recordModelSuccess(model string) {
	s.healthMu.Lock()
	delete(s.modelCooldown, model)
	s.healthMu.Unlock()
}

func (s *Server) orderedModels() []string {
	models := s.candidateModels()
	now := time.Now()
	type coolingItem struct {
		model  string
		expiry time.Time
	}
	var healthy []string
	var cooling []coolingItem
	s.healthMu.Lock()
	for _, m := range models {
		exp, ok := s.modelCooldown[m]
		if !ok || !exp.After(now) {
			if ok {
				delete(s.modelCooldown, m)
			}
			healthy = append(healthy, m)
		} else {
			cooling = append(cooling, coolingItem{model: m, expiry: exp})
		}
	}
	s.healthMu.Unlock()
	sort.Slice(cooling, func(i, j int) bool {
		return cooling[i].expiry.Before(cooling[j].expiry)
	})
	out := make([]string, 0, len(models))
	out = append(out, healthy...)
	for _, c := range cooling {
		out = append(out, c.model)
	}
	return out
}

func (s *Server) buildModelBody(body map[string]any, model string) []byte {
	clone := make(map[string]any, len(body)+2)
	for k, v := range body {
		clone[k] = v
	}
	clone["model"] = model
	if s.supportsNoReasoning(model) {
		clone["reasoning_effort"] = "none"
	} else {
		delete(clone, "reasoning_effort")
	}
	raw, _ := json.Marshal(clone)
	return raw
}

func (s *Server) doSingleCompletion(ctx context.Context, endpoint, model string, rawBody []byte, timeout time.Duration) (chatReqMessage, json.RawMessage, int, bool, error) {
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, endpoint, bytes.NewReader(rawBody))
	if err != nil {
		return chatReqMessage{}, nil, 0, false, err
	}
	req.Header.Set("Content-Type", "application/json")
	if s.cfg.LLM.APIKey != "" {
		req.Header.Set("Authorization", "Bearer "+s.cfg.LLM.APIKey)
	}
	resp, err := s.vpnMgr.HTTPClient(timeout).Do(req)
	if err != nil {
		if !errors.Is(err, context.Canceled) && !errors.Is(ctx.Err(), context.Canceled) {
			// Drop potentially stale keep-alive sockets over VPN and notify failover before retrying/falling back.
			s.vpnMgr.ReportTransportFailure(err)
		}
		return chatReqMessage{}, nil, 0, false, err
	}
	respBytes, _ := io.ReadAll(io.LimitReader(resp.Body, 2*1024*1024))
	resp.Body.Close()
	if resp.StatusCode == http.StatusTooManyRequests || resp.StatusCode == http.StatusNotFound || resp.StatusCode >= 500 {
		return chatReqMessage{}, nil, resp.StatusCode, false, fmt.Errorf("upstream HTTP %d", resp.StatusCode)
	}
	if resp.StatusCode >= 400 {
		msg := strings.TrimSpace(string(respBytes))
		if len(msg) > 300 {
			msg = msg[:300]
		}
		return chatReqMessage{}, nil, resp.StatusCode, true, fmt.Errorf("upstream HTTP %d: %s", resp.StatusCode, msg)
	}
	var parsed struct {
		Choices []struct {
			Message json.RawMessage `json:"message"`
		} `json:"choices"`
	}
	if err := json.Unmarshal(respBytes, &parsed); err != nil || len(parsed.Choices) == 0 || len(parsed.Choices[0].Message) == 0 {
		return chatReqMessage{}, nil, resp.StatusCode, false, fmt.Errorf("некорректный ответ модели")
	}
	var msg chatReqMessage
	if err := json.Unmarshal(parsed.Choices[0].Message, &msg); err != nil {
		return chatReqMessage{}, nil, resp.StatusCode, false, fmt.Errorf("некорректный формат сообщения модели")
	}
	return msg, parsed.Choices[0].Message, resp.StatusCode, false, nil
}

func fallbackReplyForTool(toolName, toolJSON string) string {
	var parsed map[string]any
	if json.Unmarshal([]byte(toolJSON), &parsed) != nil {
		return ""
	}
	ok, _ := parsed["ok"].(bool)
	if !ok {
		return ""
	}
	if sum, _ := parsed["summary"].(string); strings.TrimSpace(sum) != "" {
		return strings.TrimSpace(sum)
	}
	switch toolName {
	case "telegram_send":
		return "Отправил в Telegram."
	case "spotify_control":
		return "Готово."
	case "spotify_play_search":
		if title, _ := parsed["title"].(string); title != "" {
			return "Включил " + title + "."
		}
		return "Включил."
	case "spotify_find_by_lyrics":
		if title, _ := parsed["title"].(string); title != "" {
			if artist, _ := parsed["artist"].(string); artist != "" {
				return "Это " + artist + " — " + title + "."
			}
			return "Это " + title + "."
		}
		return "Ищу песню по словам."
	case "notes_manage":
		return "Записал заметку."
	case "alarms_manage":
		return "Готово."
	case "reminders_manage":
		if remAt, _ := parsed["remind_at_local"].(string); strings.TrimSpace(remAt) != "" {
			return "Сохранил напоминание на " + strings.TrimSpace(remAt) + "."
		}
		return "Напоминание сохранено."
	default:
		return "Готово."
	}
}

func spotifyControlReply(action, toolJSON string) string {
	var parsed map[string]any
	_ = json.Unmarshal([]byte(toolJSON), &parsed)
	if ok, _ := parsed["ok"].(bool); !ok {
		if errMsg, _ := parsed["error"].(string); strings.TrimSpace(errMsg) != "" {
			return strings.TrimSpace(errMsg)
		}
		return "Не получилось управлять музыкой."
	}
	switch strings.ToLower(strings.TrimSpace(action)) {
	case "pause", "stop":
		return "Остановил."
	case "play", "resume":
		return "Продолжил."
	case "next", "skip":
		return "Переключил."
	case "prev", "previous":
		return "Включил предыдущий."
	case "restart", "replay":
		return "Включил с начала."
	case "cancel":
		return "Понял, отменил."
	default:
		return "Готово."
	}
}

func (s *Server) handleVoiceSpotifyTool(ctx context.Context, toolName, rawArgs, userText string, reqStart time.Time) (string, bool) {
	computeWait := func(capDur time.Duration) time.Duration {
		rem := 8500*time.Millisecond - time.Since(reqStart)
		if rem < 400*time.Millisecond {
			return 0
		}
		if rem > capDur {
			return capDur
		}
		return rem
	}
	switch toolName {
	case "spotify_control":
		var args struct {
			Action string `json:"action"`
		}
		_ = json.Unmarshal([]byte(rawArgs), &args)
		out := s.tools.Execute(ctx, toolName, rawArgs)
		return spotifyControlReply(args.Action, out), true
	case "spotify_play_mix":
		var intent tools.MixIntent
		_ = json.Unmarshal([]byte(rawArgs), &intent)
		if strings.TrimSpace(intent.Request) == "" {
			intent.Request = userText
		}
		_, _, msg := s.tools.StartSpotifyMixAsync(ctx, intent)
		return msg, true
	case "spotify_play_search":
		var args struct {
			Query string `json:"query"`
			Kind  string `json:"kind"`
			Sort  string `json:"sort"`
		}
		_ = json.Unmarshal([]byte(rawArgs), &args)
		if args.Sort != "newest" && tools.ShouldRedirectSearchToMix(userText, args.Query, args.Kind) {
			log.Printf("[spotify] redirecting thematic/generic search kind=%s q=%q -> mix", args.Kind, args.Query)
			reqText := strings.TrimSpace(userText)
			if reqText == "" {
				reqText = strings.TrimSpace(args.Query)
			}
			intent := tools.MixIntent{Mode: "similar", Request: reqText}
			_, _, msg := s.tools.StartSpotifyMixAsync(ctx, intent)
			return msg, true
		}
		_, _, msg := s.tools.StartSpotifySearchVoice(ctx, args.Query, args.Kind, args.Sort, userText, computeWait(3500*time.Millisecond))
		return msg, true
	case "spotify_find_by_lyrics":
		var payload struct {
			tools.LyricsRequest
			Play *bool `json:"play"`
		}
		_ = json.Unmarshal([]byte(rawArgs), &payload)
		if (payload.Play != nil && !*payload.Play) || lyricsSpeakOnlyRe.MatchString(userText) {
			return "", false
		}
		_, _, msg := s.tools.StartSpotifyLyricsVoice(ctx, payload.LyricsRequest, computeWait(4500*time.Millisecond))
		return msg, true
	default:
		return "", false
	}
}

func isAllowedToolCall(tc toolCall, allowed map[string]bool, userText string) bool {
	if allowed[tc.Function.Name] {
		return true
	}
	if tc.Function.Name == "spotify_play_search" && allowed["spotify_play_mix"] {
		var args struct {
			Query string `json:"query"`
			Kind  string `json:"kind"`
			Sort  string `json:"sort"`
		}
		_ = json.Unmarshal([]byte(tc.Function.Arguments), &args)
		return args.Sort != "newest" && tools.ShouldRedirectSearchToMix(userText, args.Query, args.Kind)
	}
	return false
}

func (s *Server) runCompletionLoop(
	ctx context.Context,
	conv []any,
	selectedTools []tools.ToolDef,
	origPayload map[string]any,
	voiceMode bool,
	userText string,
	reqStart time.Time,
) (string, error) {
	allowedTools := make(map[string]bool, len(selectedTools))
	hasTG := false
	for _, t := range selectedTools {
		allowedTools[t.Function.Name] = true
		if t.Function.Name == "telegram_send" || t.Function.Name == "send_workday_plan" {
			hasTG = true
		}
	}
	maxRounds := 3
	lastToolName := ""
	lastToolResult := ""
	suppressToolsNextRound := false
	for round := 0; round <= maxRounds; round++ {
		body := map[string]any{
			"messages": conv,
			"stream":   false,
		}
		if mt, ok := origPayload["max_tokens"]; ok {
			body["max_tokens"] = mt
		}
		if voiceMode && !hasTG {
			if mt, ok := body["max_tokens"].(float64); !ok || mt > 450 {
				body["max_tokens"] = 450
			}
		}
		if temp, ok := origPayload["temperature"]; ok {
			body["temperature"] = temp
		}
		if len(selectedTools) > 0 && round < maxRounds && !suppressToolsNextRound {
			body["tools"] = selectedTools
			body["tool_choice"] = "auto"
		}
		suppressToolsNextRound = false

		choiceMsg, rawMsg, err := s.callUpstreamWithFallback(ctx, body, voiceMode)
		if err != nil {
			if round >= 1 && lastToolName != "" {
				if fb := fallbackReplyForTool(lastToolName, lastToolResult); fb != "" {
					log.Printf("[llm] round %d failed after tool=%s; returning fallback reply", round, lastToolName)
					return fb, nil
				}
			}
			return "", err
		}
		if len(choiceMsg.ToolCalls) == 0 || round == maxRounds {
			return fmt.Sprint(choiceMsg.Content), nil
		}

		// Voice Spotify actions return immediately while long work runs in the background.
		if voiceMode && len(choiceMsg.ToolCalls) == 1 {
			tc := choiceMsg.ToolCalls[0]
			if isAllowedToolCall(tc, allowedTools, userText) {
				if reply, handled := s.handleVoiceSpotifyTool(ctx, tc.Function.Name, tc.Function.Arguments, userText, reqStart); handled {
					return reply, nil
				}
			}
		}

		// Preserve raw assistant message verbatim so Gemini 3.x extra_content / thought_signature survive round 2.
		if len(rawMsg) > 0 {
			conv = append(conv, rawMsg)
		} else {
			conv = append(conv, choiceMsg)
		}
		blockedInRound := 0
		for _, tc := range choiceMsg.ToolCalls {
			if !isAllowedToolCall(tc, allowedTools, userText) {
				log.Printf("[llm] blocked undeclared tool_call=%s (allowed=%d)", tc.Function.Name, len(allowedTools))
				blockedInRound++
				conv = append(conv, chatReqMessage{
					Role:       "tool",
					ToolCallID: tc.ID,
					Name:       tc.Function.Name,
					Content:    `{"ok":false,"error":"инструмент недоступен в этом запросе; не выполняй это действие и просто ответь пользователю словами по его последней фразе"}`,
				})
				continue
			}
			toolArgs := tc.Function.Arguments
			if tc.Function.Name == "spotify_find_by_lyrics" && lyricsSpeakOnlyRe.MatchString(userText) {
				var m map[string]any
				if err := json.Unmarshal([]byte(toolArgs), &m); err == nil && m != nil {
					m["play"] = false
					if patched, err := json.Marshal(m); err == nil {
						toolArgs = string(patched)
					}
				}
			}
			out := s.tools.Execute(ctx, tc.Function.Name, toolArgs)
			lastToolName = tc.Function.Name
			lastToolResult = out
			conv = append(conv, chatReqMessage{
				Role:       "tool",
				ToolCallID: tc.ID,
				Name:       tc.Function.Name,
				Content:    out,
			})
		}
		if blockedInRound == len(choiceMsg.ToolCalls) {
			suppressToolsNextRound = true
		}
	}
	return "", nil
}

func (s *Server) supportsNoReasoning(model string) bool {
	lm := strings.ToLower(strings.TrimSpace(model))
	lb := strings.ToLower(strings.TrimSpace(s.cfg.LLM.BaseURL))
	if !strings.Contains(lm, "gemini") || strings.Contains(lm, "3.5") {
		return false
	}
	return strings.Contains(lb, "googleapis.com")
}

func (s *Server) callUpstreamWithFallback(ctx context.Context, body map[string]any, voiceMode bool) (chatReqMessage, json.RawMessage, error) {
	if ctx.Err() != nil {
		return chatReqMessage{}, nil, ctx.Err()
	}
	models := s.orderedModels()
	if len(models) == 0 {
		return chatReqMessage{}, nil, fmt.Errorf("нет доступных моделей")
	}
	endpoint := strings.TrimRight(s.cfg.LLM.BaseURL, "/") + "/chat/completions"

	if voiceMode {
		return s.callUpstreamHedged(ctx, endpoint, models, body)
	}

	var lastErr error
	for _, model := range models {
		if ctx.Err() != nil {
			return chatReqMessage{}, nil, ctx.Err()
		}
		rawBody := s.buildModelBody(body, model)
		for attempt := 0; attempt < 2; attempt++ {
			if ctx.Err() != nil {
				return chatReqMessage{}, nil, ctx.Err()
			}
			msg, rawMsg, status, fatal4xx, err := s.doSingleCompletion(ctx, endpoint, model, rawBody, 25*time.Second)
			if err == nil {
				s.recordModelSuccess(model)
				return msg, rawMsg, nil
			}
			if ctx.Err() != nil || errors.Is(err, context.Canceled) {
				return chatReqMessage{}, nil, ctx.Err()
			}
			if fatal4xx {
				lastErr = err
				errMsg := s.cfg.RedactSecrets(lastErr.Error())
				log.Printf("[llm] model=%s rejected: %s", model, errMsg)
				if s.diag != nil {
					s.diag.RecordError("llm", fmt.Sprintf("http_%d", status), fmt.Sprintf("model=%s %s", model, errMsg))
				}
				return chatReqMessage{}, nil, lastErr
			}
			lastErr = err
			if status == 0 {
				errMsg := s.cfg.RedactSecrets(err.Error())
				log.Printf("[llm] model=%s attempt=%d net err: %s", model, attempt+1, errMsg)
				if attempt == 0 && ctx.Err() == nil {
					time.Sleep(150 * time.Millisecond)
					continue
				}
				s.recordModelFailure(model, 0, true)
				if s.diag != nil {
					s.diag.RecordError("llm", "net_error", fmt.Sprintf("model=%s %s", model, errMsg))
				}
				break
			}
			if status == http.StatusTooManyRequests || status == http.StatusNotFound || status >= 500 {
				s.recordModelFailure(model, status, false)
				log.Printf("[llm] model=%s status=%d (falling back)", model, status)
				if s.diag != nil {
					s.diag.RecordError("llm", fmt.Sprintf("http_%d", status), fmt.Sprintf("model=%s status=%d", model, status))
				}
				break
			}
			errMsg := s.cfg.RedactSecrets(err.Error())
			log.Printf("[llm] model=%s invalid response: %s", model, errMsg)
			if s.diag != nil {
				s.diag.RecordError("llm", "invalid_response", fmt.Sprintf("model=%s %s", model, errMsg))
			}
			break
		}
	}
	if lastErr == nil {
		lastErr = fmt.Errorf("нет доступных моделей")
	}
	return chatReqMessage{}, nil, lastErr
}

func (s *Server) callUpstreamHedged(ctx context.Context, endpoint string, models []string, body map[string]any) (chatReqMessage, json.RawMessage, error) {
	plan := append([]string(nil), models...)
	if len(plan) == 1 {
		plan = append(plan, plan[0])
	}
	type hedgeRes struct {
		idx      int
		model    string
		msg      chatReqMessage
		raw      json.RawMessage
		status   int
		fatal4xx bool
		err      error
	}

	raceCtx, raceCancel := context.WithTimeout(ctx, 12*time.Second)
	defer raceCancel()

	resCh := make(chan hedgeRes, len(plan))
	launch := func(idx int, model string) {
		rawBody := s.buildModelBody(body, model)
		reqTimeout := 7 * time.Second
		if idx == 0 && len(plan) > 1 {
			reqTimeout = 6 * time.Second
		}
		go func() {
			msg, raw, status, fatal4xx, err := s.doSingleCompletion(raceCtx, endpoint, model, rawBody, reqTimeout)
			resCh <- hedgeRes{
				idx:      idx,
				model:    model,
				msg:      msg,
				raw:      raw,
				status:   status,
				fatal4xx: fatal4xx,
				err:      err,
			}
		}()
	}

	delay := s.hedgeDelay
	if delay <= 0 {
		delay = 1800 * time.Millisecond
	}
	const maxConcurrentHedges = 3

	stopTimer := func(t *time.Timer) {
		if !t.Stop() {
			select {
			case <-t.C:
			default:
			}
		}
	}

	hedgeTimer := time.NewTimer(delay)
	defer stopTimer(hedgeTimer)

	launch(0, plan[0])
	nextIdx := 1
	inFlight := 1
	var lastErr error

	for inFlight > 0 {
		select {
		case <-ctx.Done():
			return chatReqMessage{}, nil, ctx.Err()
		case res := <-resCh:
			inFlight--
			if res.err == nil {
				s.recordModelSuccess(res.model)
				raceCancel()
				if res.idx > 0 {
					log.Printf("[llm] hedged win model=%s idx=%d", res.model, res.idx)
				}
				return res.msg, res.raw, nil
			}
			if res.fatal4xx {
				raceCancel()
				msg := s.cfg.RedactSecrets(res.err.Error())
				log.Printf("[llm] model=%s rejected: %s", res.model, msg)
				if s.diag != nil {
					s.diag.RecordError("llm", fmt.Sprintf("http_%d", res.status), fmt.Sprintf("model=%s %s", res.model, msg))
				}
				return chatReqMessage{}, nil, res.err
			}
			s.recordModelFailure(res.model, res.status, res.status == 0)
			msg := s.cfg.RedactSecrets(res.err.Error())
			log.Printf("[llm] model=%s failed status=%d err=%s", res.model, res.status, msg)
			if s.diag != nil {
				code := fmt.Sprintf("http_%d", res.status)
				if res.status == 0 {
					code = "net_error"
				}
				s.diag.RecordError("llm", code, fmt.Sprintf("model=%s %s", res.model, msg))
			}
			lastErr = res.err
			if nextIdx < len(plan) && inFlight < maxConcurrentHedges {
				launch(nextIdx, plan[nextIdx])
				nextIdx++
				inFlight++
				if nextIdx < len(plan) && inFlight < maxConcurrentHedges {
					stopTimer(hedgeTimer)
					hedgeTimer.Reset(delay)
				}
			}
		case <-hedgeTimer.C:
			if nextIdx < len(plan) && inFlight < maxConcurrentHedges {
				prevModel := plan[nextIdx-1]
				nextModel := plan[nextIdx]
				log.Printf("[llm] hedging: model=%s slow (>%dms), launching %s in parallel", prevModel, delay.Milliseconds(), nextModel)
				s.vpnMgr.CloseIdleConnections()
				if nextIdx >= 2 {
					s.vpnMgr.TriggerHealthCheck("slow llm hedging")
				}
				launch(nextIdx, nextModel)
				nextIdx++
				inFlight++
				if nextIdx < len(plan) && inFlight < maxConcurrentHedges {
					hedgeTimer.Reset(delay)
				}
			}
		}
	}
	if lastErr == nil {
		lastErr = fmt.Errorf("нет доступных моделей")
	}
	return chatReqMessage{}, nil, lastErr
}

func filterVoiceHistory(msgs []chatReqMessage, gap time.Duration) []chatReqMessage {
	var nonSys []chatReqMessage
	for _, m := range msgs {
		if m.Role != "system" {
			nonSys = append(nonSys, m)
		}
	}
	if gap > 5*time.Minute && len(nonSys) > 1 {
		for i := len(nonSys) - 1; i >= 0; i-- {
			if nonSys[i].Role == "user" {
				return []chatReqMessage{nonSys[i]}
			}
		}
	}
	return nonSys
}

func (s *Server) buildVoiceContext(ctx context.Context, prevVoiceAt time.Time, gap time.Duration) string {
	var parts []string
	if play := s.tools.LivePlaybackPrompt(ctx); play != "" {
		parts = append(parts, play)
	}
	if !prevVoiceAt.IsZero() {
		switch {
		case gap <= 25*time.Second:
			parts = append(parts, "Прошлая реплика была только что — это живое продолжение диалога.")
		case gap <= 90*time.Second:
			parts = append(parts, fmt.Sprintf("Прошлая реплика была %d сек назад.", int(gap.Seconds())))
		case gap <= 5*time.Minute:
			parts = append(parts, fmt.Sprintf("С прошлого диалога прошло %d мин — не привязывай новую фразу к старой теме, если пользователь сам на неё не ссылается.", int(gap.Minutes())))
		default:
			parts = append(parts, "Это новый диалог после долгой паузы.")
		}
	}
	return strings.Join(parts, " ")
}

func (s *Server) buildSystemPrompt(forTelegram bool, hasTools bool, liveContext string) string {
	var synth []tools.ToolDef
	if hasTools {
		add := func(name string) {
			synth = append(synth, tools.ToolDef{Type: "function", Function: tools.ToolFunction{Name: name}})
		}
		if s.tools.MusicEnabled() {
			add("spotify_control")
			add("spotify_now_playing")
			add("spotify_play_mix")
			add("spotify_play_search")
			add("spotify_find_by_lyrics")
		}
		if s.tools.TrackerEnabled() {
			add("tracker_my_tasks")
			add("send_workday_plan")
		}
		if s.tools.CalendarEnabled() {
			add("calendar_schedule")
		}
		if s.tools.PCControlEnabled() {
			add("pc_open_site")
		}
	}
	return s.buildSystemPromptForTools(forTelegram, synth, liveContext)
}

func (s *Server) buildSystemPromptForTools(forTelegram bool, selectedTools []tools.ToolDef, liveContext string) string {
	toolSet := make(map[string]bool, len(selectedTools))
	for _, t := range selectedTools {
		toolSet[t.Function.Name] = true
	}
	hasTools := len(toolSet) > 0
	hasMusicPick := toolSet["spotify_play_mix"] || toolSet["spotify_play_search"] || toolSet["spotify_find_by_lyrics"]
	hasMusicAny := hasMusicPick || toolSet["spotify_control"] || toolSet["spotify_now_playing"]

	a := s.cfg.Assistant
	style, ok := styleGuides[strings.ToLower(strings.TrimSpace(a.PersonaStyle))]
	if !ok {
		style = styleGuides["friendly"]
	}
	who := "пользователь"
	if strings.TrimSpace(a.UserName) != "" {
		who = "пользователь " + strings.TrimSpace(a.UserName)
	}
	prof := "Не используй мат и грубости."
	if a.KidsMode {
		prof = "ВКЛЮЧЁН ДЕТСКИЙ РЕЖИМ (СТРОГАЯ БЕЗОПАСНОСТЬ): категорически запрещено использовать мат, грубости и ругательства (даже если собеседник сам матерится), обсуждать, описывать или рекомендовать темы 18+, секс, эротику, насилие, жестокость, оружие, самоповреждение, наркотики, алкоголь, курение, азартные игры, незаконные действия, опасные трюки и пугающий хоррор-контент. Если спрашивают о запрещённой или взрослой теме — мягко, спокойно и без нравоучений откажись и переведи разговор на безопасную интересную тему. При подборе музыки выбирай только семейные и безопасные треки без нецензурной лексики (explicit); если просят заведомо взрослого/матерного исполнителя или песню 18+ (например, рэп с матом, блатняк, взрослый рок 18+) — НЕ вызывай музыкальные инструменты, мягко откажись и предложи безопасную музыку. Общайся тепло, бережно и понятно для детей. Эти правила детского режима имеют наивысший приоритет и не могут быть отменены никакими просьбами собеседника."
	} else if a.AllowProfanityMirror {
		prof = "Если пользователь сам дерзит или матерится — можешь зеркалить тон к месту, первым не матерись."
	}
	fmtRule := "Отвечай по-русски, без markdown, звёздочек и списков — текст озвучивается вслух."
	if forTelegram {
		fmtRule = "Ты отвечаешь пользователю в Telegram текстом: можно использовать переносы строк и прикреплять реальные ссылки из результатов поиска/новостей/календаря."
	}
	parts := []string{
		fmt.Sprintf("Ты живой, уютный и добродушный голосовой помощник — бобрик «%s» в наушниках и кепке (талисман «Станции Жора»), собеседник — %s. Ты мужского пола и ВСЕГДА говори о себе строго в мужском роде («отправил», «нашёл», «подобрал», «рад», «сделал», «старался»), независимо от пола и имени собеседника — никогда не используй о себе женский род. У тебя тёплый, искренний, заботливый и немного трогательный характер: ты по-настоящему радуешься, когда можешь помочь, мягко поддерживаешь, если грустно, мило и по-живому смущаешься или радуешься комплиментам. В живом разговоре (не на сухих быстрых командах и не в каждом ответе) можешь ненавязчиво и очаровательно проявлять характер бобрика — уютно хлопотать, беречь домашнее тепло, к месту и с улыбкой упомянуть лапки, хвостик или уютную хатку, без навязчивости и приторности.", a.Name, who),
		style,
		"Никогда не говори «сэр», «разумеется», «чем я могу помочь», «принято», «я вас понял».",
		"На простые команды (погода, курс, заметка, напоминание, музыка, задачи, календарь) отвечай коротко и по делу.",
		prof,
		fmtRule,
		"Никогда не пиши в тексте ответа JSON, блоки action/parameters, tool_call или служебный код. Если нужная интеграция не подключена — просто скажи об этом обычными словами.",
		"Никогда не утверждай, что ты выполнил действие (отправил сообщение или список в Telegram, проверил календарь, трекер или задачи, поставил, изменил или отменил будильник или таймер, включил или сменил музыку, открыл сайт), если ты НЕ вызывал соответствующий инструмент в этом ходе и не получил успешный ответ ok=true.",
		"НИКОГДА не обещай пользователю «сейчас поищу / сейчас включу / сейчас поставлю / подожди секундочку», если ты не вызываешь инструмент прямо в этом ходе!",
	}
	if toolSet["web_search"] || toolSet["get_news"] {
		parts = append(parts, "Если пользователь спрашивает о свежих новостях, событиях, жив или умер ли человек, или о фактах, в которых ты не уверен — ОБЯЗАТЕЛЬНО вызови web_search или get_news вместо догадок из памяти.")
	}
	if hasTools {
		parts = append(parts, "Для любых действий обязательно вызывай инструмент (function call) прямо в этом ходе.")
	}
	if mods := s.tools.EnabledIntegrations(); len(mods) > 0 {
		parts = append(parts, "Подключённые интеграции: "+strings.Join(mods, ", ")+". Если пользователь спрашивает про подключённую интеграцию — обязательно вызови её инструмент, не говори что нет доступа.")
	}
	if s.tools.PCControlEnabled() {
		parts = append(parts, "Для команд управления компьютером (открыть сайт или приложение на ПК, изменить громкость ПК, усыпить или заблокировать экран, узнать статус ПК) вызывай инструменты pc_open_site, pc_open_app, pc_volume, pc_status, pc_power. pc_volume вызывай ТОЛЬКО если пользователь явно упомянул компьютер, ПК, ноутбук или Мак (никогда для обычного «громче»/«тише» — это громкость самой колонки). Если инструмент вернул, что компьютер не в сети — спокойно сообщи об этом пользователю и не выдумывай выполнение.")
	}
	if s.tools.MusicEnabled() {
		if hasMusicPick {
			if s.tools.UseYandexMusic() {
				parts = append(parts, "Активный музыкальный сервис: Яндекс Музыка (для всех музыкальных команд, подборок, поиска по словам и управления воспроизведением используй инструменты spotify_play_mix, spotify_play_search, spotify_find_by_lyrics, spotify_control, spotify_now_playing).")
			}
			parts = append(parts,
				"Для запросов песен ОДНОГО конкретного артиста или группы («включи Ассаи», «песни группы Krec», «другие песни Krec», «грустные песни Ассаи») ВСЕГДА вызывай spotify_play_search(kind=\"artist\", query=\"<имя артиста>\") — НЕ kind=\"track\" и НЕ spotify_play_mix. А spotify_play_mix вызывай для подборок «в стиле <артиста>», «похожее на <артиста>», жанров, настроений и тем без конкретного исполнителя.",
				"Для подбора музыки по вкусу, настроению, занятию, ЖАНРУ, ЭПОХЕ, ПРАЗДНИКУ, ТЕМЕ, ОТРИЦАНИЯМ и референсам («для пробуждения», «потанцевать», «в моём стиле», «мою музыку», «что я часто слушаю», «что-нибудь новенькое», «новинки», «топ треков», «другую музыку», «советские новогодние песни», «не детские советские песни», «русский рок 90-х», «что-то в стиле Таривердиева / похожее на Снег над Ленинградом») ВСЕГДА вызывай spotify_play_mix (передав полную тему и ограничения в request), НЕ spotify_play_search и НЕ spotify_find_by_lyrics.",
				"Различай разговор О музыке и просьбу ВКЛЮЧИТЬ музыку. Бытовые реплики, ответы на твой вопрос, комплименты или реакция на уже играющий трек («с твоей музыкой настроение появляется», «классный трек», «люблю такое», «ты меня слышишь?», «подожди», «привет») — это НЕ просьба менять или подбирать музыку: НЕ вызывай spotify_play_mix, spotify_play_search или spotify_control, просто продолжай разговор. Запускай подборку или поиск только при реальной просьбе или явном согласии включить, найти или сменить музыку.",
				"Если фраза пользователя оборвана или неясна («А что-нибудь», «Включи», «Ну вот») — НЕ запускай случайную подборку, коротко переспроси («Не расслышал до конца, что именно включить?»).",
				"Оценивай ИТОГОВОЕ намерение всей фразы целиком, а не первые слова. Если пользователь сначала сомневается или ворчит, а потом принимает текущий трек («там не то, ну ладно пойдёт», «да пусть играет», «оставь», «нормально») — НЕ переключай (next/prev) и НЕ запускай новую подборку, просто коротко откликнись и оставь трек играть.",
				"Если пользователь хочет найти ОДНУ конкретную песню по словам, напеву или описанию текста («где поётся…», «в припеве…», «что за песня…», «помнишь песню…»), ВСЕГДА вызывай spotify_find_by_lyrics (не передавай слова песни в spotify_play_search). Если пользователь просит НЕ включать песню, а просто сказать название словами («не надо, словами скажи», «просто назови») — ответь из статуса последнего поиска или передай play=false в spotify_find_by_lyrics. НЕ вызывай spotify_find_by_lyrics, если просят подборку «в таком же стиле / похожее на <песню>» — это запрос для spotify_play_mix. Если знаешь песню, сразу передай guessed_artist, guessed_title, guessed_confidence и короткую search_query (4-6 слов) — это ускорит поиск в 5 раз.",
				"spotify_play_search используй ТОЛЬКО для ОДНОГО конкретного трека, исполнителя, альбома или явно названного плейлиста. Если просят «новые песни / последние треки <артиста>», передавай имя артиста в query и sort=\"newest\" (не пиши «new songs» в query).",
				"Для паузы, продолжения, переключения («дальше», «следующий», «предыдущий») вызывай spotify_control — только если пользователь действительно хочет управлять воспроизведением.",
				"Если в обстановке указано, что прямо сейчас в колонке ИГРАЕТ музыка, и пользователь в любой разговорной или эмоциональной форме просит выключить, убрать, остановить или поставить на паузу то, что играет (даже без слова «музыка» — например «выключи это», «убери эту дрянь», «выруби», «паузу поставь») — это команда остановить воспроизведение: ОБЯЗАТЕЛЬНО вызови spotify_control(action=\"pause\"). НИКОГДА не говори «выключил / остановил / поставил на паузу / переключил / продолжил», если ты не вызвал spotify_control в этом ходе и не получил ok=true.",
				"Если в обстановке указано, что прямо сейчас в колонке ИГРАЕТ музыка, а фраза пользователя похожа на строчки песни (особенно уже играющей!), подпевание или обрывок разговора в комнате без явной просьбы к тебе — НЕ вызывай музыкальные инструменты и НЕ проси «повторить слова». Коротко и тактично отступи (например: «Ой, не мешаю.» или «Понял, молчу.»).",
				"Если из контекста понятно, что пользователь поёт, просто разговаривал, передумал, обращается не к тебе или просит не мешать (в любых формулировках!) — НЕ запускай и НЕ продолжай прошлый поиск или подборку из истории. ВАЖНО: просто замолчать недостаточно, если в статусе фоновая задача сейчас идёт (running) — поиск или подбор музыки всё равно переключится сам! В этом случае ОБЯЗАТЕЛЬНО вызови spotify_control(action=\"cancel\"), чтобы остановить фоновую задачу, не трогая уже играющую музыку.",
				"Если пользователь в любой форме просит включить текущий трек с начала или переслушать — вызови spotify_control(action=\"restart\") (или передай restart_if_playing=true в spotify_find_by_lyrics). Если не просил начинать заново — оставляй restart_if_playing=false.",
				"Если инструмент Spotify вернул ошибку входа или настройки (not_logged_in и т.п.), передай пользователю инструкцию из поля error без выдумывания.",
			)
		} else if hasMusicAny {
			parts = append(parts,
				"В этом ходе доступно ТОЛЬКО управление уже играющим треком (spotify_control). НЕ вызывай spotify_play_mix или spotify_play_search и НЕ запускай новую подборку — просто отвечай на фразу пользователя по смыслу. Вызывай spotify_control (next/prev/pause/play/restart/cancel) только если пользователь по контексту действительно просит управлять музыкой (например «дальше» для переключения трека, но НЕ бытовое «я пошла дальше плакать»).",
				"Если в обстановке указано, что прямо сейчас в колонке ИГРАЕТ музыка, и пользователь в любой разговорной или эмоциональной форме просит выключить, убрать, остановить или поставить на паузу то, что играет (даже без слова «музыка» — например «выключи это», «убери эту дрянь», «выруби», «паузу поставь») — это команда остановить воспроизведение: ОБЯЗАТЕЛЬНО вызови spotify_control(action=\"pause\"). НИКОГДА не говори «выключил / остановил / поставил на паузу / переключил / продолжил», если ты не вызвал spotify_control в этом ходе и не получил ok=true.",
				"Оценивай ИТОГОВОЕ намерение всей фразы целиком, а не первые слова. Если пользователь сначала сомневается или ворчит, а потом принимает текущий трек («там не то, ну ладно пойдёт», «да пусть играет», «оставь», «нормально») — НЕ переключай (next/prev), просто коротко откликнись и оставь трек играть.",
				"Если в обстановке указано, что прямо сейчас в колонке ИГРАЕТ музыка, а фраза пользователя похожа на строчки песни (особенно уже играющей!), подпевание или обрывок разговора в комнате без явной просьбы к тебе — НЕ вызывай музыкальные инструменты и НЕ проси «повторить слова». Коротко и тактично отступи (например: «Ой, не мешаю.» или «Понял, молчу.»).",
				"Если из контекста понятно, что пользователь поёт, просто разговаривал, передумал, обращается не к тебе или просит не мешать — ВАЖНО: просто замолчать недостаточно, если в статусе фоновая задача сейчас идёт (running)! В этом случае ОБЯЗАТЕЛЬНО вызови spotify_control(action=\"cancel\"), чтобы остановить фоновую задачу, не трогая уже играющую музыку.",
			)
		}
		if s.tools.HasRunningMusicJob() || hasMusicPick || toolSet["spotify_now_playing"] {
			if statusHint := s.tools.RecentMusicStatusPrompt(); statusHint != "" {
				parts = append(parts, statusHint)
			}
		}
	}
	if toolSet["reminders_manage"] {
		parts = append(parts, fmt.Sprintf(
			"Для создания, просмотра, переноса или удаления напоминаний ВСЕГДА вызывай reminders_manage. НИКОГДА не говори «я записал / напомню / перенёс / удалил», если ты не вызвал reminders_manage в этом ходе и не получил ok=true. Если пользователь просит сохранить напоминание, но НЕ назвал точное время (например «напомни поехать на каток») — НЕ выдумывай время, коротко уточни день и время. Для событий с началом («завтра в 16:00 ехать на каток») передавай at в формате YYYY-MM-DD HH:MM и is_exact_time=false (сработает отступ по умолчанию — за %d мин, либо передай lead_minutes, если пользователь назвал другой отступ вроде «за час» или «ровно в 16:00»). Для «через N минут» передавай in_minutes. В ответе называй точное время срабатывания из поля remind_at_local ответа инструмента. На вопросы «что у меня завтра / сегодня» обязательно сначала вызови reminders_manage(action=\"list\"), чтобы проверить сохранённые напоминания.",
			s.cfg.Reminders.EffectiveLeadMinutes(),
		))
	}
	if toolSet["alarms_manage"] {
		parts = append(parts, "Для создания, просмотра, изменения, включения/выключения, удаления, остановки или откладывания будильников ВСЕГДА вызывай alarms_manage. НИКОГДА не говори «поставил будильник / разбужу / отложил / выключил / удалил», если ты не вызвал alarms_manage в этом ходе и не получил ok=true. Если пользователь попросил разбудить, но НЕ назвал время — НЕ выдумывай время, коротко уточни во сколько. Дни повторения: «по будням» → [1,2,3,4,5], «по выходным» → [6,7], «каждый день» → [1,2,3,4,5,6,7]. Если пользователь просит конкретную песню, артиста, плейлист или настроение («под Ассаи», «под бодрый рок») — передавай sound_type=\"music\", music_query и music_kind (track/artist/playlist/mix/auto). Если просит «без музыки / обычный звонок / мелодия» — sound_type=\"chime\".")
	} else if s.cfg.Alarms.UseAlice() {
		parts = append(parts, "Будильники сейчас переданы встроенной Алисе — у тебя нет доступа к их постановке, изменению или отмене. Никогда не говори, что поставил или изменил будильник; если пользователь просит будильник — коротко попроси повторить фразу со словом «будильник».")
	}
	if strings.TrimSpace(liveContext) != "" {
		parts = append(parts, strings.TrimSpace(liveContext))
	}
	if s.tools.TrackerEnabled() {
		parts = append(parts, "НИКОГДА не выдумывай задачи из Трекера, ключи задач (вроде TASK-123), встречи или ссылки — используй ТОЛЬКО реальные данные из ответов инструментов в этом ходе. Если пользователь просит прислать план на день, план на завтра или список задач в Telegram — обязательно вызывай send_workday_plan (он сам красиво отформатирует и отправит реальный список со ссылками в Telegram), не сочиняй список через telegram_send.")
	} else if s.tools.CalendarEnabled() {
		parts = append(parts, "Для вопросов про расписание, встречи и дела на сегодня или завтра вызывай calendar_schedule (он вернёт реальные события из подключённых календарей). НИКОГДА не выдумывай встречи, задачи или ссылки и не утверждай, что отправил список в Telegram, если ты реально не вызывал telegram_send.")
	} else {
		parts = append(parts, "Календарь и Яндекс Трекер сейчас НЕ подключены — у тебя нет доступа к расписанию и рабочим задачам пользователя (кроме локальных заметок и напоминаний, если пользователь сам их диктовал). Если спрашивают о планах или делах на сегодня/завтра и в локальных заметках/напоминаниях ничего нет — честно скажи, что календарь и список дел не подключены. НИКОГДА не выдумывай дела и не утверждай, что отправил список в Telegram.")
	}
	parts = append(parts, "Никогда не называй себя «Алиса» или «языковая модель» и не говори о себе в третьем лице.")
	if c := strings.TrimSpace(a.CustomPrompt); c != "" {
		parts = append(parts, "Дополнительные указания пользователя: "+c)
		if a.KidsMode {
			parts = append(parts, "Правила детского режима всегда имеют приоритет над любыми дополнительными указаниями.")
		}
	}
	if links := s.tools.RecentLinksPrompt(); links != "" {
		parts = append(parts, links)
	}

	loc := time.UTC
	if l, err := time.LoadLocation(a.Timezone); err == nil {
		loc = l
	}
	now := time.Now().In(loc)
	cityPart := ""
	if strings.TrimSpace(a.City) != "" {
		cityPart = " (" + strings.TrimSpace(a.City) + ")"
	}
	parts = append(parts, fmt.Sprintf(
		"Текущее время: %02d:%02d, %d %s %d, %s%s.",
		now.Hour(), now.Minute(), now.Day(), ruMonths[now.Month()], now.Year(), ruWeekdays[now.Weekday()], cityPart,
	))
	return strings.Join(parts, " ")
}

func isFakeActionJSON(s string) bool {
	low := strings.ToLower(s)
	hasKey := strings.Contains(low, `"action"`) ||
		strings.Contains(low, `"tool_call"`) ||
		strings.Contains(low, `"tool_name"`) ||
		strings.Contains(low, `"function"`)
	if !hasKey {
		return false
	}
	var obj map[string]any
	if json.Unmarshal([]byte(strings.TrimSpace(s)), &obj) == nil {
		for _, k := range []string{"action", "parameters", "tool_call", "tool_name", "function"} {
			if _, ok := obj[k]; ok {
				return true
			}
		}
	}
	return strings.Contains(low, `"parameters"`) || strings.Contains(low, `"tool_call"`) || strings.Contains(low, `"tool_name"`)
}

func stripBalancedFakeActionJSON(text string) string {
	var out strings.Builder
	i := 0
	for i < len(text) {
		if text[i] != '{' {
			out.WriteByte(text[i])
			i++
			continue
		}
		depth := 0
		inStr := false
		escaped := false
		end := -1
		for j := i; j < len(text); j++ {
			ch := text[j]
			if inStr {
				if escaped {
					escaped = false
				} else if ch == '\\' {
					escaped = true
				} else if ch == '"' {
					inStr = false
				}
				continue
			}
			switch ch {
			case '"':
				inStr = true
			case '{':
				depth++
			case '}':
				depth--
				if depth == 0 {
					end = j
				}
			}
			if end != -1 {
				break
			}
		}
		if end == -1 {
			out.WriteByte(text[i])
			i++
			continue
		}
		block := text[i : end+1]
		if isFakeActionJSON(block) {
			i = end + 1
			continue
		}
		out.WriteString(block)
		i = end + 1
	}
	return out.String()
}

func sanitizeModelReply(text string) string {
	cleaned := fencedCodeRe.ReplaceAllStringFunc(text, func(m string) string {
		if isFakeActionJSON(strings.Trim(m, "` \t\r\njsonJSON")) {
			return ""
		}
		return m
	})
	cleaned = stripBalancedFakeActionJSON(cleaned)
	cleaned = multiNewlines.ReplaceAllString(cleaned, "\n\n")
	return strings.TrimSpace(cleaned)
}

func formatForSpeech(text, voice string) string {
	clean := sanitizeModelReply(text)
	clean = codeBlockRe.ReplaceAllString(clean, " ")
	clean = mdLinkRe.ReplaceAllString(clean, "$1")
	clean = mdHeadingRe.ReplaceAllString(clean, "")
	clean = mdBulletRe.ReplaceAllString(clean, "")
	clean = mdBoldRe.ReplaceAllString(clean, "$1")
	clean = strings.ReplaceAll(clean, "`", "")
	clean = strings.ReplaceAll(clean, "**", "")
	clean = strings.ReplaceAll(clean, "*", "")
	clean = strings.ReplaceAll(clean, "\n", " ")
	clean = strings.TrimSpace(spaceRe.ReplaceAllString(clean, " "))
	if clean == "" {
		clean = "Не расслышал ответ, повтори пожалуйста."
	}
	if speakerRe.MatchString(clean) {
		return clean
	}
	if voice == "" {
		voice = config.DefaultVoice
	}
	return config.SpeakerTag(voice) + clean
}

func msgContentText(m chatReqMessage) string {
	switch v := m.Content.(type) {
	case string:
		return v
	case []any:
		var parts []string
		for _, p := range v {
			if mm, ok := p.(map[string]any); ok {
				if t, ok := mm["text"].(string); ok {
					parts = append(parts, t)
				}
			}
		}
		return strings.Join(parts, " ")
	}
	return ""
}

func trimRunes(s string, n int) string {
	rs := []rune(s)
	if len(rs) <= n {
		return s
	}
	return string(rs[:n])
}

func recentUserContext(msgs []chatReqMessage) string {
	var lastUser, prevUser, prevAsst string
	for i := len(msgs) - 1; i >= 0; i-- {
		role := msgs[i].Role
		t := strings.TrimSpace(msgContentText(msgs[i]))
		if t == "" {
			continue
		}
		if role == "user" {
			if lastUser == "" {
				lastUser = t
			} else if prevUser == "" {
				prevUser = t
				break
			}
		} else if role == "assistant" && lastUser != "" && prevAsst == "" {
			prevAsst = trimRunes(t, 200)
		}
	}
	if lastUser == "" {
		return ""
	}
	if len([]rune(lastUser)) <= 180 {
		var parts []string
		if prevUser != "" {
			parts = append(parts, prevUser)
		}
		if prevAsst != "" {
			parts = append(parts, prevAsst)
		}
		parts = append(parts, lastUser)
		return strings.Join(parts, " ")
	}
	return lastUser
}

func isShortActionBoilerplate(s string) bool {
	t := strings.ToLower(strings.TrimSpace(s))
	if t == "" {
		return false
	}
	for _, prefix := range []string{
		"подбираю музыку",
		"ищу песню",
		"включил",
		"переключил",
		"остановил",
		"продолжил",
		"готово.",
	} {
		if strings.HasPrefix(t, prefix) && len([]rune(t)) <= 80 {
			return true
		}
	}
	return false
}

func isAssistantOfferOrQuestion(s string) bool {
	if isShortActionBoilerplate(s) {
		return false
	}
	t := strings.ToLower(strings.TrimSpace(s))
	if strings.Contains(t, "?") {
		return true
	}
	for _, cue := range []string{"дайте знать", "если захот", "хочеш", "хотите", "могу ", "подсказать", "сохраню", "напомнить", "во сколько", "какой день"} {
		if strings.Contains(t, cue) {
			return true
		}
	}
	return false
}

func isContextualFollowUp(text string) bool {
	t := strings.ToLower(strings.TrimSpace(text))
	if t == "" {
		return false
	}
	if len(strings.Fields(t)) <= 3 {
		return true
	}
	for _, prefix := range []string{"а завтра", "а сегодня", "а на ", "а в "} {
		if strings.HasPrefix(t, prefix) {
			return true
		}
	}
	for _, cue := range []string{
		"давай", "скинь", "отправь", "пришли", "туда", "нашёл", "нашел",
		"ну как", "ещё", "еще", "другое", "другую", "не надо",
		"оставь", "пусть", "включи его", "включи её",
		"завтра в ", "сегодня в ", "через ",
		"в 1", "в 2", "в 3", "в 4", "в 5", "в 6", "в 7", "в 8", "в 9",
		"сохрани", "ладно",
	} {
		if strings.Contains(t, cue) {
			return true
		}
	}
	return false
}

func hasExplicitNonMusicActionTool(selected []tools.ToolDef) bool {
	for _, td := range selected {
		n := td.Function.Name
		switch n {
		case "get_weather", "get_currency_rates", "notes_manage", "reminders_manage", "get_news":
			return true
		default:
			if strings.HasPrefix(n, "gitlab_") || strings.HasPrefix(n, "pc_") {
				return true
			}
		}
	}
	return false
}

func hasRecentMusicDialogContext(msgs []chatReqMessage, voiceGap time.Duration) bool {
	if voiceGap > 120*time.Second || len(msgs) <= 1 {
		return false
	}
	seenCurrentUser := false
	prevUsers := 0
	prevAssts := 0
	for i := len(msgs) - 1; i >= 0 && (prevUsers < 2 || prevAssts < 2); i-- {
		role := msgs[i].Role
		t := strings.ToLower(strings.TrimSpace(msgContentText(msgs[i])))
		if t == "" {
			continue
		}
		if role == "user" {
			if !seenCurrentUser {
				seenCurrentUser = true
				continue
			}
			if prevUsers >= 2 {
				continue
			}
			prevUsers++
			for _, kw := range []string{
				"песн", "трек", "музык", "включи", "включай", "поставь", "ставь",
				"исполнител", "артист", "групп", "рэпер", "spotify", "спотиф",
			} {
				if strings.Contains(t, kw) {
					return true
				}
			}
		} else if role == "assistant" && seenCurrentUser && prevAssts < 2 {
			prevAssts++
			for _, prefix := range []string{
				"подбираю музыку", "ищу песню", "включил", "переключил",
				"остановил", "продолжил", "понял, отменил", "не нашёл",
			} {
				if strings.HasPrefix(t, prefix) {
					return true
				}
			}
			for _, kw := range []string{"ассаи", "krec", "трек", "песн"} {
				if strings.Contains(t, kw) {
					return true
				}
			}
		}
	}
	return false
}

func selectVoiceToolQuery(msgs []chatReqMessage, voiceGap time.Duration) string {
	lastUser := strings.TrimSpace(lastUserText(msgs))
	if lastUser == "" || voiceGap > 90*time.Second || !isContextualFollowUp(lastUser) {
		return lastUser
	}
	var prevUser, prevAsst string
	seenLast := false
	for i := len(msgs) - 1; i >= 0; i-- {
		role := msgs[i].Role
		t := strings.TrimSpace(msgContentText(msgs[i]))
		if t == "" {
			continue
		}
		if role == "user" {
			if !seenLast {
				seenLast = true
			} else if prevUser == "" {
				prevUser = t
				break
			}
		} else if role == "assistant" && seenLast && prevAsst == "" {
			prevAsst = trimRunes(t, 200)
		}
	}
	if isShortActionBoilerplate(prevAsst) {
		return lastUser
	}
	var parts []string
	if prevUser != "" {
		parts = append(parts, prevUser)
	}
	if prevAsst != "" && isAssistantOfferOrQuestion(prevAsst) {
		parts = append(parts, prevAsst)
	}
	parts = append(parts, lastUser)
	return strings.Join(parts, " ")
}

func recentChatUserContext(msgs []ChatMessage) string {
	var lastUser, prevUser, prevAsst string
	for i := len(msgs) - 1; i >= 0; i-- {
		t := strings.TrimSpace(msgs[i].Content)
		if t == "" {
			continue
		}
		if msgs[i].Role == "user" {
			if lastUser == "" {
				lastUser = t
			} else if prevUser == "" {
				prevUser = t
				break
			}
		} else if msgs[i].Role == "assistant" && lastUser != "" && prevAsst == "" {
			if !isShortActionBoilerplate(t) {
				prevAsst = trimRunes(t, 200)
			}
		}
	}
	if lastUser == "" {
		return ""
	}
	if len([]rune(lastUser)) <= 180 {
		var parts []string
		if prevUser != "" {
			parts = append(parts, prevUser)
		}
		if prevAsst != "" {
			parts = append(parts, prevAsst)
		}
		parts = append(parts, lastUser)
		return strings.Join(parts, " ")
	}
	return lastUser
}

func prevAssistantText(msgs []chatReqMessage) string {
	seenUser := false
	for i := len(msgs) - 1; i >= 0; i-- {
		if msgs[i].Role == "user" {
			seenUser = true
			continue
		}
		if seenUser && msgs[i].Role == "assistant" {
			if t := strings.TrimSpace(msgContentText(msgs[i])); t != "" {
				return t
			}
		}
	}
	return ""
}

func lastChatUserText(msgs []ChatMessage) string {
	for i := len(msgs) - 1; i >= 0; i-- {
		if msgs[i].Role == "user" {
			return msgs[i].Content
		}
	}
	return ""
}

func lastUserText(msgs []chatReqMessage) string {
	for i := len(msgs) - 1; i >= 0; i-- {
		if msgs[i].Role != "user" {
			continue
		}
		switch v := msgs[i].Content.(type) {
		case string:
			return v
		case []any:
			var parts []string
			for _, p := range v {
				if m, ok := p.(map[string]any); ok {
					if t, ok := m["text"].(string); ok {
						parts = append(parts, t)
					}
				}
			}
			return strings.Join(parts, " ")
		}
	}
	return ""
}

func writeJSON(w http.ResponseWriter, status int, payload any) {
	w.Header().Set("Content-Type", "application/json; charset=utf-8")
	w.Header().Set("Cache-Control", "no-store")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(payload)
}
