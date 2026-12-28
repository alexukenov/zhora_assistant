package main

import (
	"context"
	"encoding/json"
	"flag"
	"fmt"
	"io"
	"log"
	"net"
	"net/http"
	"os"
	"os/signal"
	"runtime/debug"
	"strconv"
	"strings"
	"syscall"
	"time"
	_ "time/tzdata"

	"github.com/alexukenov/zhora_assistant/standalone/internal/config"
	"github.com/alexukenov/zhora_assistant/standalone/internal/diag"
	"github.com/alexukenov/zhora_assistant/standalone/internal/llm"
	"github.com/alexukenov/zhora_assistant/standalone/internal/telegram"
	"github.com/alexukenov/zhora_assistant/standalone/internal/tools"
	"github.com/alexukenov/zhora_assistant/standalone/internal/vpn"
)

const Version = "2.0.0-alpha.1"

func isClockAndHostReady(ctx context.Context, now time.Time, server string) bool {
	if now.Year() < 2026 {
		return false
	}
	host := strings.TrimSpace(server)
	if host == "" || net.ParseIP(host) != nil {
		return true
	}
	resolveCtx, cancel := context.WithTimeout(ctx, 2*time.Second)
	defer cancel()
	addrs, err := net.DefaultResolver.LookupHost(resolveCtx, host)
	return err == nil && len(addrs) > 0
}

func waitForNetworkAndClock(ctx context.Context, vpnCfg config.VPNConfig, maxWait time.Duration) {
	if !vpnCfg.Enabled || strings.TrimSpace(vpnCfg.Config) == "" {
		return
	}
	server := ""
	if parsed, err := vpn.Parse(vpnCfg.Config); err == nil {
		server = parsed.Server
	}
	if isClockAndHostReady(ctx, time.Now(), server) {
		return
	}
	log.Printf("[zhora] waiting for clock/DNS before starting VPN...")
	start := time.Now()
	deadline := start.Add(maxWait)
	ticker := time.NewTicker(1 * time.Second)
	defer ticker.Stop()
	for time.Now().Before(deadline) {
		select {
		case <-ctx.Done():
			return
		case <-ticker.C:
			if isClockAndHostReady(ctx, time.Now(), server) {
				log.Printf("[zhora] clock/DNS ready after %ds", int(time.Since(start).Seconds()))
				return
			}
		}
	}
	log.Printf("[zhora] warning: clock/DNS still not ready after %ds, starting VPN anyway", int(maxWait.Seconds()))
}

