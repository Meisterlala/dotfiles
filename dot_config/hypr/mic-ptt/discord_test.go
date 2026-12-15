package main

import (
	"fmt"
	"os"
	"path/filepath"
	"testing"
	"time"
)

func TestDiscordCapture(t *testing.T) {
	for _, tc := range []struct {
		name, binary, app, node, media string
		want                           bool
	}{
		{"Phoenix native capture", "", "Discord", "discord-capture", "Discord capture", true},
		{"Discord name alone", "", "Discord", "", "", false},
		{"Other Discord audio", "discord-phoenix", "Discord", "discord-playback", "Discord playback", false},
		{"Different app", "", "Other", "discord-capture", "Discord capture", false},
		{"Legacy Discord", "Discord", "", "", "", true},
		{"Yurios", "yurios-desktop-shell", "", "", "", true},
		{"Other Electron app", "electron", "", "", "", false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			if got := isTargetCapture(tc.binary, "", tc.app, tc.node, tc.media); got != tc.want {
				t.Fatalf("matched capture = %v, want %v", got, tc.want)
			}
		})
	}
}

func TestLegacyCallLog(t *testing.T) {
	s := callState{legacySince: "2026-12-15 17:46:03"}
	const connected = "RTC connection state: RTC_CONNECTING => RTC_CONNECTED"
	for _, tc := range []struct {
		timestamp, context, event string
		want                      bool
	}{
		{"17:46:02", "default", connected, false},
		{"17:46:04", "stream", connected, false},
		{"17:46:05", "default", connected, true},
		{"17:46:06", "stream", "Destroy RTCConnection", true},
		{"17:46:07", "default", "Destroy RTCConnection", false},
		{"17:46:08", "default", connected, true},
		{"17:46:09", "", "[BUILD INFO]", false},
	} {
		path := filepath.Join(t.TempDir(), "renderer_js.log")
		line := fmt.Sprintf("[2026-12-15 %s.123] [info] [RTCConnection(123, %s)] %s\n", tc.timestamp, tc.context, tc.event)
		if err := os.WriteFile(path, []byte(line), 0600); err != nil {
			t.Fatal(err)
		}
		file, err := os.Open(path)
		if err != nil {
			t.Fatal(err)
		}
		err = s.readEvents(file)
		file.Close()
		if err != nil {
			t.Fatal(err)
		}
		if s.connected != tc.want {
			t.Fatalf("%s: in call = %v, want %v", tc.event, s.connected, tc.want)
		}
	}
}

func TestPhoenixCallLog(t *testing.T) {
	s := callState{proc: discordProcess{phoenix: true}, since: time.Date(2026, 12, 15, 16, 46, 3, 0, time.UTC)}
	defer s.close()
	path := filepath.Join(t.TempDir(), "discord-desktop.log")
	file, err := os.Create(path)
	if err != nil {
		t.Fatal(err)
	}
	defer file.Close()
	line := func(timestamp, target, message, context, state string) string {
		return fmt.Sprintf(`{"timestamp":%q,"target":%q,"message":%q,"fields":{"context":%q,"state":%q}}`, timestamp, target, message, context, state)
	}
	const (
		fresh = "2026-12-15T16:46:15.894Z"
		voice = "libdiscord::ops::voice"
		state = "voice: call state"
		ended = "voice: call ended"
	)
	for _, tc := range []struct {
		name, data string
		want       bool
	}{
		{"previous process", line("2026-12-15T16:46:02.894Z", voice, state, "default", "connected") + "\n", false},
		{"screen share alone", line(fresh, voice, state, "stream", "connected") + "\n", false},
		{"voice connection", line(fresh, voice, state, "default", "connected") + "\n", true},
		{"screen share ends", line(fresh, voice, ended, "stream", "") + "\n", true},
		{"unrelated logger", line(fresh, "other", ended, "default", "") + "\n", true},
		{"voice reconnects", line(fresh, voice, state, "default", "connecting_media") + "\n", false},
		{"partial write", line(fresh, voice, state, "default", "connected"), false},
		{"completed write", "\n", true},
		{"voice call ends", line(fresh, voice, ended, "default", "") + "\n", false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			if _, err := file.WriteString(tc.data); err != nil {
				t.Fatal(err)
			}
			if err := s.follow(path); err != nil {
				t.Fatal(err)
			}
			if s.connected != tc.want {
				t.Fatalf("in call = %v, want %v", s.connected, tc.want)
			}
		})
	}
}
