package vpn

import (
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"net/netip"
	"net/url"
	"strconv"
	"strings"
)

const (
	ProtoVLESS       = "vless"
	ProtoVMess       = "vmess"
	ProtoTrojan      = "trojan"
	ProtoShadowsocks = "shadowsocks"
	ProtoWireGuard   = "wireguard"
	ProtoAmneziaWG   = "amneziawg"
	ProtoHTTP        = "http"
	ProtoHTTPS       = "https"
	ProtoSOCKS5      = "socks5"
)

type ParsedVPN struct {
	Protocol string
	Server   string
	Port     int
	Label    string

	// Sing-box outbound JSON object for vless/vmess/trojan/shadowsocks/wireguard.
	SingBoxOutbound map[string]any

	// Parsed WireGuard / AmneziaWG config.
	WG *WireGuardConfig

	// Upstream proxy URL for http/https/socks5.
	ProxyURL string
}

type WireGuardConfig struct {
	PrivateKey          string
	Addresses           []string
	DNS                 []string
	MTU                 int
	PeerPublicKey       string
	PresharedKey        string
	Endpoint            string
	Server              string
	Port                int
	AllowedIPs          []string
	PersistentKeepalive int

	// AmneziaWG obfuscation parameters
	IsAmnezia bool
	Jc        int
	Jmin      int
	Jmax      int
	S1        int
	S2        int
	H1        uint32
	H2        uint32
	H3        uint32
	H4        uint32
}

func Parse(raw string) (*ParsedVPN, error) {
	s := strings.TrimSpace(raw)
	if s == "" {
		return nil, errors.New("пустой VPN-конфиг")
	}

	low := strings.ToLower(s)
	switch {
	case strings.HasPrefix(low, "vless://"):
		return parseVLESS(s)
	case strings.HasPrefix(low, "vmess://"):
		return parseVMess(s)
	case strings.HasPrefix(low, "trojan://"):
		return parseTrojan(s)
	case strings.HasPrefix(low, "ss://"):
		return parseShadowsocks(s)
	case strings.HasPrefix(low, "http://"), strings.HasPrefix(low, "https://"), strings.HasPrefix(low, "socks5://"), strings.HasPrefix(low, "socks5h://"):
		return parseProxyURL(s)
	case strings.Contains(low, "[interface]") && strings.Contains(low, "[peer]"):
		return parseWireGuardINI(s)
	default:
		return nil, errors.New("неподдерживаемый формат VPN-конфига (поддерживаются vless://, vmess://, trojan://, ss://, WireGuard/AmneziaWG .conf, http://, socks5://)")
	}
}

func parseVLESS(raw string) (*ParsedVPN, error) {
	u, err := url.Parse(raw)
	if err != nil {
		return nil, fmt.Errorf("некорректная ссылка vless://: %w", err)
	}
	uuid := strings.TrimSpace(u.User.Username())
	host := u.Hostname()
	port, _ := strconv.Atoi(u.Port())
	if uuid == "" || host == "" || port <= 0 {
		return nil, errors.New("в vless:// не хватает uuid, хоста или порта")
	}
	q := u.Query()
	out := map[string]any{
		"type":        "vless",
		"tag":         "proxy",
		"server":      host,
		"server_port": port,
		"uuid":        uuid,
	}
	if flow := strings.TrimSpace(q.Get("flow")); flow != "" {
		out["flow"] = flow
	}
	if enc := strings.TrimSpace(q.Get("encryption")); enc != "" && enc != "none" {
		out["packet_encoding"] = enc
	}
	applyTLS(out, q, host)
	applyTransport(out, q)

	label := strings.TrimSpace(u.Fragment)
	if label == "" {
		label = host
	}
	return &ParsedVPN{
		Protocol:        ProtoVLESS,
		Server:          host,
		Port:            port,
		Label:           label,
		SingBoxOutbound: out,
	}, nil
}

