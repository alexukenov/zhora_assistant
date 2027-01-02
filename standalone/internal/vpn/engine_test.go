package vpn

import (
	"context"
	"encoding/json"
	"errors"
	"strings"
	"testing"

	"github.com/alexukenov/zhora_assistant/standalone/internal/config"
	"github.com/sagernet/sing-box/option"
)

func TestVPNConfigBindAddress(t *testing.T) {
	var cfg config.VPNConfig
	if err := json.Unmarshal([]byte(`{"enabled":true,"config":"vless://x","bind_address":"192.0.2.10"}`), &cfg); err != nil {
		t.Fatalf("unmarshal failed: %v", err)
	}
	if cfg.BindAddress != "192.0.2.10" {
		t.Fatalf("expected bind_address 192.0.2.10, got %q", cfg.BindAddress)
	}

	out := map[string]any{"type": "vless"}
	applySingBoxBindAddress(out, "192.0.2.10")
	if got := out["inet4_bind_address"]; got != "192.0.2.10" {
		t.Fatalf("expected inet4_bind_address=192.0.2.10, got %#v", got)
	}

	outBad := map[string]any{"type": "vless"}
	applySingBoxBindAddress(outBad, "not-an-ip")
	if _, exists := outBad["inet4_bind_address"]; exists {
		t.Fatalf("did not expect inet4_bind_address for invalid IP")
	}

	outV6 := map[string]any{"type": "vless"}
	applySingBoxBindAddress(outV6, "2001:db8::1")
	if _, exists := outV6["inet4_bind_address"]; exists {
		t.Fatalf("did not expect inet4_bind_address for IPv6")
	}
}

func TestBuildSingBoxConfigBytesSingleAndMultiNodeURLTest(t *testing.T) {
	n1, err := Parse("vless://11111111-2222-3333-4444-555555555555@n1.example.com:443?security=tls#N1")
	if err != nil {
		t.Fatalf("parse n1: %v", err)
	}
	n2, err := Parse("trojan://secret-pass@n2.example.com:443#N2")
	if err != nil {
		t.Fatalf("parse n2: %v", err)
	}
	n3, err := Parse("ss://Y2hhY2hhMjAtaWV0Zi1wb2x5MTMwNTpwYXNz@n3.example.com:8388#N3")
	if err != nil {
		t.Fatalf("parse n3: %v", err)
	}

	// Single node stays plain outbound "proxy".
	singleBytes, err := buildSingBoxConfigBytes([]*ParsedVPN{n1}, "127.0.0.1:10808", "")
	if err != nil {
		t.Fatalf("single build: %v", err)
	}
	var singleMap map[string]any
	if err := json.Unmarshal(singleBytes, &singleMap); err != nil {
		t.Fatalf("unmarshal single: %v", err)
	}
	if strings.Contains(string(singleBytes), `"urltest"`) {
		t.Fatalf("did not expect urltest for single node: %s", string(singleBytes))
	}
	ctx := minimalBoxContext(context.Background())
	var singleOpts option.Options
	if err := singleOpts.UnmarshalJSONContext(ctx, singleBytes); err != nil {
		t.Fatalf("sing-box rejected single config: %v", err)
	}

	// Multi-node wraps proxy-0..proxy-2 inside urltest group tagged "proxy".
	multiBytes, err := buildSingBoxConfigBytes([]*ParsedVPN{n1, n2, n3}, "127.0.0.1:10808", "192.0.2.10")
	if err != nil {
		t.Fatalf("multi build: %v", err)
	}
	var multiMap struct {
		Outbounds []map[string]any `json:"outbounds"`
	}
	if err := json.Unmarshal(multiBytes, &multiMap); err != nil {
		t.Fatalf("unmarshal multi: %v", err)
	}
	var foundURLTest bool
	for _, ob := range multiMap.Outbounds {
		if ob["tag"] == "proxy" && ob["type"] == "urltest" {
			foundURLTest = true
			if ob["interrupt_exist_connections"] != true {
				t.Fatalf("expected interrupt_exist_connections=true on urltest, got %#v", ob["interrupt_exist_connections"])
			}
			rawObs, _ := json.Marshal(ob["outbounds"])
			if string(rawObs) != `["proxy-0","proxy-1","proxy-2"]` {
				t.Fatalf("unexpected urltest outbounds: %s", string(rawObs))
			}
		}
		if ob["tag"] == "proxy-0" && ob["inet4_bind_address"] != "192.0.2.10" {
			t.Fatalf("expected bind address on proxy-0, got %#v", ob["inet4_bind_address"])
		}
	}
	if !foundURLTest {
		t.Fatalf("expected urltest group tagged proxy, got: %s", string(multiBytes))
	}
	var multiOpts option.Options
	if err := multiOpts.UnmarshalJSONContext(ctx, multiBytes); err != nil {
		t.Fatalf("sing-box rejected multi-node urltest config: %v", err)
	}
}

func TestConfigRedactSecretsIncludesVPNAndFallbacks(t *testing.T) {
	cfg := config.Default()
	cfg.VPN.Config = "vless://primary-secret-token@p.example.com:443#P"
	cfg.VPN.FallbackConfigs = []string{
		"trojan://fallback-secret-1@f1.example.com:443#F1",
		"ss://ZmFsbGJhY2stc2VjcmV0LTI=@f2.example.com:8388#F2",
	}
	red := cfg.RedactSecrets(cfg.VPN.Config + " | " + strings.Join(cfg.VPN.FallbackConfigs, " | "))
	if strings.Contains(red, "primary-secret-token") || strings.Contains(red, "fallback-secret-1") || strings.Contains(red, "ZmFsbGJhY2stc2VjcmV0LTI=") {
		t.Fatalf("expected VPN secrets redacted, got %q", red)
	}
}

func TestVPNTransportErrDetectsDeadlineExceededAndImmediateFailover(t *testing.T) {
	if !isVPNTransportErr(context.DeadlineExceeded) {
		t.Fatal("expected context.DeadlineExceeded to be a VPN transport error")
	}
	if !isVPNTransportErr(errors.New(`Post "https://example.com": context deadline exceeded`)) {
		t.Fatal("expected wrapped deadline exceeded to be a VPN transport error")
	}
	if !isImmediateFailoverErr(context.DeadlineExceeded) {
		t.Fatal("expected context.DeadlineExceeded to trigger immediate failover")
	}
	if !isImmediateFailoverErr(errors.New("net/http: TLS handshake timeout")) {
		t.Fatal("expected TLS handshake timeout to trigger immediate failover")
	}
	if isImmediateFailoverErr(errors.New("unexpected EOF")) {
		t.Fatal("expected single EOF not to trigger immediate failover")
	}
}
