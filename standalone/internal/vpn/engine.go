package vpn

import (
	"bufio"
	"context"
	"encoding/binary"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log"
	"net"
	"net/http"
	"net/netip"
	"net/url"
	"strconv"
	"strings"
	"sync"
	"time"

	"github.com/amnezia-vpn/amneziawg-go/conn"
	"github.com/amnezia-vpn/amneziawg-go/device"
	awgnet "github.com/alexukenov/zhora_assistant/standalone/internal/vpn/awgnet"
	box "github.com/sagernet/sing-box"
	"github.com/sagernet/sing-box/adapter/certificate"
	"github.com/sagernet/sing-box/adapter/endpoint"
	"github.com/sagernet/sing-box/adapter/inbound"
	"github.com/sagernet/sing-box/adapter/outbound"
	"github.com/sagernet/sing-box/adapter/service"
	"github.com/sagernet/sing-box/dns"
	"github.com/sagernet/sing-box/dns/transport/local"
	"github.com/sagernet/sing-box/option"
	"github.com/sagernet/sing-box/protocol/direct"
	"github.com/sagernet/sing-box/protocol/group"
	"github.com/sagernet/sing-box/protocol/mixed"
	"github.com/sagernet/sing-box/protocol/shadowsocks"
	"github.com/sagernet/sing-box/protocol/trojan"
	"github.com/sagernet/sing-box/protocol/vless"
	"github.com/sagernet/sing-box/protocol/vmess"

	"github.com/alexukenov/zhora_assistant/standalone/internal/config"
)

type Status struct {
	Enabled     bool   `json:"enabled"`
	Active      bool   `json:"active"`
	Protocol    string `json:"protocol,omitempty"`
	Server      string `json:"server,omitempty"`
	Port        int    `json:"port,omitempty"`
	Label       string `json:"label,omitempty"`
	ProxyListen string `json:"proxy_listen,omitempty"`
	NodeCount   int    `json:"node_count,omitempty"`
	Error       string `json:"error,omitempty"`
}

type Manager struct {
	mu        sync.Mutex
	status    Status
	proxyURL  *url.URL
	transport *http.Transport

	singBox           *box.Box
	awgDev            *device.Device
	listener          net.Listener
	cancel            context.CancelFunc
	errWindowStart    time.Time
	errCount          int
	lastFailoverCheck time.Time
}

func NewManager() *Manager {
	return &Manager{}
}

func (m *Manager) Status() Status {
	m.mu.Lock()
	defer m.mu.Unlock()
	return m.status
}

