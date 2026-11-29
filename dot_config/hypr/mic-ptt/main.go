package main

import (
	"context"
	"errors"
	"flag"
	"log"
	"os"
	"os/signal"
	"sync/atomic"
	"syscall"
	"time"
)

const (
	pollInterval = 10 * time.Millisecond
	callCache    = 250 * time.Millisecond
)

type callResult struct {
	id     uint64
	inCall bool
}

func watchCalls(ctx context.Context, requests <-chan uint64, results chan<- callResult) {
	var state callState
	defer state.close()
	for {
		select {
		case <-ctx.Done():
			return
		case id := <-requests:
			result := callResult{id, state.inCall()}
			select {
			case results <- result:
			case <-ctx.Done():
				return
			}
		}
	}
}

func run(ctx context.Context, check bool) error {
	audio, err := connectAudio(ctx, !check)
	if err != nil {
		return err
	}
	defer audio.close()
	if check {
		log.Print("PulseAudio connection OK; no audio changes made")
		var call callState
		defer call.close()
		log.Printf("Discord in call: %t", call.inCall())
		return nil
	}

	ctx, cancel := context.WithCancel(ctx)
	defer cancel()
	var epoch atomic.Uint64
	xevents := make(chan xtestEvent, 64)
	go watchXTest(ctx, &epoch, xevents)
	requests, results := make(chan uint64, 1), make(chan callResult, 1)
	go watchCalls(ctx, requests, results)

	state := newPTT()
	devices := make(localInputs)
	defer func() {
		for path := range devices {
			devices.drop(path, nil)
		}
	}()

	var lastCheck time.Time
	var requestID uint64
	var cueReady bool
	requestCall := func(now time.Time) {
		if now.Sub(lastCheck) < callCache {
			return
		}
		select {
		case requests <- requestID + 1:
			requestID++
			lastCheck, cueReady = now, false
		default: // never wait on Discord's log
		}
	}
	requestCall(time.Now())
	apply := func(action pttAction, now time.Time) {
		switch action {
		case unmute:
			audio.setMuted(false)
			requestCall(now)
		case muteWithCue:
			audio.setMuted(true)
			if cueReady {
				audio.playCue()
			}
		case muteSilently:
			audio.setMuted(true)
			requestID++ // discard a result selected before input became unreliable
			lastCheck, cueReady = time.Time{}, false
		}
	}

	tick := time.NewTicker(pollInterval)
	defer tick.Stop()
	lastMono, lastBoot := time.Now(), bootTime()
	var nextDiscovery time.Time
	for {
		var localPoll bool
		var xevent *xtestEvent
		select {
		case <-ctx.Done():
			return nil
		case <-tick.C:
			localPoll = true
		case event := <-xevents:
			xevent = &event
		case result := <-results:
			if result.id == requestID {
				cueReady = result.inCall
			}
		}
		now, boot := time.Now(), bootTime()
		emit := func(event inputEvent) { apply(state.input(event, now), now) }
		gap := now.Sub(lastMono)
		if (boot-lastBoot)-gap > 500*time.Millisecond || gap > 2*time.Second {
			epoch.Add(1)
			apply(state.reset(), now)
			for path, d := range devices {
				if !d.resync() {
					devices.drop(path, emit)
				} else if d.armed {
					emit(inputEvent{source: path})
				}
			}
			log.Print("Resumed after input gap: muted silently")
		}
		lastMono, lastBoot = now, boot
		if xevent != nil && xevent.epoch == epoch.Load() {
			emit(xevent.inputEvent)
		}
		if localPoll {
			if !now.Before(nextDiscovery) {
				devices.discover(emit)
				nextDiscovery = now.Add(time.Second)
			}
			for path, d := range devices {
				if !d.read(now, emit) {
					devices.drop(path, emit)
				}
			}
		}
		apply(state.tick(now), now)
		if err := audio.pump(); err != nil {
			return err
		}
	}
}

func main() {
	log.SetFlags(0)
	check := flag.Bool("check", false, "check PulseAudio and Discord without changing audio or watching input")
	flag.Parse()
	if flag.NArg() != 0 {
		flag.Usage()
		os.Exit(2)
	}
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	if err := run(ctx, *check); err != nil && !errors.Is(err, context.Canceled) {
		log.Fatal(err)
	}
}
