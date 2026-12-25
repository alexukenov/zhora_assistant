package vpn

import (
	"encoding/base64"
	"encoding/json"
	"testing"
)

func TestParseVLESSReality(t *testing.T) {
	uri := "vless://11111111-2222-3333-4444-555555555555@example.com:443?encryption=none&flow=xtls-rprx-vision&security=reality&sni=www.cloudflare.com&fp=chrome&pbk=PUBKEY123&sid=ab12cd&type=tcp#MyServer"
	p, err := Parse(uri)
	if err != nil {
		t.Fatalf("unexpected error: %v", err)
	}
	if p.Protocol != ProtoVLESS || p.Server != "example.com" || p.Port != 443 || p.Label != "MyServer" {
		t.Fatalf("unexpected meta: %+v", p)
	}
	tls := p.SingBoxOutbound["tls"].(map[string]any)
	reality := tls["reality"].(map[string]any)
	if reality["public_key"] != "PUBKEY123" || reality["short_id"] != "ab12cd" {
		t.Fatalf("unexpected reality: %+v", reality)
	}
	if p.SingBoxOutbound["flow"] != "xtls-rprx-vision" {
		t.Fatalf("missing flow")
	}
}

func TestParseVLESSTLSWS(t *testing.T) {
	uri := "vless://11111111-2222-3333-4444-555555555555@ws.example.com:8443?security=tls&sni=ws.example.com&type=ws&path=%2Fws&host=ws.example.com#WS"
	p, err := Parse(uri)
	if err != nil {
		t.Fatalf("unexpected error: %v", err)
	}
	tr := p.SingBoxOutbound["transport"].(map[string]any)
	if tr["type"] != "ws" || tr["path"] != "/ws" {
		t.Fatalf("unexpected transport: %+v", tr)
	}
}

func TestParseVMess(t *testing.T) {
	rawJSON, _ := json.Marshal(map[string]any{
		"v": "2", "ps": "VMessNode", "add": "vm.example.com", "port": 443,
		"id": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee", "aid": 0, "net": "ws",
		"host": "vm.example.com", "path": "/ray", "tls": "tls", "sni": "vm.example.com",
	})
	uri := "vmess://" + base64.StdEncoding.EncodeToString(rawJSON)
	p, err := Parse(uri)
	if err != nil {
		t.Fatalf("unexpected error: %v", err)
	}
	if p.Protocol != ProtoVMess || p.Server != "vm.example.com" || p.Port != 443 || p.Label != "VMessNode" {
		t.Fatalf("unexpected meta: %+v", p)
	}
}

func TestParseTrojan(t *testing.T) {
	uri := "trojan://secretpass@tr.example.com:443?sni=tr.example.com&type=grpc&serviceName=grpcsvc#Trojan"
	p, err := Parse(uri)
	if err != nil {
		t.Fatalf("unexpected error: %v", err)
	}
	if p.Protocol != ProtoTrojan || p.Server != "tr.example.com" || p.Port != 443 {
		t.Fatalf("unexpected meta: %+v", p)
	}
	tr := p.SingBoxOutbound["transport"].(map[string]any)
	if tr["type"] != "grpc" || tr["service_name"] != "grpcsvc" {
		t.Fatalf("unexpected grpc transport: %+v", tr)
	}
}

func TestParseShadowsocksOutlineAndLegacy(t *testing.T) {
	creds := base64.RawURLEncoding.EncodeToString([]byte("chacha20-ietf-poly1305:mysecret"))
	outline := "ss://" + creds + "@ss.example.com:8388/?outline=1#OutlineKey"
	p, err := Parse(outline)
	if err != nil {
		t.Fatalf("outline parse error: %v", err)
	}
	if p.Protocol != ProtoShadowsocks || p.Server != "ss.example.com" || p.Port != 8388 || p.Label != "OutlineKey" {
		t.Fatalf("unexpected outline meta: %+v", p)
	}
	if p.SingBoxOutbound["method"] != "chacha20-ietf-poly1305" || p.SingBoxOutbound["password"] != "mysecret" {
		t.Fatalf("unexpected creds: %+v", p.SingBoxOutbound)
	}

	legacy := "ss://" + base64.StdEncoding.EncodeToString([]byte("aes-256-gcm:pass123@1.2.3.4:9000")) + "#Legacy"
	p2, err := Parse(legacy)
	if err != nil {
		t.Fatalf("legacy parse error: %v", err)
	}
	if p2.Server != "1.2.3.4" || p2.Port != 9000 || p2.Label != "Legacy" {
		t.Fatalf("unexpected legacy meta: %+v", p2)
	}
}

func TestParseWireGuardAndAmneziaWG(t *testing.T) {
	wgConf := `
[Interface]
PrivateKey = AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=
Address = 10.0.0.2/32
DNS = 1.1.1.1
MTU = 1280

[Peer]
PublicKey = BBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB=
Endpoint = 198.51.100.10:51820
AllowedIPs = 0.0.0.0/0, ::/0
PersistentKeepalive = 25
`
	p, err := Parse(wgConf)
	if err != nil {
		t.Fatalf("wg parse error: %v", err)
	}
	if p.Protocol != ProtoWireGuard || p.Server != "198.51.100.10" || p.Port != 51820 {
		t.Fatalf("unexpected wg meta: %+v", p)
	}
	if p.WG.IsAmnezia {
		t.Fatalf("expected standard wireguard")
	}

	awgConf := `
[Interface]
PrivateKey = AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=
Address = 10.8.1.2/32
Jc = 4
Jmin = 40
Jmax = 70
S1 = 15
S2 = 25
H1 = 123456
H2 = 234567
H3 = 345678
H4 = 456789

[Peer]
PublicKey = BBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB=
Endpoint = 203.0.113.5:443
AllowedIPs = 0.0.0.0/0
`
	pa, err := Parse(awgConf)
	if err != nil {
		t.Fatalf("awg parse error: %v", err)
	}
	if pa.Protocol != ProtoAmneziaWG || !pa.WG.IsAmnezia {
		t.Fatalf("expected amneziawg, got %+v", pa)
	}
	if pa.WG.Jc != 4 || pa.WG.Jmin != 40 || pa.WG.Jmax != 70 || pa.WG.S1 != 15 || pa.WG.S2 != 25 || pa.WG.H1 != 123456 || pa.WG.H4 != 456789 {
		t.Fatalf("unexpected awg params: %+v", pa.WG)
	}
}

func TestParseSOCKS5(t *testing.T) {
	p, err := Parse("socks5://user:pass@127.0.0.1:1080#Local")
	if err != nil {
		t.Fatalf("socks5 error: %v", err)
	}
	if p.Protocol != ProtoSOCKS5 || p.Server != "127.0.0.1" || p.Port != 1080 || p.Label != "Local" {
		t.Fatalf("unexpected socks5 meta: %+v", p)
	}
}

func TestParseTraceIP(t *testing.T) {
	trace := "fl=123f45\nh=1.1.1.1\nip=198.51.100.42\nts=1700000000.123\n"
	if got := parseTraceIP(trace); got != "198.51.100.42" {
		t.Fatalf("expected 198.51.100.42, got %q", got)
	}
	if got := parseTraceIP("fl=123f45\n  ip= 203.0.113.9 \n"); got != "203.0.113.9" {
		t.Fatalf("expected 203.0.113.9, got %q", got)
	}
	if got := parseTraceIP("fl=123f45\nh=1.1.1.1\n"); got != "" {
		t.Fatalf("expected empty string, got %q", got)
	}
}