func (m *Manager) Start(parentCtx context.Context, cfg config.VPNConfig) error {
	_ = m.Stop()

	if !cfg.Enabled || strings.TrimSpace(cfg.Config) == "" {
		m.mu.Lock()
		m.status = Status{Enabled: false, Active: false}
		m.proxyURL = nil
		m.transport = nil
		m.mu.Unlock()
		return nil
	}

	parsed, err := Parse(cfg.Config)
	if err != nil {
		m.setErr(err.Error())
		return err
	}

	listenAddr := strings.TrimSpace(cfg.ProxyListen)
	if listenAddr == "" {
		listenAddr = config.DefaultProxyListen
	}

	switch parsed.Protocol {
	case ProtoVLESS, ProtoVMess, ProtoTrojan, ProtoShadowsocks:
		nodes := []*ParsedVPN{parsed}
		seen := map[string]bool{
			fmt.Sprintf("%s:%d", parsed.Server, parsed.Port): true,
		}
		for _, rawFB := range cfg.FallbackConfigs {
			if len(nodes) >= 4 {
				break
			}
			rawFB = strings.TrimSpace(rawFB)
			if rawFB == "" {
				continue
			}
			fb, fbErr := Parse(rawFB)
			if fbErr != nil || fb == nil || fb.SingBoxOutbound == nil {
				continue
			}
			switch fb.Protocol {
			case ProtoVLESS, ProtoVMess, ProtoTrojan, ProtoShadowsocks:
			default:
				continue
			}
			key := fmt.Sprintf("%s:%d", fb.Server, fb.Port)
			if seen[key] {
				continue
			}
			seen[key] = true
			nodes = append(nodes, fb)
		}
		if err := m.startSingBox(parentCtx, nodes, listenAddr, strings.TrimSpace(cfg.BindAddress)); err != nil {
			m.setErr(err.Error())
			return err
		}
		if len(nodes) > 1 {
			log.Printf("[vpn] multi-node urltest active: %d nodes (primary %s:%d)", len(nodes), parsed.Server, parsed.Port)
		}
		pu, _ := url.Parse("http://" + listenAddr)
		m.mu.Lock()
		m.proxyURL = pu
		m.transport = buildProxyTransport(pu)
		m.status = Status{
			Enabled:     true,
			Active:      true,
			Protocol:    parsed.Protocol,
			Server:      parsed.Server,
			Port:        parsed.Port,
			Label:       parsed.Label,
			ProxyListen: listenAddr,
			NodeCount:   len(nodes),
		}
		m.mu.Unlock()
		return nil

	case ProtoWireGuard, ProtoAmneziaWG:
		if err := m.startAmneziaWG(parentCtx, parsed.WG, listenAddr); err != nil {
			m.setErr(err.Error())
			return err
		}
		pu, _ := url.Parse("http://" + listenAddr)
		m.mu.Lock()
		m.proxyURL = pu
		m.transport = buildProxyTransport(pu)
		m.status = Status{
			Enabled:     true,
			Active:      true,
			Protocol:    parsed.Protocol,
			Server:      parsed.Server,
			Port:        parsed.Port,
			Label:       parsed.Label,
			ProxyListen: listenAddr,
		}
		m.mu.Unlock()
		return nil

	case ProtoHTTP, ProtoHTTPS, ProtoSOCKS5:
		pu, err := url.Parse(parsed.ProxyURL)
		if err != nil {
			m.setErr(err.Error())
			return err
		}
		m.mu.Lock()
		m.proxyURL = pu
		m.transport = buildProxyTransport(pu)
		m.status = Status{
			Enabled:     true,
			Active:      true,
			Protocol:    parsed.Protocol,
			Server:      parsed.Server,
			Port:        parsed.Port,
			Label:       parsed.Label,
			ProxyListen: parsed.ProxyURL,
		}
		m.mu.Unlock()
		return nil

	default:
		err := fmt.Errorf("протокол %s не поддерживается", parsed.Protocol)
		m.setErr(err.Error())
		return err
	}
}

func (m *Manager) setErr(msg string) {
	m.mu.Lock()
	m.status = Status{Enabled: true, Active: false, Error: msg}
	m.proxyURL = nil
	m.transport = nil
	m.mu.Unlock()
}

func (m *Manager) Stop() error {
	m.mu.Lock()
	sb := m.singBox
	awg := m.awgDev
	ln := m.listener
	tr := m.transport
	cancel := m.cancel
	m.singBox = nil
	m.awgDev = nil
	m.listener = nil
	m.transport = nil
	m.cancel = nil
	m.proxyURL = nil
	m.status.Active = false
	m.mu.Unlock()

	if tr != nil {
		tr.CloseIdleConnections()
	}
	if cancel != nil {
		cancel()
	}
	if ln != nil {
		_ = ln.Close()
	}
	if awg != nil {
		awg.Close()
	}
	if sb != nil {
		_ = sb.Close()
	}
	return nil
}

func buildProxyTransport(pu *url.URL) *http.Transport {
	return &http.Transport{
		Proxy:                 http.ProxyURL(pu),
		ForceAttemptHTTP2:     false,
		MaxIdleConns:          16,
		IdleConnTimeout:       8 * time.Second,
		TLSHandshakeTimeout:   5 * time.Second,
		ExpectContinueTimeout: 1 * time.Second,
		DialContext: (&net.Dialer{
			Timeout:   5 * time.Second,
			KeepAlive: 15 * time.Second,
		}).DialContext,
	}
}

func (m *Manager) CloseIdleConnections() {
	m.mu.Lock()
	tr := m.transport
	m.mu.Unlock()
	if tr != nil {
		tr.CloseIdleConnections()
	}
}

