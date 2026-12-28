package telegram

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"log"
	"net/http"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"time"

	"github.com/alexukenov/zhora_assistant/standalone/internal/config"
	"github.com/alexukenov/zhora_assistant/standalone/internal/llm"
	"github.com/alexukenov/zhora_assistant/standalone/internal/tools"
	"github.com/alexukenov/zhora_assistant/standalone/internal/vpn"
)

const (
	maxVoiceBytes  = 2 * 1024 * 1024
	maxHistoryMsgs = 6
	historyTTL     = 10 * time.Minute
	maxMsgChunk    = 3800
)

type Bot struct {
	cfg    config.Config
	vpnMgr *vpn.Manager
	llmSrv *llm.Server
	tools  *tools.Registry
	chatID int64

	offsetPath string
	mu         sync.Mutex
	history    []llm.ChatMessage
	lastTurn   time.Time
}

func NewBot(cfg config.Config, vpnMgr *vpn.Manager, llmSrv *llm.Server, reg *tools.Registry) *Bot {
	cid, _ := strconv.ParseInt(strings.TrimSpace(cfg.Telegram.ChatID), 10, 64)
	return &Bot{
		cfg:        cfg,
		vpnMgr:     vpnMgr,
		llmSrv:     llmSrv,
		tools:      reg,
		chatID:     cid,
		offsetPath: filepath.Join(cfg.DataDir, ".tg_offset"),
	}
}

func (b *Bot) Enabled() bool {
	return b.cfg.Telegram.Enabled && strings.TrimSpace(b.cfg.Telegram.BotToken) != "" && b.chatID != 0
}

func (b *Bot) loadOffset() int64 {
	raw, err := os.ReadFile(b.offsetPath)
	if err != nil {
		return 0
	}
	v, _ := strconv.ParseInt(strings.TrimSpace(string(raw)), 10, 64)
	return v
}

func (b *Bot) saveOffset(off int64) {
	_ = os.MkdirAll(filepath.Dir(b.offsetPath), 0o700)
	_ = os.WriteFile(b.offsetPath, []byte(strconv.FormatInt(off, 10)), 0o600)
}

func (b *Bot) appendAndSnapshot(userText string) []llm.ChatMessage {
	b.mu.Lock()
	defer b.mu.Unlock()
	if time.Since(b.lastTurn) > historyTTL {
		b.history = nil
	}
	b.lastTurn = time.Now()
	b.history = append(b.history, llm.ChatMessage{Role: "user", Content: userText})
	if len(b.history) > maxHistoryMsgs {
		b.history = b.history[len(b.history)-maxHistoryMsgs:]
	}
	out := make([]llm.ChatMessage, len(b.history))
	copy(out, b.history)
	return out
}

func (b *Bot) appendAssistant(reply string) {
	b.mu.Lock()
	defer b.mu.Unlock()
	b.lastTurn = time.Now()
	b.history = append(b.history, llm.ChatMessage{Role: "assistant", Content: reply})
	if len(b.history) > maxHistoryMsgs {
		b.history = b.history[len(b.history)-maxHistoryMsgs:]
	}
}

type tgUpdate struct {
	UpdateID int64 `json:"update_id"`
	Message  *struct {
		Chat struct {
			ID int64 `json:"id"`
		} `json:"chat"`
		Text  string `json:"text"`
		Voice *struct {
			FileID   string `json:"file_id"`
			MimeType string `json:"mime_type"`
		} `json:"voice"`
		Audio *struct {
			FileID   string `json:"file_id"`
			MimeType string `json:"mime_type"`
		} `json:"audio"`
	} `json:"message"`
	CallbackQuery *struct {
		ID      string `json:"id"`
		Data    string `json:"data"`
		Message *struct {
			MessageID int64 `json:"message_id"`
			Chat      struct {
				ID int64 `json:"id"`
			} `json:"chat"`
		} `json:"message"`
	} `json:"callback_query"`
}

func (b *Bot) apiCall(ctx context.Context, method string, payload any, timeout time.Duration) ([]byte, int, error) {
	endpoint := fmt.Sprintf("https://api.telegram.org/bot%s/%s", b.cfg.Telegram.BotToken, method)
	var body io.Reader
	if payload != nil {
		raw, _ := json.Marshal(payload)
		body = bytes.NewReader(raw)
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, endpoint, body)
	if err != nil {
		return nil, 0, err
	}
	if payload != nil {
		req.Header.Set("Content-Type", "application/json")
	}
	resp, err := b.vpnMgr.HTTPClient(timeout).Do(req)
	if err != nil {
		return nil, 0, err
	}
	defer resp.Body.Close()
	data, _ := io.ReadAll(io.LimitReader(resp.Body, 1024*1024))
	return data, resp.StatusCode, nil
}

func (b *Bot) sendTyping(ctx context.Context) {
	_, _, _ = b.apiCall(ctx, "sendChatAction", map[string]any{
		"chat_id": b.chatID,
		"action":  "typing",
	}, 6*time.Second)
}

