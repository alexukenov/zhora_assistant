package tools

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"strings"
	"time"
)

const defaultPCBridgePort = 18791

func (r *Registry) PCControlEnabled() bool {
	if r.pcBridgeBaseURL != "" {
		return r.cfg.PCControl.Enabled && strings.TrimSpace(r.cfg.PCControl.Token) != ""
	}
	return r.cfg.PCControl.Enabled &&
		strings.TrimSpace(r.cfg.PCControl.Host) != "" &&
		strings.TrimSpace(r.cfg.PCControl.Token) != ""
}

func (r *Registry) pcBridgeEndpoint() string {
	if r.pcBridgeBaseURL != "" {
		return strings.TrimRight(r.pcBridgeBaseURL, "/")
	}
	port := r.cfg.PCControl.Port
	if port <= 0 {
		port = defaultPCBridgePort
	}
	return fmt.Sprintf("http://%s:%d", strings.TrimSpace(r.cfg.PCControl.Host), port)
}

func (r *Registry) execPCBridge(ctx context.Context, action string, args map[string]any) map[string]any {
	if !r.PCControlEnabled() {
		return map[string]any{
			"ok":      false,
			"offline": true,
			"error":   "Управление компьютером не настроено. Включи его в приложении «Станция Жора» и нажми «Загрузить в колонку».",
		}
	}
	payload, _ := json.Marshal(map[string]any{
		"action": action,
		"args":   args,
	})
	endpoint := r.pcBridgeEndpoint() + "/pc/exec"
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, endpoint, bytes.NewReader(payload))
	if err != nil {
		return map[string]any{"ok": false, "error": "Не удалось подготовить команду для компьютера."}
	}
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("Authorization", "Bearer "+strings.TrimSpace(r.cfg.PCControl.Token))

	resp, err := r.directClient(2500 * time.Millisecond).Do(req)
	if err != nil {
		return map[string]any{
			"ok":      false,
			"offline": true,
			"error":   "Компьютер сейчас не в сети. Включи его и открой приложение «Станция Жора», чтобы я мог им управлять.",
		}
	}
	defer resp.Body.Close()

	if resp.StatusCode == http.StatusUnauthorized || resp.StatusCode == http.StatusForbidden {
		return map[string]any{
			"ok":    false,
			"error": "Компьютер отклонил команду — нажми «Загрузить в колонку» в приложении, чтобы обновить ключ связи.",
		}
	}
	body, _ := io.ReadAll(io.LimitReader(resp.Body, 256*1024))
	var out map[string]any
	if err := json.Unmarshal(body, &out); err != nil {
		return map[string]any{
			"ok":    false,
			"error": fmt.Sprintf("Некорректный ответ компьютера (HTTP %d).", resp.StatusCode),
		}
	}
	if resp.StatusCode >= 400 {
		out["ok"] = false
		return out
	}
	if _, hasOK := out["ok"]; !hasOK {
		if _, hasErr := out["error"]; !hasErr {
			out["ok"] = true
		} else {
			out["ok"] = false
		}
	}
	return out
}

func pcOpenSiteTool() ToolDef {
	return ToolDef{
		Type: "function",
		Function: ToolFunction{
			Name:        "pc_open_site",
			Description: "Открыть сайт, сервис, поиск на маркетплейсе или URL в браузере на компьютере (YouTube, Ozon, Wildberries, Кинопоиск, Хабр, GitHub, Figma, Google, Яндекс и др.).",
			Parameters: map[string]any{
				"type": "object",
				"properties": map[string]any{
					"site":    map[string]any{"type": "string", "description": "Название сервиса, сайта или URL"},
					"query":   map[string]any{"type": "string", "description": "Необязательный поисковый запрос на этом сайте"},
					"section": map[string]any{"type": "string", "enum": []string{"", "pipelines", "mrs", "commits"}, "description": "Для GitLab: раздел проекта"},
				},
				"required": []string{"site"},
			},
		},
	}
}

func pcOpenAppTool() ToolDef {
	return ToolDef{
		Type: "function",
		Function: ToolFunction{
			Name:        "pc_open_app",
			Description: "Открыть приложение на компьютере (Telegram, Spotify, Yandex, Chrome, Firefox, Discord, VS Code, Terminal, Calculator и т.д.).",
			Parameters: map[string]any{
				"type": "object",
				"properties": map[string]any{
					"app_name": map[string]any{"type": "string", "description": "Название приложения"},
				},
				"required": []string{"app_name"},
			},
		},
	}
}

func pcVolumeTool() ToolDef {
	return ToolDef{
		Type: "function",
		Function: ToolFunction{
			Name:        "pc_volume",
			Description: "Управлять громкостью компьютера (НЕ колонки): get, up, down, set, mute, unmute.",
			Parameters: map[string]any{
				"type": "object",
				"properties": map[string]any{
					"action": map[string]any{"type": "string", "enum": []string{"get", "up", "down", "set", "mute", "unmute"}},
					"level":  map[string]any{"type": "integer", "description": "Уровень 0-100 для action=set"},
				},
				"required": []string{"action"},
			},
		},
	}
}

func pcStatusTool() ToolDef {
	return ToolDef{
		Type: "function",
		Function: ToolFunction{
			Name:        "pc_status",
			Description: "Узнать статус компьютера: питание/батарея, свободное место на диске, ОС.",
			Parameters:  map[string]any{"type": "object", "properties": map[string]any{}},
		},
	}
}

func pcPowerTool() ToolDef {
	return ToolDef{
		Type: "function",
		Function: ToolFunction{
			Name:        "pc_power",
			Description: "Выключить/заблокировать экран компьютера (sleep_display) или перевести компьютер в сон (sleep).",
			Parameters: map[string]any{
				"type": "object",
				"properties": map[string]any{
					"action": map[string]any{"type": "string", "enum": []string{"sleep_display", "sleep"}},
				},
				"required": []string{"action"},
			},
		},
	}
}