func isVPNTransportErr(err error) bool {
	if err == nil {
		return false
	}
	if errors.Is(err, context.DeadlineExceeded) {
		return true
	}
	low := strings.ToLower(err.Error())
	return strings.Contains(low, "x509") ||
		strings.Contains(low, "tls: ") ||
		strings.Contains(low, "handshake") ||
		strings.Contains(low, "connection reset") ||
		strings.Contains(low, "eof") ||
		strings.Contains(low, "broken pipe") ||
		strings.Contains(low, "timeout") ||
		strings.Contains(low, "deadline exceeded") ||
		strings.Contains(low, "refused")
}

func isImmediateFailoverErr(err error) bool {
	if err == nil {
		return false
	}
	if errors.Is(err, context.DeadlineExceeded) {
		return true
	}
	low := strings.ToLower(err.Error())
	return strings.Contains(low, "x509") ||
		strings.Contains(low, "tls: ") ||
		strings.Contains(low, "handshake") ||
		strings.Contains(low, "timeout") ||
		strings.Contains(low, "deadline exceeded") ||
		strings.Contains(low, "refused")
}

func (m *Manager) TriggerHealthCheck(reason string) {
	now := time.Now()
	m.mu.Lock()
	sb := m.singBox
	if sb == nil || (!m.lastFailoverCheck.IsZero() && now.Sub(m.lastFailoverCheck) < 15*time.Second) {
		m.mu.Unlock()
		return
	}
	m.lastFailoverCheck = now
	m.errCount = 0
	m.mu.Unlock()

	out, ok := sb.Outbound().Outbound("proxy")
	if !ok {
		return
	}
	updater, ok := out.(interface{ PerformUpdateCheck() })
	if !ok {
		return
	}
	go func() {
		before := ""
		if cur, ok := out.(interface{ Now() string }); ok {
			before = cur.Now()
		}
		log.Printf("[vpn] %s -> triggering node health check (current=%s)", reason, before)
		updater.PerformUpdateCheck()
		after := ""
		if cur, ok := out.(interface{ Now() string }); ok {
			after = cur.Now()
		}
		m.CloseIdleConnections()
		sb.CloseIdleConnections()
		if after != "" && after != before {
			log.Printf("[vpn] failover switched node: %s -> %s", before, after)
		} else {
			log.Printf("[vpn] node health check done (active=%s)", after)
		}
	}()
}

func (m *Manager) ReportTransportFailure(err error) {
	m.CloseIdleConnections()
	m.mu.Lock()
	sb := m.singBox
	m.mu.Unlock()
	if sb != nil {
		sb.CloseIdleConnections()
	}
	if sb == nil || err == nil || !isVPNTransportErr(err) {
		return
	}
	if isImmediateFailoverErr(err) {
		m.TriggerHealthCheck("transport timeout/tls error")
		return
	}
	now := time.Now()
	shouldTrigger := false
	m.mu.Lock()
	if m.errWindowStart.IsZero() || now.Sub(m.errWindowStart) > 30*time.Second {
		m.errWindowStart = now
		m.errCount = 0
	}
	m.errCount++
	if m.errCount >= 2 {
		shouldTrigger = true
		m.errCount = 0
	}
	m.mu.Unlock()
	if shouldTrigger {
		m.TriggerHealthCheck("repeated transport error")
	}
}

func (m *Manager) HTTPClient(timeout time.Duration) *http.Client {
	m.mu.Lock()
	pu := m.proxyURL
	tr := m.transport
	m.mu.Unlock()
	if pu == nil {
		return DirectHTTPClient(timeout)
	}
	if tr == nil {
		tr = buildProxyTransport(pu)
	}
	return &http.Client{Transport: tr, Timeout: timeout}
}

func DirectHTTPClient(timeout time.Duration) *http.Client {
	dialer := &net.Dialer{Timeout: 6 * time.Second, KeepAlive: 30 * time.Second}
	tr := &http.Transport{
		MaxIdleConns:          16,
		IdleConnTimeout:       15 * time.Second,
		TLSHandshakeTimeout:   6 * time.Second,
		ExpectContinueTimeout: 1 * time.Second,
		ResponseHeaderTimeout: timeout,
		DialContext: func(ctx context.Context, network, addr string) (net.Conn, error) {
			return dialer.DialContext(ctx, "tcp4", addr)
		},
	}
	return &http.Client{Transport: tr, Timeout: timeout}
}

