#!/usr/bin/python3
import sys
from contextlib import ExitStack
from pathlib import Path

sys.path.insert(0, str(Path.home() / 'source/MySuperWhisper'))
from remote_control import hold_key


def is_unmuted(node):
    # Only change streams with an explicitly readable, false mute flag.
    flags = []

    def inspect(prop, *_):
        _, key, value = prop.get_property()
        if key == 'mute':
            flags.append(value.get_boolean())

    params = node.enum_params_sync('Props')
    if params:
        _, props = params.next()
        props.new_iterator().foreach(inspect)
    if not flags or not flags[0][0]:
        raise RuntimeError('Cannot read Discord mute state')
    return not flags[0][1]


def mute_via_cli(cleanup):
    import json
    import subprocess

    def playback_nodes():
        data = subprocess.check_output(['pw-dump'], timeout=1)
        for obj in json.loads(data):
            if obj['type'] != 'PipeWire:Interface:Node':
                continue
            info = obj['info']
            props = info['props']
            if props.get('node.name') == 'discord-playback':
                yield obj['id'], props['object.serial'], info['params'].get('Props', [])

    def set_mute(node_id, muted):
        subprocess.run(['wpctl', 'set-mute', str(node_id), str(int(muted))],
                       check=True, timeout=1)

    def restore(node_id, serial):
        try:
            # PipeWire can reuse a numeric ID if Discord closes during dictation.
            if any((i, s) == (node_id, serial) for i, s, _ in playback_nodes()):
                set_mute(node_id, False)
        except (OSError, subprocess.SubprocessError, ValueError, KeyError) as exc:
            print(f'Discord restore failed: {exc}', file=sys.stderr)

    for node_id, serial, params in playback_nodes():
        if any(p.get('mute') is False for p in params):
            set_mute(node_id, True)
            cleanup.callback(restore, node_id, serial)


def mute_native(cleanup):
    import gi
    gi.require_version('Wp', '0.5')
    from gi.repository import GLib, Wp

    Wp.init(Wp.InitFlags.PIPEWIRE | Wp.InitFlags.SPA_TYPES)
    core = Wp.Core.new()
    manager = Wp.ObjectManager.new()
    interest = Wp.ObjectInterest.new_type(Wp.Node)
    interest.add_constraint(Wp.ConstraintType.PW_GLOBAL_PROPERTY, 'node.name',
                            Wp.ConstraintVerb.EQUALS, GLib.Variant('s', 'discord-playback'))
    manager.add_interest_full(interest)
    manager.request_object_features(Wp.Node, Wp.OBJECT_FEATURES_ALL)

    loop = GLib.MainLoop()

    def wait():
        # Never let an unresponsive audio server block dictation indefinitely.
        timeout = GLib.timeout_source_new(500)
        timeout.set_callback(lambda *_: loop.quit())
        timeout.attach(None)
        try:
            loop.run()
            if timeout.is_destroyed():
                raise TimeoutError('WirePlumber timed out')
        finally:
            timeout.destroy()

    def flush():
        if not core.sync(None, lambda *_: loop.quit()):
            raise RuntimeError('WirePlumber sync failed')
        wait()

    def set_mute(node, muted):
        props = Wp.SpaPodBuilder.new_object('Spa:Pod:Object:Param:Props', 'Props')
        props.add_property('mute')
        props.add_boolean(muted)
        return node.set_param('Props', 0, props.end())

    nodes = []
    manager.connect('object-added', lambda _, node: nodes.append(node))
    manager.connect('installed', lambda *_: loop.quit())
    core.install_object_manager(manager)
    if not core.connect():
        raise ConnectionError('Cannot connect to PipeWire')
    cleanup.callback(core.disconnect)
    wait()
    if nodes:
        cleanup.callback(flush)
        for node in list(nodes):
            if is_unmuted(node):
                if not set_mute(node, True):
                    raise RuntimeError('WirePlumber mute failed')
                cleanup.callback(set_mute, node, False)
        flush()


