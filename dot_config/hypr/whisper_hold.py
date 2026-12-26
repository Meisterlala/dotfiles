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
    return (True, False) in flags


def mute_discord(cleanup):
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
        finally:
            timeout.destroy()

    def flush():
        if core.sync(None, lambda *_: loop.quit()):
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
        return
    cleanup.callback(core.disconnect)
    wait()
    if nodes:
        cleanup.callback(flush)
        for node in list(nodes):
            if is_unmuted(node) and set_mute(node, True):
                cleanup.callback(set_mute, node, False)
        flush()


def main():
    with ExitStack() as cleanup:
        try:
            mute_discord(cleanup)
        except Exception as exc:
            print(f'Discord mute unavailable: {exc}', file=sys.stderr)
        hold_key()


if __name__ == '__main__':
    main()