func parseTraceIP(body string) string {
	for _, line := range strings.Split(body, "\n") {
		line = strings.TrimSpace(line)
		if strings.HasPrefix(line, "ip=") {
			return strings.TrimSpace(strings.TrimPrefix(line, "ip="))
		}
	}
	return ""
}

func (m *Manager) TestConnectivity(ctx context.Context) (int64, string, error) {
	type probe struct {
		url     string
		extract func(string) string
	}
	probes := []probe{
		{url: "https://1.1.1.1/cdn-cgi/trace", extract: parseTraceIP},
		{url: "https://api.ipify.org?format=text", extract: strings.TrimSpace},
		{url: "https://1.1.1.1/cdn-cgi/trace", extract: parseTraceIP},
	}

	client := m.HTTPClient(9 * time.Second)
	var lastErr error
	for _, p := range probes {
		if ctx.Err() != nil {
			if lastErr == nil {
				lastErr = ctx.Err()
			}
			break
		}
		reqStart := time.Now()
		req, err := http.NewRequestWithContext(ctx, http.MethodGet, p.url, nil)
		if err != nil {
			lastErr = err
			continue
		}
		resp, err := client.Do(req)
		if err != nil {
			lastErr = err
			continue
		}
		bodyBytes, readErr := io.ReadAll(io.LimitReader(resp.Body, 4096))
		_ = resp.Body.Close()
		if readErr != nil {
			lastErr = readErr
			continue
		}
		if resp.StatusCode < 200 || resp.StatusCode >= 400 {
			lastErr = fmt.Errorf("unexpected status %d from %s", resp.StatusCode, p.url)
			continue
		}
		ip := p.extract(string(bodyBytes))
		if ip == "" {
			lastErr = fmt.Errorf("empty exit IP response from %s", p.url)
			continue
		}
		ms := time.Since(reqStart).Milliseconds()
		if ms < 1 {
			ms = 1
		}
		return ms, ip, nil
	}
	if lastErr == nil {
		lastErr = errors.New("connectivity check failed")
	}
	return 0, "", lastErr
}

// --- sing-box backend (VLESS / VMess / Trojan / Shadowsocks) ---

func applySingBoxBindAddress(outbound map[string]any, bindAddr string) {
	b := strings.TrimSpace(bindAddr)
	if b == "" || outbound == nil {
		return
	}
	if ip := net.ParseIP(b); ip != nil && ip.To4() != nil {
		outbound["inet4_bind_address"] = b
	}
}

func buildSingBoxConfigBytes(parsedNodes []*ParsedVPN, listenAddr string, bindAddr string) ([]byte, error) {
	host, portStr, err := net.SplitHostPort(listenAddr)
	if err != nil {
		return nil, fmt.Errorf("некорректный proxy_listen %q: %w", listenAddr, err)
	}
	port, err := strconv.Atoi(portStr)
	if err != nil || port <= 0 {
		return nil, fmt.Errorf("некорректный порт %q", portStr)
	}
	if len(parsedNodes) == 0 {
		return nil, errors.New("пустой список VPN-узлов")
	}

	var outbounds []map[string]any
	if len(parsedNodes) == 1 {
		cloned := make(map[string]any, len(parsedNodes[0].SingBoxOutbound)+1)
		for k, v := range parsedNodes[0].SingBoxOutbound {
			cloned[k] = v
		}
		cloned["tag"] = "proxy"
		applySingBoxBindAddress(cloned, bindAddr)
		outbounds = []map[string]any{
			cloned,
			{"type": "direct", "tag": "direct"},
		}
	} else {
		outbounds = make([]map[string]any, 0, len(parsedNodes)+2)
		tags := make([]string, 0, len(parsedNodes))
		for i, node := range parsedNodes {
			cloned := make(map[string]any, len(node.SingBoxOutbound)+1)
			for k, v := range node.SingBoxOutbound {
				cloned[k] = v
			}
			tag := fmt.Sprintf("proxy-%d", i)
			cloned["tag"] = tag
			applySingBoxBindAddress(cloned, bindAddr)
			outbounds = append(outbounds, cloned)
			tags = append(tags, tag)
		}
		outbounds = append(outbounds, map[string]any{
			"type":                        "urltest",
			"tag":                         "proxy",
			"outbounds":                   tags,
			"url":                         "https://www.gstatic.com/generate_204",
			"interval":                    "3m",
			"tolerance":                   150,
			"idle_timeout":                "30m",
			"interrupt_exist_connections": true,
		})
		outbounds = append(outbounds, map[string]any{"type": "direct", "tag": "direct"})
	}

	rawCfg := map[string]any{
		"log": map[string]any{"level": "warn", "timestamp": false},
		"inbounds": []map[string]any{{
			"type":        "mixed",
			"tag":         "zhora-mixed",
			"listen":      host,
			"listen_port": port,
		}},
		"outbounds": outbounds,
		"route": map[string]any{
			"final": "proxy",
		},
	}
	return json.Marshal(rawCfg)
}