def mute_via_c(cleanup):
    """Direct libpulse fallback for PipeWire's PulseAudio compatibility server."""
    import ctypes as c
    import time


    # Public pulseaudio/introspect.h ABI through pa_sink_input_info.proplist.
    class SampleSpec(c.Structure):
        _fields_ = [('format', c.c_int), ('rate', c.c_uint32), ('channels', c.c_uint8)]


    class ChannelMap(c.Structure):
        _fields_ = [('channels', c.c_uint8), ('map', c.c_int * 32)]


    class Volume(c.Structure):
        _fields_ = [('channels', c.c_uint8), ('values', c.c_uint32 * 32)]


    ptr, string, integer, index = c.c_void_p, c.c_char_p, c.c_int, c.c_uint32


    class SinkInput(c.Structure):
        _fields_ = [
            ('index', index), ('name', string), ('owner_module', index),
            ('client', index), ('sink', index), ('sample_spec', SampleSpec),
            ('channel_map', ChannelMap), ('volume', Volume), ('buffer_usec', c.c_uint64),
            ('sink_usec', c.c_uint64), ('resample_method', string), ('driver', string),
            ('mute', integer), ('proplist', ptr),
        ]


    InfoCallback = c.CFUNCTYPE(None, ptr, c.POINTER(SinkInput), integer, ptr)
    SuccessCallback = c.CFUNCTYPE(None, ptr, integer, ptr)

    lib = c.CDLL('libpulse.so.0')

    def bind(name, result, *args):
        fn = getattr(lib, 'pa_' + name)
        fn.argtypes, fn.restype = args, result
        return fn

    new_loop = bind('mainloop_new', ptr)
    free_loop = bind('mainloop_free', None, ptr)
    api = bind('mainloop_get_api', ptr, ptr)
    iterate = bind('mainloop_iterate', integer, ptr, integer, ptr)
    new_context = bind('context_new', ptr, ptr, string)
    unref = bind('context_unref', None, ptr)
    connect = bind('context_connect', integer, ptr, string, integer, ptr)
    disconnect = bind('context_disconnect', None, ptr)
    state = bind('context_get_state', integer, ptr)
    inputs = bind('context_get_sink_input_info_list', ptr, ptr, InfoCallback, ptr)
    get = bind('proplist_gets', string, ptr, string)
    mute = bind('context_set_sink_input_mute', ptr, ptr, index, integer, SuccessCallback, ptr)
    running = bind('operation_get_state', integer, ptr)
    cancel = bind('operation_cancel', None, ptr)
    release = bind('operation_unref', None, ptr)

    loop = new_loop()
    if not loop:
        raise MemoryError('PulseAudio loop')
    cleanup.callback(free_loop, loop)
    ctx = new_context(api(loop), b'Whisper hold')
    if not ctx:
        raise MemoryError('PulseAudio context')
    cleanup.callback(unref, ctx)
    if connect(ctx, None, 1, None) < 0:  # PA_CONTEXT_NOAUTOSPAWN
        raise ConnectionError('PulseAudio unavailable')
    cleanup.callback(disconnect, ctx)

    def wait(op=None):
        deadline = time.monotonic() + 0.5
        while (running(op) == 0 if op else state(ctx) != 4):  # RUNNING / READY
            if state(ctx) > 4 or iterate(loop, 0, None) < 0:
                raise ConnectionError('PulseAudio disconnected')
            if time.monotonic() >= deadline:
                raise TimeoutError('PulseAudio timed out')
            time.sleep(0.001)

    def complete(op):
        if not op:
            raise RuntimeError('PulseAudio operation failed')
        try:
            wait(op)
        finally:
            if running(op) == 0:
                cancel(op)
            release(op)

    def set_mute(stream, muted):
        results = []
        callback = SuccessCallback(lambda _, ok, data: results.append(ok))
        complete(mute(ctx, stream, muted, callback, None))
        if not any(results):
            raise RuntimeError(f'Cannot change Discord playback {stream}')

    matches = []
    finished = []

    @InfoCallback
    def inspect(_, info, end, data):
        if end:
            finished.append(end > 0)
        elif info and get(info.contents.proplist, b'node.name') == b'discord-playback':
            matches.append((info.contents.index, info.contents.mute))

    wait()
    complete(inputs(ctx, inspect, None))
    if not any(finished) or not matches:
        raise RuntimeError('No Discord playback visible through PulseAudio')
    for stream, muted in matches:
        if not muted:
            set_mute(stream, True)
            cleanup.callback(set_mute, stream, False)


def mute_discord():
    for backend in (mute_native, mute_via_c, mute_via_cli):
        try:
            # Roll back any partial changes before trying the next backend.
            with ExitStack() as cleanup:
                backend(cleanup)
                return cleanup.pop_all()
        except Exception as exc:
            print(f'{backend.__name__} unavailable: {exc}', file=sys.stderr)
    return ExitStack()


def main():
    cleanup = mute_discord()
    try:
        hold_key()
    finally:
        try:
            cleanup.close()
        except Exception as exc:
            print(f'Discord restore failed: {exc}', file=sys.stderr)


if __name__ == '__main__':
    main()
