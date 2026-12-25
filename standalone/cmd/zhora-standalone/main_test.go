package main

import (
	"context"
	"testing"
	"time"
)

func TestIsClockAndHostReady(t *testing.T) {
	ctx := context.Background()
	oldTime := time.Date(1970, 1, 1, 0, 0, 15, 0, time.UTC)
	newTime := time.Date(2026, 12, 22, 18, 0, 0, 0, time.UTC)

	if isClockAndHostReady(ctx, oldTime, "198.51.100.1") {
		t.Fatal("expected 1970 clock to be not ready")
	}
	if !isClockAndHostReady(ctx, newTime, "198.51.100.1") {
		t.Fatal("expected IP server with 2026 clock to skip DNS and be ready")
	}
	if !isClockAndHostReady(ctx, newTime, "") {
		t.Fatal("expected empty server with 2026 clock to be ready")
	}
}