func parseVMess(raw string) (*ParsedVPN, error) {
	body := strings.TrimSpace(strings.TrimPrefix(raw, "vmess://"))
	body = strings.TrimPrefix(body, "VMESS://")
	decoded, err := decodeBase64Flexible(body)
	if err != nil {
		return nil, fmt.Errorf("не удалось декодировать vmess://: %w", err)
	}
	var m map[string]any
	if err := json.Unmarshal(decoded, &m); err != nil {
		return nil, fmt.Errorf("некорректный JSON внутри vmess://: %w", err)
	}
	host := strVal(m["add"])
	port := intVal(m["port"])
	uuid := strVal(m["id"])
	if host == "" || port <= 0 || uuid == "" {
		return nil, errors.New("в vmess:// не хватает add, port или id")
	}
	sec := strVal(m["scy"])
	if sec == "" {
		sec = "auto"
	}
	out := map[string]any{
		"type":        "vmess",
		"tag":         "proxy",
		"server":      host,
		"server_port": port,
		"uuid":        uuid,
		"security":    sec,
		"alter_id":    intVal(m["aid"]),
	}
	if strings.EqualFold(strVal(m["tls"]), "tls") {
		sni := firstNonEmpty(strVal(m["sni"]), strVal(m["host"]), host)
		tls := map[string]any{
			"enabled":     true,
			"server_name": sni,
		}
		if fp := strVal(m["fp"]); fp != "" {
			tls["utls"] = map[string]any{"enabled": true, "fingerprint": fp}
		}
		out["tls"] = tls
	}
	netType := strings.ToLower(strVal(m["net"]))
	switch netType {
	case "ws":
		tr := map[string]any{"type": "ws"}
		if p := strVal(m["path"]); p != "" {
			tr["path"] = p
		}
		if h := strVal(m["host"]); h != "" {
			tr["headers"] = map[string]any{"Host": h}
		}
		out["transport"] = tr
	case "grpc":
		tr := map[string]any{"type": "grpc"}
		if p := strVal(m["path"]); p != "" {
			tr["service_name"] = p
		}
		out["transport"] = tr
	case "http", "h2":
		tr := map[string]any{"type": "http"}
		if p := strVal(m["path"]); p != "" {
			tr["path"] = p
		}
		if h := strVal(m["host"]); h != "" {
			tr["host"] = []string{h}
		}
		out["transport"] = tr
	}
	label := firstNonEmpty(strVal(m["ps"]), host)
	return &ParsedVPN{
		Protocol:        ProtoVMess,
		Server:          host,
		Port:            port,
		Label:           label,
		SingBoxOutbound: out,
	}, nil
}

func parseTrojan(raw string) (*ParsedVPN, error) {
	u, err := url.Parse(raw)
	if err != nil {
		return nil, fmt.Errorf("некорректная ссылка trojan://: %w", err)
	}
	password := strings.TrimSpace(u.User.Username())
	host := u.Hostname()
	port, _ := strconv.Atoi(u.Port())
	if password == "" || host == "" || port <= 0 {
		return nil, errors.New("в trojan:// не хватает пароля, хоста или порта")
	}
	q := u.Query()
	if q.Get("security") == "" {
		q.Set("security", "tls")
	}
	out := map[string]any{
		"type":        "trojan",
		"tag":         "proxy",
		"server":      host,
		"server_port": port,
		"password":    password,
	}
	applyTLS(out, q, host)
	applyTransport(out, q)
	label := firstNonEmpty(strings.TrimSpace(u.Fragment), host)
	return &ParsedVPN{
		Protocol:        ProtoTrojan,
		Server:          host,
		Port:            port,
		Label:           label,
		SingBoxOutbound: out,
	}, nil
}