func (m *Manager) startSingBox(parentCtx context.Context, parsedNodes []*ParsedVPN, listenAddr string, bindAddr string) error {
	cfgBytes, err := buildSingBoxConfigBytes(parsedNodes, listenAddr, bindAddr)
	if err != nil {
		return err
	}

	ctx := minimalBoxContext(parentCtx)
	var opts option.Options
	if err := opts.UnmarshalJSONContext(ctx, cfgBytes); err != nil {
		return fmt.Errorf("ошибка конфига sing-box: %w", err)
	}
	instance, err := box.New(box.Options{
		Context: ctx,
		Options: opts,
	})
	if err != nil {
		return fmt.Errorf("не удалось инициализировать sing-box: %w", err)
	}
	if err := instance.Start(); err != nil {
		_ = instance.Close()
		return fmt.Errorf("не удалось запустить sing-box: %w", err)
	}
	m.mu.Lock()
	m.singBox = instance
	m.mu.Unlock()
	return nil
}

func minimalBoxContext(parent context.Context) context.Context {
	inReg := inbound.NewRegistry()
	mixed.RegisterInbound(inReg)

	outReg := outbound.NewRegistry()
	direct.RegisterOutbound(outReg)
	vless.RegisterOutbound(outReg)
	vmess.RegisterOutbound(outReg)
	trojan.RegisterOutbound(outReg)
	shadowsocks.RegisterOutbound(outReg)
	group.RegisterURLTest(outReg)

	dnsReg := dns.NewTransportRegistry()
	local.RegisterTransport(dnsReg)

	return box.Context(
		parent,
		inReg,
		outReg,
		endpoint.NewRegistry(),
		dnsReg,
		service.NewRegistry(),
		certificate.NewRegistry(),
	)
}

// --- amneziawg-go userspace netstack backend (WireGuard + AmneziaWG) ---

