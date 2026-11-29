package main

import (
	"context"
	"os"
	"os/exec"
	"testing"
	"time"
)

// Use a private test display, never send synthetic PTT keys to the desktop.
// Run with: xvfb-run -a env MIC_PTT_TEST_XTEST=1 go test -run TestXTestSession
func TestXTestSession(t *testing.T) {
	if os.Getenv("MIC_PTT_TEST_XTEST") != "1" {
		t.Skip("requires xvfb-run and xdotool")
	}
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	events := make(chan bool, 16)
	done := make(chan struct{})
	go func() {
		defer close(done)
		xTestSession(ctx, func() bool { return false }, func(down, lost bool) {
			if !lost {
				events <- down
			}
		})
	}()
	expect := func(want bool) {
		t.Helper()
		select {
		case got := <-events:
			if got != want {
				t.Fatalf("button down = %t, want %t", got, want)
			}
		case <-done:
			t.Fatal("XTEST listener stopped early")
		case <-ctx.Done():
			t.Fatal("timed out waiting for XTEST input")
		}
	}
	expect(false)
	cmd := exec.CommandContext(ctx, "xdotool", "keydown", "Insert", "sleep", "0.1", "keyup", "Insert", "keydown", "Insert", "keyup", "Insert")
	if output, err := cmd.CombinedOutput(); err != nil {
		t.Fatalf("xdotool: %v: %s", err, output)
	}
	for _, want := range []bool{true, false, true, false} {
		expect(want)
	}
}