func main() {
	memMB := 20
	if raw := os.Getenv("ZHORA_MEM_LIMIT_MB"); raw != "" {
		if n, err := strconv.Atoi(raw); err == nil && n >= 8 && n <= 128 {
			memMB = n
		}
	}
	debug.SetMemoryLimit(int64(memMB) << 20)
	debug.SetGCPercent(40)

	cfgPath := flag.String("config", "/data/opt/zhora-standalone/config.json", "Path to config.json")
	logFile := flag.String("log-file", "", "Optional rotating log file path (max ~1MB)")
	showVer := flag.Bool("version", false, "Print version and exit")
	testVPN := flag.Bool("test-vpn", false, "Start VPN (if enabled), verify outbound connectivity, and exit")
	vpnProxyOnly := flag.Bool("vpn-proxy-only", false, "Run only the local VPN proxy (no LLM/Telegram HTTP server)")
	watchStdin := flag.Bool("watch-stdin", false, "Exit cleanly when stdin is closed (prevents orphan processes)")
	flag.Parse()

	if *showVer {
		fmt.Printf("zhora-standalone %s\n", Version)
		return
	}

	if strings.TrimSpace(*logFile) != "" {
		rw, err := diag.NewRotatingWriter(strings.TrimSpace(*logFile), diag.DefaultMaxLogBytes)
		if err != nil {
			log.Printf("[zhora] warning: rotating log open failed (%s): %v", *logFile, err)
		} else {
			log.SetOutput(rw)
			defer rw.Close()
		}
	}

	cfg, err := config.Load(*cfgPath)
	if err != nil {
		log.Fatalf("[zhora] failed to load config %s: %v", *cfgPath, err)
	}
	if err := os.MkdirAll(cfg.DataDir, 0o700); err != nil {
		log.Printf("[zhora] warning: mkdir %s: %v", cfg.DataDir, err)
	}

	ctx, stop := signal.NotifyContext(context.Background(), syscall.SIGINT, syscall.SIGTERM)
	defer stop()

	if *watchStdin {
		go func() {
			_, _ = io.Copy(io.Discard, os.Stdin)
			stop()
		}()
	}

	tracker := diag.NewTracker(cfg.RedactSecrets)
	vpnMgr := vpn.NewManager()
	emitProxyErr := func(msg string) {
		_ = json.NewEncoder(os.Stdout).Encode(map[string]any{
			"ok":    false,
			"error": cfg.RedactSecrets(msg),
			"vpn":   vpnMgr.Status(),
		})
		os.Exit(1)
	}
	startVPNSync := func() {
		if err := vpnMgr.Start(ctx, cfg.VPN); err != nil {
			msg := cfg.RedactSecrets(err.Error())
			log.Printf("[vpn] start failed: %s", msg)
			tracker.RecordError("vpn", "start_failed", msg)
			if *testVPN || *vpnProxyOnly {
				emitProxyErr(err.Error())
			}
		} else {
			st := vpnMgr.Status()
			log.Printf("[vpn] active: %s -> %s:%d (proxy %s)", st.Protocol, st.Server, st.Port, st.ProxyListen)
		}
	}
	deferredVPN := false
	if *vpnProxyOnly {
		if !cfg.VPN.Enabled || strings.TrimSpace(cfg.VPN.Config) == "" {
			emitProxyErr("VPN не настроен")
		}
		startVPNSync()
		defer func() { _ = vpnMgr.Stop() }()
		st := vpnMgr.Status()
		_ = json.NewEncoder(os.Stdout).Encode(map[string]any{
			"ok":           true,
			"proxy_listen": st.ProxyListen,
			"vpn":          st,
		})
		<-ctx.Done()
		return
	}
	if cfg.VPN.Enabled && cfg.VPN.Config != "" {
		if *testVPN || time.Now().Year() >= 2026 {
			startVPNSync()
		} else {
			deferredVPN = true
		}
	}
	defer func() { _ = vpnMgr.Stop() }()

	if *testVPN {
		ms, ip, err := vpnMgr.TestConnectivity(ctx)
		out := map[string]any{"ok": err == nil, "latency_ms": ms, "exit_ip": ip, "vpn": vpnMgr.Status()}
		if err != nil {
			out["error"] = cfg.RedactSecrets(err.Error())
		}
		_ = json.NewEncoder(os.Stdout).Encode(out)
		if err != nil {
			os.Exit(1)
		}
		return
	}

	reg := tools.NewRegistry(cfg, vpnMgr.HTTPClient, vpn.DirectHTTPClient)
	reg.SetCloseIdle(vpnMgr.CloseIdleConnections)
	reg.SetOnTransportErr(vpnMgr.ReportTransportFailure)
	srv := llm.NewServer(cfg, vpnMgr, reg, Version)
	srv.SetDiag(tracker)
	reg.SetCurator(srv.CompleteJSON)
	reg.StartSpotifyHistorySync(ctx)
	reg.StartReminderScheduler(ctx)
	reg.SetQuasarConvLogPath("/tmp/quasar-conv.jsonl")
	reg.StartQuasarDuckWatcher(ctx)
	tgBot := telegram.NewBot(cfg, vpnMgr, srv, reg)

	httpSrv := &http.Server{
		Addr:              cfg.Listen,
		Handler:           srv.Handler(),
		ReadHeaderTimeout: 5 * time.Second,
		ReadTimeout:       30 * time.Second,
		WriteTimeout:      90 * time.Second,
		IdleTimeout:       60 * time.Second,
	}

	go func() {
		log.Printf("[zhora] standalone v%s listening on http://%s (mem_limit=%dMB)", Version, cfg.Listen, memMB)
		if err := httpSrv.ListenAndServe(); err != nil && err != http.ErrServerClosed {
			log.Fatalf("[zhora] server error: %v", err)
		}
	}()

	if deferredVPN {
		go func() {
			waitForNetworkAndClock(ctx, cfg.VPN, 45*time.Second)
			if ctx.Err() != nil {
				return
			}
			startVPNSync()
			if !*testVPN && tgBot.Enabled() {
				go tgBot.Run(ctx)
			}
		}()
	} else if !*testVPN && tgBot.Enabled() {
		go tgBot.Run(ctx)
	}

	<-ctx.Done()
	log.Printf("[zhora] shutting down...")
	_, _ = reg.StopRingingAlarm(context.Background())
	reg.RestoreVoiceDuckNow()
	shutdownCtx, cancel := context.WithTimeout(context.Background(), 4*time.Second)
	defer cancel()
	_ = httpSrv.Shutdown(shutdownCtx)
}