func (m *Manager) startAmneziaWG(parentCtx context.Context, wg *WireGuardConfig, listenAddr string) error {
	if wg == nil {
		return errors.New("пустой WireGuard конфиг")
	}

	var localAddrs []netip.Addr
	for _, cidr := range wg.Addresses {
		if p, err := netip.ParsePrefix(cidr); err == nil {
			localAddrs = append(localAddrs, p.Addr())
		} else if a, err := netip.ParseAddr(cidr); err == nil {
			localAddrs = append(localAddrs, a)
		}
	}
	if len(localAddrs) == 0 {
		return errors.New("не найден корректный Address в WireGuard/AmneziaWG конфиге")
	}

	var dnsAddrs []netip.Addr
	seenDNS := make(map[netip.Addr]struct{})
	appendDNS := func(a netip.Addr) {
		if _, ok := seenDNS[a]; !ok {
			seenDNS[a] = struct{}{}
			dnsAddrs = append(dnsAddrs, a)
		}
	}
	for _, d := range wg.DNS {
		if a, err := netip.ParseAddr(d); err == nil {
			appendDNS(a)
		}
	}
	appendDNS(netip.MustParseAddr("1.1.1.1"))
	appendDNS(netip.MustParseAddr("8.8.8.8"))

	privHex, err := wg.Base64ToHex(wg.PrivateKey)
	if err != nil {
		return fmt.Errorf("некорректный PrivateKey: %w", err)
	}
	pubHex, err := wg.Base64ToHex(wg.PeerPublicKey)
	if err != nil {
		return fmt.Errorf("некорректный PublicKey: %w", err)
	}

	endpointAddr := wg.Endpoint
	if _, _, err := net.SplitHostPort(endpointAddr); err != nil {
		endpointAddr = net.JoinHostPort(wg.Server, strconv.Itoa(wg.Port))
	}
	if ips, err := net.DefaultResolver.LookupIP(parentCtx, "ip4", wg.Server); err == nil && len(ips) > 0 {
		endpointAddr = net.JoinHostPort(ips[0].String(), strconv.Itoa(wg.Port))
	}

	tdev, tnet, err := awgnet.CreateNetTUN(localAddrs, dnsAddrs, wg.MTU)
	if err != nil {
		return fmt.Errorf("ошибка создания userspace TUN: %w", err)
	}
	logger := device.NewLogger(device.LogLevelError, "[awg] ")
	dev := device.NewDevice(tdev, conn.NewDefaultBind(), logger)

	var ipc strings.Builder
	fmt.Fprintf(&ipc, "private_key=%s\n", privHex)
	if wg.IsAmnezia {
		fmt.Fprintf(&ipc, "jc=%d\njmin=%d\njmax=%d\ns1=%d\ns2=%d\nh1=%d\nh2=%d\nh3=%d\nh4=%d\n",
			wg.Jc, wg.Jmin, wg.Jmax, wg.S1, wg.S2, wg.H1, wg.H2, wg.H3, wg.H4)
	}
	fmt.Fprintf(&ipc, "public_key=%s\n", pubHex)
	if wg.PresharedKey != "" {
		if pskHex, err := wg.Base64ToHex(wg.PresharedKey); err == nil {
			fmt.Fprintf(&ipc, "preshared_key=%s\n", pskHex)
		}
	}
	fmt.Fprintf(&ipc, "endpoint=%s\n", endpointAddr)
	for _, aip := range wg.AllowedIPs {
		fmt.Fprintf(&ipc, "allowed_ip=%s\n", aip)
	}
	keepalive := wg.PersistentKeepalive
	if keepalive <= 0 {
		keepalive = 25
	}
	fmt.Fprintf(&ipc, "persistent_keepalive_interval=%d\n", keepalive)

	if err := dev.IpcSet(ipc.String()); err != nil {
		dev.Close()
		return fmt.Errorf("ошибка настройки WireGuard/AmneziaWG: %w", err)
	}
	if err := dev.Up(); err != nil {
		dev.Close()
		return fmt.Errorf("не удалось поднять WireGuard/AmneziaWG: %w", err)
	}

	ln, err := net.Listen("tcp", listenAddr)
	if err != nil {
		dev.Close()
		return fmt.Errorf("не удалось открыть локальный прокси %s: %w", listenAddr, err)
	}

	ctx, cancel := context.WithCancel(parentCtx)
	m.mu.Lock()
	m.awgDev = dev
	m.listener = ln
	m.cancel = cancel
	m.mu.Unlock()

	go serveMixedProxy(ctx, ln, tnet.DialContext)
	return nil
}

// Minimal mixed HTTP CONNECT / HTTP forward / SOCKS5 proxy over any dialer.
func serveMixedProxy(ctx context.Context, ln net.Listener, dialFn func(context.Context, string, string) (net.Conn, error)) {
	for {
		c, err := ln.Accept()
		if err != nil {
			return
		}
		go handleMixedConn(ctx, c, dialFn)
	}
}

func handleMixedConn(ctx context.Context, c net.Conn, dialFn func(context.Context, string, string) (net.Conn, error)) {
	defer c.Close()
	_ = c.SetDeadline(time.Now().Add(30 * time.Second))
	br := bufio.NewReader(c)
	first, err := br.Peek(1)
	if err != nil {
		return
	}
	if first[0] == 0x05 {
		handleSOCKS5(ctx, c, br, dialFn)
		return
	}
	handleHTTPProxy(ctx, c, br, dialFn)
}

