package main

import (
	"reflect"
	"testing"
	"time"
)

func TestHoldAndDebounce(t *testing.T) {
	s := newPTT()
	now := time.Now()
	key := inputEvent{source: "keyboard", down: true}
	pad := inputEvent{source: "controller", down: true}
	var actions []pttAction
	add := func(action pttAction) {
		if action != nothing {
			actions = append(actions, action)
		}
	}
	add(s.input(key, now))
	add(s.input(pad, now))
	key.down = false
	add(s.input(key, now))
	add(s.tick(now.Add(time.Second))) // controller still held
	pad.down = false
	add(s.input(pad, now))
	add(s.tick(now.Add(49 * time.Millisecond)))
	key.down = true
	add(s.input(key, now.Add(49*time.Millisecond)))
	add(s.tick(now.Add(50 * time.Millisecond))) // canceled
	key.down = false
	add(s.input(key, now.Add(51*time.Millisecond)))
	add(s.tick(now.Add(101 * time.Millisecond)))
	add(s.tick(now.Add(time.Second)))
	if want := []pttAction{unmute, muteWithCue}; !reflect.DeepEqual(actions, want) {
		t.Fatalf("actions = %v, want %v", actions, want)
	}
}

func TestLostInputRequiresRelease(t *testing.T) {
	s := newPTT()
	now := time.Now()
	steps := []struct {
		e    inputEvent
		want pttAction
	}{
		{inputEvent{source: "hid", down: true}, unmute},
		{inputEvent{source: "x11", down: true}, nothing},
		{inputEvent{source: "hid", lost: true}, muteSilently},
		{inputEvent{source: "x11", down: true}, nothing},
		{inputEvent{source: "x11", lost: true}, nothing},
		{inputEvent{source: "x11", down: true}, nothing},
		{inputEvent{source: "x11"}, nothing},
		{inputEvent{source: "x11", down: true}, unmute},
	}
	for i, step := range steps {
		if got := s.input(step.e, now); got != step.want {
			t.Fatalf("step %d: got %v, want %v", i, got, step.want)
		}
	}
	s.input(inputEvent{source: "x11"}, now)
	if got := s.reset(); got != muteSilently || s.tick(now.Add(time.Second)) != nothing {
		t.Fatal("resume must silently cancel a pending release")
	}
}

func TestControllerReport(t *testing.T) {
	report := make([]byte, 46)
	if _, valid := controllerR5(report); valid {
		t.Fatal("unrecognized report accepted")
	}
	for _, id := range []byte{0x42, 0x45, 0x47} {
		report[0], report[3] = id, 1
		if down, valid := controllerR5(report); !down || !valid {
			t.Fatalf("R5 not detected for report %#x", id)
		}
		report[3] = 0
		if down, valid := controllerR5(report); down || !valid {
			t.Fatalf("R5 release not detected for report %#x", id)
		}
	}
}

func TestEmbeddedCue(t *testing.T) {
	pcm, rate, channels, err := parseCue(wave)
	if err != nil || rate != 48000 || channels != 1 || len(pcm) < 2 || pcm[0] != 0 || pcm[1] != 0 {
		t.Fatalf("bad embedded cue: %d bytes, %d Hz, %d channels, %v", len(pcm), rate, channels, err)
	}
}
