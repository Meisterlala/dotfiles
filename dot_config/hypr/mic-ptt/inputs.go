package main

/*
#include <linux/input.h>
#include <sys/ioctl.h>
#include <time.h>
#include <stdint.h>
#include <string.h>
#include <unistd.h>

static long clock_ticks(void) { return sysconf(_SC_CLK_TCK); }

static int configured_key(int fd) {
	char name[256] = {0};
	if (ioctl(fd, EVIOCGNAME(sizeof name - 1), name) < 0) return 0;
	if (strcmp(name, "Glove80 Keyboard") == 0) return KEY_F14;
	if (strcmp(name, "Valve Software Steam Controller Puck Keyboard") == 0) return KEY_INSERT;
	return 0;
}

static int has_key(int fd, int key, int active) {
	unsigned char bits[(KEY_MAX + 8) / 8] = {0};
	if (ioctl(fd, active ? EVIOCGKEY(sizeof bits) : EVIOCGBIT(EV_KEY, sizeof bits), bits) < 0) return -1;
	return !!(bits[key / 8] & (1u << (key % 8)));
}

static int64_t boot_ns(void) {
	struct timespec ts;
	clock_gettime(CLOCK_BOOTTIME, &ts);
	return (int64_t)ts.tv_sec * 1000000000 + ts.tv_nsec;
}
*/
import "C"

import (
	"bytes"
	"encoding/binary"
	"log"
	"os"
	"path/filepath"
	"syscall"
	"time"
	"unsafe"
)

const hidTimeout = 500 * time.Millisecond

type device struct {
	path                 string
	fd                   int
	key                  C.int // zero denotes a hidraw device
	armed, down, dropped bool
	last                 time.Time
}

func bootTime() time.Duration { return time.Duration(C.boot_ns()) }
func clockTicks() int64       { return int64(C.clock_ticks()) }

func openDevice(path string, hid bool) *device {
	fd, err := syscall.Open(path, syscall.O_RDONLY|syscall.O_NONBLOCK|syscall.O_CLOEXEC, 0)
	if err != nil {
		return nil
	}
	d := &device{path: path, fd: fd}
	if !hid {
		d.key = C.configured_key(C.int(fd))
		if d.key == 0 || C.has_key(C.int(fd), d.key, 0) != 1 || !d.resync() {
			syscall.Close(fd)
			return nil
		}
	}
	return d
}

func (d *device) resync() bool {
	// Discard stale events before reading the baseline. Close a device that
	// cannot be drained rather than accepting a potentially stale press.
	var buf [C.sizeof_struct_input_event * 64]byte
	for i := 0; i < 64; i++ {
		n, err := syscall.Read(d.fd, buf[:])
		if err == syscall.EAGAIN {
			d.armed, d.down, d.dropped = false, false, false
			if d.key != 0 {
				up := C.has_key(C.int(d.fd), d.key, 1)
				d.armed = up == 0
				return up >= 0
			}
			return true
		}
		if err != nil || n == 0 {
			return false
		}
	}
	return false
}

func (d *device) button(down bool, emit func(inputEvent)) {
	if !down {
		if !d.armed || d.down {
			emit(inputEvent{source: d.path})
		}
		d.armed, d.down = true, false
	} else if d.armed && !d.down {
		d.down = true
		emit(inputEvent{source: d.path, down: true})
	}
}

func controllerR5(report []byte) (down, valid bool) {
	// SDL TritonMTUNoQuat{,32TS}: report ID, sequence, LE uint32 buttons.
	if len(report) < 46 || (report[0] != 0x42 && report[0] != 0x45 && report[0] != 0x47) {
		return false, false
	}
	return binary.LittleEndian.Uint32(report[2:6])&0x100 != 0, true
}

func (d *device) read(now time.Time, emit func(inputEvent)) bool {
	if d.key == 0 {
		if d.armed && now.Sub(d.last) > hidTimeout {
			if d.down {
				emit(inputEvent{source: d.path, lost: true})
			}
			// Don't use a backlog as a fresh release after a reporting gap.
			return d.resync()
		}
		var buf [256]byte
		for i := 0; i < 64; i++ {
			n, err := syscall.Read(d.fd, buf[:])
			if err == syscall.EAGAIN {
				return true
			}
			if err != nil || n == 0 {
				return false
			}
			if down, valid := controllerR5(buf[:n]); valid {
				d.last = now
				d.button(down, emit)
			}
		}
		return true
	}

	// Read directly into the kernel's native input_event layout.
	var batch [64]C.struct_input_event
	buf := unsafe.Slice((*byte)(unsafe.Pointer(&batch[0])), int(unsafe.Sizeof(batch)))
	for i := 0; i < 4; i++ {
		n, err := syscall.Read(d.fd, buf)
		if err == syscall.EAGAIN {
			return true
		}
		if err != nil || n == 0 || n%C.sizeof_struct_input_event != 0 {
			return false
		}
		for _, e := range batch[:n/C.sizeof_struct_input_event] {
			switch {
			case e._type == C.EV_SYN && e.code == C.SYN_DROPPED:
				d.armed, d.down, d.dropped = false, false, true
				emit(inputEvent{source: d.path, lost: true})
			case e._type == C.EV_SYN && e.code == C.SYN_REPORT:
				d.dropped = false
			case !d.dropped && e._type == C.EV_KEY && C.int(e.code) == d.key && (e.value == 0 || e.value == 1):
				d.button(e.value == 1, emit)
			}
		}
	}
	return true
}

type localInputs map[string]*device

func (devices localInputs) drop(path string, emit func(inputEvent)) {
	syscall.Close(devices[path].fd)
	delete(devices, path)
	if emit != nil {
		emit(inputEvent{source: path, lost: true})
	}
}

func (devices localInputs) discover(emit func(inputEvent)) {
	for path := range devices {
		if _, err := os.Stat(path); err != nil {
			devices.drop(path, emit)
		}
	}
	add := func(path string, hid bool) {
		if devices[path] != nil {
			return
		}
		if d := openDevice(path, hid); d != nil {
			devices[path] = d
			if d.armed {
				emit(inputEvent{source: path})
			}
			log.Printf("Listening to %s", path)
		}
	}
	paths, _ := filepath.Glob("/dev/input/event*")
	for _, path := range paths {
		add(path, false)
	}
	nodes, _ := filepath.Glob("/sys/class/hidraw/hidraw*")
	for _, node := range nodes {
		path := filepath.Join("/dev", filepath.Base(node))
		if devices[path] != nil {
			continue
		}
		id, _ := os.ReadFile(filepath.Join(node, "device/uevent"))
		if !bytes.Contains(id, []byte("HID_ID=0003:000028DE:00001304\n")) &&
			!bytes.Contains(id, []byte("HID_ID=0003:000028DE:00001302\n")) {
			continue
		}
		desc, _ := os.ReadFile(filepath.Join(node, "device/report_descriptor"))
		if bytes.Contains(desc, []byte{0x85, 0x42}) {
			add(path, true)
		}
	}
}