// Supports both SIP002 (Outline: ss://base64(method:pass)@host:port/?outline=1#name)
// and legacy ss://base64(method:pass@host:port)#name.
func parseShadowsocks(raw string) (*ParsedVPN, error) {
	rest := raw[5:]
	label := ""
	if idx := strings.IndexByte(rest, '#'); idx >= 0 {
		frag, _ := url.QueryUnescape(rest[idx+1:])
		label = strings.TrimSpace(frag)
		rest = rest[:idx]
	}

	var method, password, host string
	var port int

	if strings.Contains(rest, "@") {
		u, err := url.Parse("ss://" + rest)
		if err != nil {
			return nil, fmt.Errorf("некорректная ссылка ss://: %w", err)
		}
		host = u.Hostname()
		port, _ = strconv.Atoi(u.Port())
		userInfo := u.User.Username()
		if pw, hasPw := u.User.Password(); hasPw {
			method = userInfo
			password = pw
		} else {
			dec, err := decodeBase64Flexible(userInfo)
			if err != nil {
				return nil, fmt.Errorf("не удалось декодировать данные ss://: %w", err)
			}
			m, p, ok := strings.Cut(string(dec), ":")
			if !ok {
				return nil, errors.New("некорректный формат method:password в ss://")
			}
			method, password = m, p
		}
	} else {
		pathPart := rest
		if qIdx := strings.IndexByte(pathPart, '?'); qIdx >= 0 {
			pathPart = pathPart[:qIdx]
		}
		dec, err := decodeBase64Flexible(strings.TrimRight(pathPart, "/"))
		if err != nil {
			return nil, fmt.Errorf("не удалось декодировать ss://: %w", err)
		}
		creds, addr, ok := strings.Cut(string(dec), "@")
		if !ok {
			return nil, errors.New("в ss:// отсутствует адрес сервера")
		}
		m, p, ok := strings.Cut(creds, ":")
		if !ok {
			return nil, errors.New("некорректный формат method:password в ss://")
		}
		method, password = m, p
		ap, err := netip.ParseAddrPort(addr)
		if err == nil {
			host = ap.Addr().String()
			port = int(ap.Port())
		} else {
			h, ps, ok := strings.Cut(addr, ":")
			if !ok {
				return nil, errors.New("в ss:// не указан порт")
			}
			host = strings.Trim(h, "[]")
			port, _ = strconv.Atoi(ps)
		}
	}

	if method == "" || password == "" || host == "" || port <= 0 {
		return nil, errors.New("в ss:// не хватает метода, пароля, хоста или порта")
	}
	if label == "" {
		label = host
	}
	out := map[string]any{
		"type":        "shadowsocks",
		"tag":         "proxy",
		"server":      host,
		"server_port": port,
		"method":      method,
		"password":    password,
	}
	return &ParsedVPN{
		Protocol:        ProtoShadowsocks,
		Server:          host,
		Port:            port,
		Label:           label,
		SingBoxOutbound: out,
	}, nil
}

func parseProxyURL(raw string) (*ParsedVPN, error) {
	u, err := url.Parse(raw)
	if err != nil {
		return nil, fmt.Errorf("некорректный URL прокси: %w", err)
	}
	host := u.Hostname()
	port, _ := strconv.Atoi(u.Port())
	scheme := strings.ToLower(u.Scheme)
	if host == "" {
		return nil, errors.New("не указан хост прокси")
	}
	if port <= 0 {
		switch scheme {
		case "https":
			port = 443
		case "socks5", "socks5h":
			port = 1080
		default:
			port = 8080
		}
	}
	proto := scheme
	if proto == "socks5h" {
		proto = ProtoSOCKS5
	}
	return &ParsedVPN{
		Protocol: proto,
		Server:   host,
		Port:     port,
		Label:    firstNonEmpty(strings.TrimSpace(u.Fragment), host),
		ProxyURL: raw,
	}, nil
}

