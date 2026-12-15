package main

/*
#cgo pkg-config: libpulse
#include "pulse.h"
*/
import "C"

import (
	"context"
	_ "embed"
	"encoding/binary"
	"errors"
	"fmt"
	"log"
	"os"
	"path/filepath"
	"strings"
	"time"
	"unsafe"
)

//go:embed release.wav
var wave []byte

type pulseAudio struct {
	native   *C.pulse_audio
	upload   []byte
	cueReady bool
}

func isTargetCapture(binary, pid, app, node, media string) bool {
	// Phoenix's native PipeWire capture node has no process metadata on
	// the PulseAudio source output. Match its full observed identity.
	if app == "Discord" && node == "discord-capture" && media == "Discord capture" {
		return true
	}
	if binary == "electron" && pid != "" && strings.Trim(pid, "0123456789") == "" {
		args, _ := os.ReadFile(filepath.Join("/proc", pid, "cmdline"))
		for _, arg := range strings.Split(string(args), "\x00") {
			if path, ok := strings.CutPrefix(arg, "--user-data-dir="); ok {
				binary = filepath.Base(filepath.Clean(path))
				break
			}
		}
	}
	return binary == "Discord" || binary == "yurios-desktop-shell"
}

//export target_capture
func target_capture(binary, pid, app, node, media *C.char) C.int {
	if isTargetCapture(C.GoString(binary), C.GoString(pid), C.GoString(app), C.GoString(node), C.GoString(media)) {
		return 1
	}
	return 0
}

func connectAudio(ctx context.Context, control bool) (*pulseAudio, error) {
	mode := C.int(0)
	if control {
		mode = 1
	}
	a := &pulseAudio{native: C.pulse_open(mode)}
	if a.native == nil {
		return nil, errors.New("could not connect to PulseAudio")
	}
	if err := a.wait(ctx, 5*time.Second, func() bool {
		return C.pa_context_get_state(a.native.context) == C.PA_CONTEXT_READY
	}); err != nil {
		a.close()
		return nil, fmt.Errorf("connecting to PulseAudio: %w", err)
	}
	C.pulse_listen(a.native)
	if err := a.wait(ctx, 2*time.Second, func() bool { return a.native.pending == 0 }); err != nil {
		a.close()
		return nil, fmt.Errorf("initializing capture streams: %w", err)
	}
	if control {
		a.prepareCue()
	}
	return a, nil
}

func (a *pulseAudio) wait(ctx context.Context, timeout time.Duration, done func() bool) error {
	ctx, cancel := context.WithTimeout(ctx, timeout)
	defer cancel()
	tick := time.NewTicker(5 * time.Millisecond)
	defer tick.Stop()
	for {
		if err := a.pump(); err != nil {
			return err
		}
		if done() {
			return nil
		}
		select {
		case <-ctx.Done():
			return ctx.Err()
		case <-tick.C:
		}
	}
}

func (a *pulseAudio) setMuted(muted bool) {
	value := C.int(0)
	if muted {
		value = 1
	}
	C.pulse_mute(a.native, value)
}

func (a *pulseAudio) close() {
	if a.native.control != 0 && C.pa_context_get_state(a.native.context) == C.PA_CONTEXT_READY {
		a.setMuted(true)
		if a.cueReady {
			C.pulse_cue_remove(a.native)
		}
		// Try to remute even when an earlier operation failed.
		a.native.failed = 0
		if err := a.wait(context.Background(), time.Second, func() bool { return a.native.pending == 0 }); err != nil {
			log.Printf("Could not confirm shutdown mute: %v", err)
		}
	}
	C.pulse_close(a.native)
}

func (a *pulseAudio) pump() error {
	if C.pulse_pump(a.native) < 0 {
		return fmt.Errorf("PulseAudio connection or request failed: %s", C.GoString(C.pulse_error(a.native)))
	}
	a.pumpUpload()
	return nil
}