func (b *Bot) sendText(ctx context.Context, text string) {
	msg := strings.TrimSpace(text)
	if msg == "" {
		return
	}
	runes := []rune(msg)
	for len(runes) > 0 {
		n := len(runes)
		if n > maxMsgChunk {
			n = maxMsgChunk
		}
		chunk := string(runes[:n])
		runes = runes[n:]
		_, _, err := b.apiCall(ctx, "sendMessage", map[string]any{
			"chat_id":                  b.chatID,
			"text":                     chunk,
			"disable_web_page_preview": false,
		}, 12*time.Second)
		if err != nil {
			log.Printf("[tg-bot] sendMessage failed: %s", b.cfg.RedactSecrets(err.Error()))
			return
		}
	}
}

func (b *Bot) downloadFile(ctx context.Context, fileID string) ([]byte, error) {
	data, code, err := b.apiCall(ctx, "getFile", map[string]any{"file_id": fileID}, 10*time.Second)
	if err != nil || code != 200 {
		return nil, fmt.Errorf("getFile failed (HTTP %d)", code)
	}
	var parsed struct {
		Result struct {
			FilePath string `json:"file_path"`
		} `json:"result"`
	}
	if err := json.Unmarshal(data, &parsed); err != nil || parsed.Result.FilePath == "" {
		return nil, fmt.Errorf("empty file_path")
	}
	dlURL := fmt.Sprintf("https://api.telegram.org/file/bot%s/%s", b.cfg.Telegram.BotToken, parsed.Result.FilePath)
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, dlURL, nil)
	if err != nil {
		return nil, err
	}
	resp, err := b.vpnMgr.HTTPClient(20 * time.Second).Do(req)
	if err != nil {
		return nil, err
	}
	defer resp.Body.Close()
	if resp.StatusCode != 200 {
		return nil, fmt.Errorf("download HTTP %d", resp.StatusCode)
	}
	return io.ReadAll(io.LimitReader(resp.Body, maxVoiceBytes+1))
}

func (b *Bot) Run(ctx context.Context) {
	if !b.Enabled() {
		return
	}
	offset := b.loadOffset()
	log.Printf("[tg-bot] started (standalone, offset=%d)", offset)
	conflictLogged := false

	for ctx.Err() == nil {
		payload := map[string]any{
			"offset":          offset,
			"timeout":         25,
			"allowed_updates": []string{"message", "callback_query"},
		}
		data, code, err := b.apiCall(ctx, "getUpdates", payload, 35*time.Second)
		if err != nil {
			if ctx.Err() != nil {
				return
			}
			time.Sleep(3 * time.Second)
			continue
		}
		if code == http.StatusConflict {
			if !conflictLogged {
				log.Printf("[tg-bot] another poller is active (409); backing off")
				conflictLogged = true
			}
			select {
			case <-ctx.Done():
				return
			case <-time.After(15 * time.Second):
			}
			continue
		}
		conflictLogged = false
		if code != 200 {
			time.Sleep(5 * time.Second)
			continue
		}
		var parsed struct {
			OK     bool       `json:"ok"`
			Result []tgUpdate `json:"result"`
		}
		if err := json.Unmarshal(data, &parsed); err != nil || !parsed.OK {
			time.Sleep(2 * time.Second)
			continue
		}
		for _, upd := range parsed.Result {
			if upd.UpdateID >= offset {
				offset = upd.UpdateID + 1
				b.saveOffset(offset)
			}
			if upd.CallbackQuery != nil {
				b.handleCallback(ctx, upd.CallbackQuery)
				continue
			}
			if upd.Message == nil || upd.Message.Chat.ID != b.chatID {
				continue
			}
			if txt := strings.TrimSpace(upd.Message.Text); txt != "" {
				b.handleText(ctx, txt)
				continue
			}
			var fileID, mime string
			if upd.Message.Voice != nil {
				fileID = upd.Message.Voice.FileID
				mime = upd.Message.Voice.MimeType
			} else if upd.Message.Audio != nil {
				fileID = upd.Message.Audio.FileID
				mime = upd.Message.Audio.MimeType
			}
			if fileID != "" {
				b.handleVoice(ctx, fileID, mime)
			}
		}
	}
}

func (b *Bot) sendHTML(ctx context.Context, htmlText string) {
	msg := strings.TrimSpace(htmlText)
	if msg == "" {
		return
	}
	_, _, err := b.apiCall(ctx, "sendMessage", map[string]any{
		"chat_id":                  b.chatID,
		"text":                     msg,
		"parse_mode":               "HTML",
		"disable_web_page_preview": true,
	}, 12*time.Second)
	if err != nil {
		log.Printf("[tg-bot] sendMessage(HTML) failed: %s", b.cfg.RedactSecrets(err.Error()))
	}
}

