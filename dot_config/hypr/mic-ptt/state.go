package main

import "time"

const releaseDelay = 50 * time.Millisecond

type inputEvent struct {
	source string
	down   bool
	lost   bool // not a deliberate release
}

type pttState struct {
	held, blocked map[string]bool
	deadline      time.Time
}

type pttAction uint8

const (
	nothing pttAction = iota
	unmute
	muteWithCue
	muteSilently
)

func newPTT() *pttState {
	return &pttState{held: make(map[string]bool), blocked: make(map[string]bool)}
}

func (s *pttState) input(e inputEvent, now time.Time) pttAction {
	if e.lost {
		if s.held[e.source] || !s.deadline.IsZero() {
			return s.reset()
		}
		return nothing
	}
	if !e.down {
		delete(s.blocked, e.source)
		if s.held[e.source] {
			delete(s.held, e.source)
			if len(s.held) == 0 {
				s.deadline = now.Add(releaseDelay)
			}
		}
		return nothing
	}
	if s.blocked[e.source] {
		return nothing
	}
	opening := len(s.held) == 0 && s.deadline.IsZero()
	s.held[e.source] = true
	s.deadline = time.Time{}
	if opening {
		return unmute
	}
	return nothing
}

func (s *pttState) tick(now time.Time) pttAction {
	if !s.deadline.IsZero() && !now.Before(s.deadline) {
		s.deadline = time.Time{}
		return muteWithCue
	}
	return nothing
}

func (s *pttState) reset() pttAction {
	for source := range s.held {
		s.blocked[source] = true
	}
	clear(s.held)
	s.deadline = time.Time{}
	return muteSilently
}