func parseCue(wav []byte) ([]byte, int, int, error) {
	bad := errors.New("release cue must be a 16-bit PCM WAV")
	if len(wav) < 12 || string(wav[:4]) != "RIFF" || string(wav[8:12]) != "WAVE" {
		return nil, 0, 0, bad
	}
	var rate, channels int
	var pcm []byte
	for chunks := wav[12:]; len(chunks) >= 8; {
		size := int(binary.LittleEndian.Uint32(chunks[4:8]))
		if size < 0 || size > len(chunks)-8 {
			return nil, 0, 0, bad
		}
		data := chunks[8 : 8+size]
		switch string(chunks[:4]) {
		case "fmt ":
			if size < 16 || binary.LittleEndian.Uint16(data) != 1 || binary.LittleEndian.Uint16(data[14:]) != 16 {
				return nil, 0, 0, bad
			}
			channels = int(binary.LittleEndian.Uint16(data[2:]))
			rate = int(binary.LittleEndian.Uint32(data[4:]))
		case "data":
			pcm = data
		}
		end := 8 + size + size%2
		if end > len(chunks) {
			break
		}
		chunks = chunks[end:]
	}
	frame := channels * 2
	if rate <= 0 || rate > 384000 || channels <= 0 || channels > 32 || len(pcm) == 0 || len(pcm)%frame != 0 {
		return nil, 0, 0, bad
	}
	pcm = append([]byte(nil), pcm...)
	// Soften the first 2ms to avoid a click at the start of the cue.
	frames := min(rate/500, len(pcm)/frame)
	for i := 0; i < frames; i++ {
		for ch := 0; ch < channels; ch++ {
			sample := pcm[i*frame+ch*2:]
			value := int(int16(binary.LittleEndian.Uint16(sample)))
			binary.LittleEndian.PutUint16(sample, uint16(value*i/frames))
		}
	}
	return pcm, rate, channels, nil
}

func (a *pulseAudio) prepareCue() {
	pcm, rate, channels, err := parseCue(wave)
	if err != nil {
		log.Printf("Notification disabled: %v", err)
		return
	}
	if C.pulse_cue_upload(a.native, C.uint(rate), C.uint(channels), C.size_t(len(pcm))) < 0 {
		log.Printf("Could not upload release cue: %s", C.GoString(C.pulse_error(a.native)))
		return
	}
	a.upload = pcm
}

func (a *pulseAudio) playCue() {
	if a.cueReady {
		C.pulse_cue_play(a.native)
	}
}

func (a *pulseAudio) pumpUpload() {
	s := a.native.cue
	if s == nil {
		return
	}
	fail := func() {
		log.Printf("Could not upload release cue: %s", C.GoString(C.pulse_error(a.native)))
		a.upload = nil
		C.pulse_cue_close(a.native)
	}
	switch C.pa_stream_get_state(s) {
	case C.PA_STREAM_CREATING:
		return
	case C.PA_STREAM_TERMINATED:
		// The server acknowledged finish_upload; playback now needs no streaming.
		if len(a.upload) == 0 {
			a.cueReady = true
			C.pulse_cue_close(a.native)
		} else {
			fail()
		}
		return
	case C.PA_STREAM_READY:
	default:
		fail()
		return
	}
	if len(a.upload) == 0 {
		return // Waiting for the server to acknowledge finish_upload.
	}
	size := int(C.pa_stream_writable_size(s))
	if size < 0 {
		fail()
		return
	}
	size = min(size, len(a.upload))
	if size == 0 {
		return
	}
	// libpulse copies the buffer before returning when free_cb is NULL.
	if C.pa_stream_write(s, unsafe.Pointer(&a.upload[0]), C.size_t(size), nil, 0, C.PA_SEEK_RELATIVE) < 0 {
		fail()
		return
	}
	a.upload = a.upload[size:]
	if len(a.upload) == 0 && C.pa_stream_finish_upload(s) < 0 {
		fail()
	}
}