func isRemindersCommand(text string) bool {
	cmd := strings.Fields(strings.ToLower(strings.TrimSpace(text)))
	if len(cmd) == 0 {
		return false
	}
	word := cmd[0]
	if i := strings.IndexByte(word, '@'); i > 0 {
		word = word[:i]
	}
	switch word {
	case "/reminders", "/remind", "/напоминания":
		return true
	default:
		return false
	}
}

func isAlarmsCommand(text string) bool {
	cmd := strings.Fields(strings.ToLower(strings.TrimSpace(text)))
	if len(cmd) == 0 {
		return false
	}
	word := cmd[0]
	if i := strings.IndexByte(word, '@'); i > 0 {
		word = word[:i]
	}
	switch word {
	case "/alarms", "/alarm", "/будильники", "/будильник":
		return true
	default:
		return false
	}
}

func (b *Bot) handleCallback(ctx context.Context, cb *struct {
	ID      string `json:"id"`
	Data    string `json:"data"`
	Message *struct {
		MessageID int64 `json:"message_id"`
		Chat      struct {
			ID int64 `json:"id"`
		} `json:"chat"`
	} `json:"message"`
}) {
	if cb == nil || cb.Message == nil || cb.Message.Chat.ID != b.chatID {
		return
	}
	data := strings.TrimSpace(cb.Data)
	var answerText, replyText string

	if strings.HasPrefix(data, "alarm:stop:") && b.tools != nil {
		ok, msg := b.tools.StopRingingAlarm(ctx)
		if ok {
			answerText = "Будильник выключен"
			replyText = "✅ Будильник выключен."
		} else {
			answerText = msg
			replyText = msg
		}
	} else if strings.HasPrefix(data, "alarm:snooze:") && b.tools != nil {
		parts := strings.Split(data, ":")
		mins := 0
		if len(parts) >= 4 {
			mins, _ = strconv.Atoi(parts[3])
		}
		ok, hhmm, msg := b.tools.SnoozeRingingAlarm(ctx, mins)
		if ok {
			answerText = "Отложено до " + hhmm
			replyText = "💤 Отложил будильник до " + hhmm + "."
		} else {
			answerText = msg
			replyText = msg
		}
	} else {
		return
	}

	_, _, _ = b.apiCall(ctx, "answerCallbackQuery", map[string]any{
		"callback_query_id": cb.ID,
		"text":              answerText,
	}, 6*time.Second)

	_, _, _ = b.apiCall(ctx, "editMessageReplyMarkup", map[string]any{
		"chat_id":      b.chatID,
		"message_id":   cb.Message.MessageID,
		"reply_markup": map[string]any{"inline_keyboard": [][]any{}},
	}, 6*time.Second)

	if replyText != "" {
		b.sendText(ctx, replyText)
	}
}

func (b *Bot) handleText(ctx context.Context, text string) {
	if b.tools != nil && isRemindersCommand(text) {
		b.sendHTML(ctx, b.tools.FormatRemindersForTelegram())
		return
	}
	if b.tools != nil && isAlarmsCommand(text) {
		b.sendHTML(ctx, b.tools.FormatAlarmsForTelegram())
		return
	}
	b.sendTyping(ctx)
	hist := b.appendAndSnapshot(text)
	reply, err := b.llmSrv.ReplyForTelegram(ctx, hist)
	if err != nil {
		log.Printf("[tg-bot] llm error: %s", b.cfg.RedactSecrets(err.Error()))
		b.sendText(ctx, "Не получилось сейчас ответить, попробуй ещё раз.")
		return
	}
	if reply == "" {
		reply = "Не удалось сформировать ответ."
	}
	b.appendAssistant(reply)
	b.sendText(ctx, reply)
}

func (b *Bot) handleVoice(ctx context.Context, fileID, mime string) {
	b.sendTyping(ctx)
	audioBytes, err := b.downloadFile(ctx, fileID)
	if err != nil || len(audioBytes) == 0 {
		b.sendText(ctx, "Не получилось скачать голосовое — напиши текстом.")
		return
	}
	if len(audioBytes) > maxVoiceBytes {
		b.sendText(ctx, "Голосовое слишком длинное — напиши текстом или покороче.")
		return
	}
	if strings.TrimSpace(mime) == "" {
		mime = "audio/ogg"
	}
	transcript, err := b.llmSrv.TranscribeAudio(ctx, audioBytes, mime)
	if err != nil || strings.TrimSpace(transcript) == "" {
		log.Printf("[tg-bot] stt error: %s", b.cfg.RedactSecrets(fmt.Sprint(err)))
		b.sendText(ctx, "Не получилось разобрать голосовое — напиши текстом.")
		return
	}
	hist := b.appendAndSnapshot(transcript)
	reply, err := b.llmSrv.ReplyForTelegram(ctx, hist)
	if err != nil {
		log.Printf("[tg-bot] llm error: %s", b.cfg.RedactSecrets(err.Error()))
		b.sendText(ctx, "Не получилось ответить, попробуй ещё раз.")
		return
	}
	if reply == "" {
		reply = "Не удалось сформировать ответ."
	}
	b.appendAssistant(reply)
	b.sendText(ctx, reply)
}