func handleSOCKS5(ctx context.Context, c net.Conn, br *bufio.Reader, dialFn func(context.Context, string, string) (net.Conn, error)) {
	ver, err := br.ReadByte()
	if err != nil || ver != 0x05 {
		return
	}
	nm, err := br.ReadByte()
	if err != nil {
		return
	}
	methods := make([]byte, nm)
	if _, err := io.ReadFull(br, methods); err != nil {
		return
	}
	// No auth
	if _, err := c.Write([]byte{0x05, 0x00}); err != nil {
		return
	}
	hdr := make([]byte, 4)
	if _, err := io.ReadFull(br, hdr); err != nil || hdr[0] != 0x05 || hdr[1] != 0x01 {
		return
	}
	var host string
	switch hdr[3] {
	case 0x01: // IPv4
		ip := make([]byte, 4)
		if _, err := io.ReadFull(br, ip); err != nil {
			return
		}
		host = net.IP(ip).String()
	case 0x03: // domain
		ln, err := br.ReadByte()
		if err != nil {
			return
		}
		dom := make([]byte, ln)
		if _, err := io.ReadFull(br, dom); err != nil {
			return
		}
		host = string(dom)
	case 0x04: // IPv6
		ip := make([]byte, 16)
		if _, err := io.ReadFull(br, ip); err != nil {
			return
		}
		host = net.IP(ip).String()
	default:
		return
	}
	var portBuf [2]byte
	if _, err := io.ReadFull(br, portBuf[:]); err != nil {
		return
	}
	port := binary.BigEndian.Uint16(portBuf[:])
	target := net.JoinHostPort(host, strconv.Itoa(int(port)))

	dialCtx, cancel := context.WithTimeout(ctx, 18*time.Second)
	defer cancel()
	upstream, err := dialFn(dialCtx, "tcp", target)
	if err != nil {
		_, _ = c.Write([]byte{0x05, 0x05, 0x00, 0x01, 0, 0, 0, 0, 0, 0})
		return
	}
	defer upstream.Close()
	if _, err := c.Write([]byte{0x05, 0x00, 0x00, 0x01, 0, 0, 0, 0, 0, 0}); err != nil {
		return
	}
	_ = c.SetDeadline(time.Time{})
	pipeBoth(c, br, upstream)
}

func handleHTTPProxy(ctx context.Context, c net.Conn, br *bufio.Reader, dialFn func(context.Context, string, string) (net.Conn, error)) {
	req, err := http.ReadRequest(br)
	if err != nil {
		return
	}
	if req.Method == http.MethodConnect {
		target := req.Host
		if !strings.Contains(target, ":") {
			target += ":443"
		}
		dialCtx, cancel := context.WithTimeout(ctx, 18*time.Second)
		defer cancel()
		upstream, err := dialFn(dialCtx, "tcp", target)
		if err != nil {
			_, _ = io.WriteString(c, "HTTP/1.1 502 Bad Gateway\r\n\r\n")
			return
		}
		defer upstream.Close()
		_, _ = io.WriteString(c, "HTTP/1.1 200 Connection Established\r\n\r\n")
		_ = c.SetDeadline(time.Time{})
		pipeBoth(c, br, upstream)
		return
	}

	target := req.URL.Host
	if target == "" {
		target = req.Host
	}
	if !strings.Contains(target, ":") {
		if req.URL.Scheme == "https" {
			target += ":443"
		} else {
			target += ":80"
		}
	}
	tr := &http.Transport{DialContext: dialFn}
	req.RequestURI = ""
	resp, err := tr.RoundTrip(req)
	if err != nil {
		_, _ = io.WriteString(c, "HTTP/1.1 502 Bad Gateway\r\n\r\n")
		return
	}
	defer resp.Body.Close()
	_ = c.SetDeadline(time.Time{})
	_ = resp.Write(c)
}

func pipeBoth(client net.Conn, br *bufio.Reader, upstream net.Conn) {
	done := make(chan struct{}, 2)
	go func() {
		_, _ = io.Copy(upstream, br)
		done <- struct{}{}
	}()
	go func() {
		_, _ = io.Copy(client, upstream)
		done <- struct{}{}
	}()
	<-done
}