func parseWireGuardINI(raw string) (*ParsedVPN, error) {
	wg := &WireGuardConfig{
		MTU:        1280,
		AllowedIPs: []string{"0.0.0.0/0", "::/0"},
	}
	section := ""
	for _, rawLine := range strings.Split(raw, "\n") {
		line := strings.TrimSpace(rawLine)
		if line == "" || strings.HasPrefix(line, "#") || strings.HasPrefix(line, ";") {
			continue
		}
		if strings.HasPrefix(line, "[") && strings.HasSuffix(line, "]") {
			section = strings.ToLower(strings.TrimSpace(line[1 : len(line)-1]))
			continue
		}
		k, v, ok := strings.Cut(line, "=")
		if !ok {
			continue
		}
		key := strings.ToLower(strings.TrimSpace(k))
		val := strings.TrimSpace(v)

		switch section {
		case "interface":
			switch key {
			case "privatekey":
				wg.PrivateKey = val
			case "address":
				wg.Addresses = splitCSV(val)
			case "dns":
				wg.DNS = splitCSV(val)
			case "mtu":
				if n, err := strconv.Atoi(val); err == nil && n >= 576 {
					wg.MTU = n
				}
			case "jc":
				wg.IsAmnezia = true
				wg.Jc, _ = strconv.Atoi(val)
			case "jmin":
				wg.IsAmnezia = true
				wg.Jmin, _ = strconv.Atoi(val)
			case "jmax":
				wg.IsAmnezia = true
				wg.Jmax, _ = strconv.Atoi(val)
			case "s1":
				wg.IsAmnezia = true
				wg.S1, _ = strconv.Atoi(val)
			case "s2":
				wg.IsAmnezia = true
				wg.S2, _ = strconv.Atoi(val)
			case "h1":
				wg.IsAmnezia = true
				if n, err := strconv.ParseUint(val, 10, 32); err == nil {
					wg.H1 = uint32(n)
				}
			case "h2":
				wg.IsAmnezia = true
				if n, err := strconv.ParseUint(val, 10, 32); err == nil {
					wg.H2 = uint32(n)
				}
			case "h3":
				wg.IsAmnezia = true
				if n, err := strconv.ParseUint(val, 10, 32); err == nil {
					wg.H3 = uint32(n)
				}
			case "h4":
				wg.IsAmnezia = true
				if n, err := strconv.ParseUint(val, 10, 32); err == nil {
					wg.H4 = uint32(n)
				}
			}
		case "peer":
			switch key {
			case "publickey":
				wg.PeerPublicKey = val
			case "presharedkey":
				wg.PresharedKey = val
			case "endpoint":
				wg.Endpoint = val
				h, p, err := splitHostPort(val)
				if err == nil {
					wg.Server = h
					wg.Port = p
				}
			case "allowedips":
				if items := splitCSV(val); len(items) > 0 {
					wg.AllowedIPs = items
				}
			case "persistentkeepalive":
				wg.PersistentKeepalive, _ = strconv.Atoi(val)
			}
		}
	}

	if wg.PrivateKey == "" || wg.PeerPublicKey == "" || wg.Server == "" || wg.Port <= 0 || len(wg.Addresses) == 0 {
		return nil, errors.New("в WireGuard/AmneziaWG конфиге не хватает PrivateKey, Address, PublicKey или Endpoint")
	}

	proto := ProtoWireGuard
	if wg.IsAmnezia {
		proto = ProtoAmneziaWG
	}

	var singOut map[string]any
	if !wg.IsAmnezia {
		peer := map[string]any{
			"address":    wg.Server,
			"port":       wg.Port,
			"public_key": wg.PeerPublicKey,
			"allowed_ips": wg.AllowedIPs,
		}
		if wg.PresharedKey != "" {
			peer["pre_shared_key"] = wg.PresharedKey
		}
		if wg.PersistentKeepalive > 0 {
			peer["persistent_keepalive_interval"] = wg.PersistentKeepalive
		}
		singOut = map[string]any{
			"type":          "wireguard",
			"tag":           "proxy",
			"private_key":   wg.PrivateKey,
			"address":       wg.Addresses,
			"mtu":           wg.MTU,
			"peers":         []map[string]any{peer},
			"system":        false,
			"server":        wg.Server,
			"server_port":   wg.Port,
			"peer_public_key": wg.PeerPublicKey,
		}
		if wg.PresharedKey != "" {
			singOut["pre_shared_key"] = wg.PresharedKey
		}
	}

	return &ParsedVPN{
		Protocol:        proto,
		Server:          wg.Server,
		Port:            wg.Port,
		Label:           wg.Server,
		SingBoxOutbound: singOut,
		WG:              wg,
	}, nil
}

func (w *WireGuardConfig) Base64ToHex(b64 string) (string, error) {
	b, err := decodeBase64Flexible(b64)
	if err != nil {
		return "", err
	}
	return hex.EncodeToString(b), nil
}

