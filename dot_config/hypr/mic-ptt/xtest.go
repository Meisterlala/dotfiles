package main

/*
#cgo pkg-config: xcb xcb-record xcb-xtest
#include <stdlib.h>
#include <xcb/xcb.h>
#include <xcb/xcbext.h>
#include <xcb/record.h>
#include <xcb/xtest.h>

// The control connection creates the context; the data connection enables
// it and receives the series of RECORD replies until disconnected.
static int record_start(xcb_connection_t *control, xcb_connection_t *data,
                        unsigned *seq, unsigned char *opcode, unsigned char *key, int *up) {
	const xcb_query_extension_reply_t *xtest = xcb_get_extension_data(control, &xcb_test_id);
	const xcb_query_extension_reply_t *rec = xcb_get_extension_data(control, &xcb_record_id);
	if (!xtest || !xtest->present || !rec || !rec->present) return 0;
	*opcode = xtest->major_opcode;
	const xcb_setup_t *setup = xcb_get_setup(control);
	int count = setup->max_keycode - setup->min_keycode + 1;
	xcb_get_keyboard_mapping_reply_t *map = xcb_get_keyboard_mapping_reply(control,
		xcb_get_keyboard_mapping(control, setup->min_keycode, count), NULL);
	if (!map) return 0;
	xcb_keysym_t *keys = xcb_get_keyboard_mapping_keysyms(map);
	for (int i = 0; i < xcb_get_keyboard_mapping_keysyms_length(map); i++) {
		if (keys[i] == 0xff63) { // XK_Insert
			*key = setup->min_keycode + i / map->keysyms_per_keycode;
			break;
		}
	}
	free(map);
	if (!*key) return 0;
	xcb_query_keymap_reply_t *pressed = xcb_query_keymap_reply(control, xcb_query_keymap(control), NULL);
	if (!pressed) return 0;
	*up = !(pressed->keys[*key / 8] & (1u << (*key % 8)));
	free(pressed);
	xcb_record_context_t context = xcb_generate_id(control);
	xcb_record_client_spec_t clients = XCB_RECORD_CS_ALL_CLIENTS;
	xcb_record_range_t range = {0};
	range.ext_requests.major.first = range.ext_requests.major.last = *opcode;
	range.ext_requests.minor.first = range.ext_requests.minor.last = 2; // XTEST FakeInput
	xcb_generic_error_t *err = xcb_request_check(control, xcb_record_create_context_checked(
		control, context, 0, 1, 1, &clients, &range));
	if (err) {
		free(err);
		return 0;
	}
	*seq = xcb_record_enable_context(data, context).sequence;
	return xcb_flush(data) > 0;
}

static xcb_record_enable_context_reply_t *record_poll(xcb_connection_t *data,
		unsigned seq, int *failed) {
	void *reply = NULL;
	xcb_generic_error_t *error = NULL;
	int ready = xcb_poll_for_reply(data, seq, &reply, &error);
	*failed = (ready && !reply) || xcb_connection_has_error(data);
	free(error);
	return reply;
}
*/
import "C"

import (
	"context"
	"encoding/binary"
	"log"
	"sync/atomic"
	"time"
	"unsafe"
)

const xtestSource = "steam-xtest"

type xtestEvent struct {
	inputEvent
	epoch uint64
}

func watchXTest(ctx context.Context, epoch *atomic.Uint64, out chan<- xtestEvent) {
	for ctx.Err() == nil {
		current := epoch.Load()
		emit := func(down, lost bool) {
			select {
			case out <- xtestEvent{inputEvent{xtestSource, down, lost}, current}:
			case <-ctx.Done():
			}
		}
		if xTestSession(ctx, func() bool { return epoch.Load() != current }, emit) {
			continue // reopen immediately on resume, dropping all old replies
		}
		emit(false, true)
		select {
		case <-ctx.Done():
		case <-time.After(2 * time.Second):
		}
	}
}

func xTestSession(ctx context.Context, stale func() bool, emit func(down, lost bool)) bool {
	control, data := C.xcb_connect(nil, nil), C.xcb_connect(nil, nil)
	defer C.xcb_disconnect(control)
	defer C.xcb_disconnect(data)
	var seq C.uint
	var opcode, key C.uchar
	var up C.int
	if C.xcb_connection_has_error(control) != 0 || C.xcb_connection_has_error(data) != 0 ||
		C.record_start(control, data, &seq, &opcode, &key, &up) == 0 {
		return false
	}
	log.Print("Listening for XTEST Insert")
	armed, down := up != 0, false
	if armed {
		emit(false, false)
	}
	tick := time.NewTicker(pollInterval)
	defer tick.Stop()
	for ctx.Err() == nil {
		if stale() {
			return true
		}
		for i := 0; i < 32; i++ {
			var failed C.int
			reply := C.record_poll(data, seq, &failed)
			if reply == nil {
				if failed != 0 {
					log.Print("XTEST listener disconnected; retrying")
					return false
				}
				break
			}
			category := reply.category
			if category == 1 && reply.client_swapped == 0 { // FromClient, native byte order
				payload := unsafe.Slice((*byte)(unsafe.Pointer(C.xcb_record_enable_context_data(reply))), int(C.xcb_record_enable_context_data_length(reply)))
				xTestButtons(payload, byte(opcode), byte(key), func(pressed bool) {
					if !pressed {
						if !armed || down {
							emit(false, false)
						}
						armed, down = true, false
					} else if armed && !down {
						down = true
						emit(true, false)
					}
				})
			}
			C.free(unsafe.Pointer(reply))
			if category == 5 { // EndOfData
				return false
			}
		}
		select {
		case <-ctx.Done():
		case <-tick.C:
		}
	}
	return false
}

func xTestButtons(data []byte, opcode, key byte, emit func(bool)) {
	for len(data) >= 4 {
		size := int(binary.NativeEndian.Uint16(data[2:4])) * 4
		if size < 4 || size > len(data) {
			return
		}
		if size >= 8 && data[0] == opcode && data[1] == 2 && data[5] == key {
			switch data[4] {
			case 2: // KeyPress
				emit(true)
			case 3: // KeyRelease
				emit(false)
			}
		}
		data = data[size:]
	}
}