func applyTLS(out map[string]any, q url.Values, defaultHost string) {
	sec := strings.ToLower(strings.TrimSpace(q.Get("security")))
	if sec == "" || sec == "none" {
		return
	}
	sni := firstNonEmpty(strings.TrimSpace(q.Get("sni")), strings.TrimSpace(q.Get("host")), defaultHost)
	tls := map[string]any{
		"enabled":     true,
		"server_name": sni,
	}
	if strings.EqualFold(q.Get("allowInsecure"), "1") || strings.EqualFold(q.Get("insecure"), "1") {
		tls["insecure"] = true
	}
	if alpn := splitCSV(q.Get("alpn")); len(alpn) > 0 {
		tls["alpn"] = alpn
	}
	fp := strings.TrimSpace(q.Get("fp"))
	if sec == "reality" {
		if fp == "" {
			fp = "chrome"
		}
		tls["utls"] = map[string]any{
			"enabled":     true,
			"fingerprint": fp,
		}
		tls["reality"] = map[string]any{
			"enabled":    true,
			"public_key": strings.TrimSpace(q.Get("pbk")),
			"short_id":   strings.TrimSpace(q.Get("sid")),
		}
	} else if fp != "" {
		tls["utls"] = map[string]any{
			"enabled":     true,
			"fingerprint": fp,
		}
	}
	out["tls"] = tls
}

func applyTransport(out map[string]any, q url.Values) {
	trType := strings.ToLower(strings.TrimSpace(q.Get("type")))
	switch trType {
	case "ws":
		tr := map[string]any{"type": "ws"}
		if p := strings.TrimSpace(q.Get("path")); p != "" {
			tr["path"] = p
		}
		if h := strings.TrimSpace(q.Get("host")); h != "" {
			tr["headers"] = map[string]any{"Host": h}
		}
		out["transport"] = tr
	case "grpc":
		tr := map[string]any{"type": "grpc"}
		if sn := firstNonEmpty(strings.TrimSpace(q.Get("serviceName")), strings.TrimSpace(q.Get("path"))); sn != "" {
			tr["service_name"] = sn
		}
		out["transport"] = tr
	case "http", "h2":
		tr := map[string]any{"type": "http"}
		if p := strings.TrimSpace(q.Get("path")); p != "" {
			tr["path"] = p
		}
		if h := strings.TrimSpace(q.Get("host")); h != "" {
			tr["host"] = []string{h}
		}
		out["transport"] = tr
	case "httpupgrade":
		tr := map[string]any{"type": "httpupgrade"}
		if p := strings.TrimSpace(q.Get("path")); p != "" {
			tr["path"] = p
		}
		if h := strings.TrimSpace(q.Get("host")); h != "" {
			tr["host"] = h
		}
		out["transport"] = tr
	}
}

func decodeBase64Flexible(s string) ([]byte, error) {
	s = strings.TrimSpace(s)
	s = strings.ReplaceAll(s, "-", "+")
	s = strings.ReplaceAll(s, "_", "/")
	if m := len(s) % 4; m != 0 {
		s += strings.Repeat("=", 4-m)
	}
	return base64.StdEncoding.DecodeString(s)
}

func splitCSV(s string) []string {
	var out []string
	for _, part := range strings.Split(s, ",") {
		if p := strings.TrimSpace(part); p != "" {
			out = append(out, p)
		}
	}
	return out
}

func splitHostPort(endpoint string) (string, int, error) {
	endpoint = strings.TrimSpace(endpoint)
	if ap, err := netip.ParseAddrPort(endpoint); err == nil {
		return ap.Addr().String(), int(ap.Port()), nil
	}
	idx := strings.LastIndexByte(endpoint, ':')
	if idx <= 0 || idx == len(endpoint)-1 {
		return "", 0, errors.New("invalid endpoint")
	}
	host := strings.Trim(endpoint[:idx], "[]")
	port, err := strconv.Atoi(endpoint[idx+1:])
	if err != nil || port <= 0 {
		return "", 0, errors.New("invalid port")
	}
	return host, port, nil
}

func strVal(v any) string {
	switch x := v.(type) {
	case string:
		return strings.TrimSpace(x)
	case float64:
		return strconv.Itoa(int(x))
	default:
		return ""
	}
}

func intVal(v any) int {
	switch x := v.(type) {
	case float64:
		return int(x)
	case int:
		return x
	case string:
		n, _ := strconv.Atoi(strings.TrimSpace(x))
		return n
	default:
		return 0
	}
}

func firstNonEmpty(vals ...string) string {
	for _, v := range vals {
		if v != "" {
			return v
		}
	}
	return ""
}
