#!/usr/bin/python3
"""Exercise authorization messages and the real WebM recording pipeline."""
from pathlib import Path
import os
import subprocess
import sys
import tempfile
import time
import unittest

import gi
from gi.repository import Gio, GLib

LIB = Path(__file__).resolve().parents[1] / 'packages/linuxbr-system/files/usr/lib/linuxbr-system'
sys.path.insert(0, str(LIB))

from desktop_recording_backend import (
    OBJECT, PORTAL, REQUEST, SCREENCAST, SESSION, Portal, Recording, SelectionCancelled, gst_api,
)


XML = f'''<node>
  <interface name="{SCREENCAST}">
    <property name="AvailableSourceTypes" type="u" access="read"/>
    <property name="AvailableCursorModes" type="u" access="read"/>
    <method name="CreateSession"><arg type="a{{sv}}" direction="in"/><arg type="o" direction="out"/></method>
    <method name="SelectSources"><arg type="o" direction="in"/><arg type="a{{sv}}" direction="in"/><arg type="o" direction="out"/></method>
    <method name="Start"><arg type="o" direction="in"/><arg type="s" direction="in"/><arg type="a{{sv}}" direction="in"/><arg type="o" direction="out"/></method>
    <method name="OpenPipeWireRemote"><arg type="o" direction="in"/><arg type="a{{sv}}" direction="in"/><arg type="h" direction="out"/></method>
  </interface>
</node>'''
SESSION_XML = f'''<node><interface name="{SESSION}"><method name="Close"/></interface></node>'''


def service(flag):
    bus = Gio.bus_get_sync(Gio.BusType.SESSION)
    iface = Gio.DBusNodeInfo.new_for_xml(XML).interfaces[0]
    close = Gio.DBusNodeInfo.new_for_xml(SESSION_XML).interfaces[0]
    scopes = {}

    def property_value(_connection, _sender, _path, _section, property_name):
        return GLib.Variant('u', {'AvailableSourceTypes': 3, 'AvailableCursorModes': 3}[property_name])

    def close_session(_bus, _sender, _obj, _iface, _method, _params, invocation):
        Path(flag).write_text('closed')
        invocation.return_value(GLib.Variant('()', ()))

    def method(_bus, sender, _object, _interface, name, params, invocation):
        arguments = params.unpack()
        options = arguments[-1]
        identifier = sender.removeprefix(':').replace('.', '_')
        if name == 'OpenPipeWireRemote':
            descriptor = os.open('/dev/null', os.O_RDONLY)
            try:
                handles = Gio.UnixFDList.new()
                index = handles.append(descriptor)
                invocation.return_value_with_unix_fd_list(GLib.Variant('(h)', (index,)), handles)
            finally:
                os.close(descriptor)
            return
        handle = OBJECT + '/request/' + identifier + '/' + options['handle_token']
        data, status = {}, 0
        if name == 'CreateSession':
            new = OBJECT + '/session/' + identifier + '/' + options['session_handle_token']
            bus.register_object(new, close, close_session, None, None)
            data['session_handle'] = GLib.Variant('s', new)
        elif name == 'SelectSources':
            scopes[arguments[0]] = options['types']
        else:
            selected = scopes[arguments[0]]
            if selected == 2:
                status = 1
            else:
                data['streams'] = GLib.Variant('a(ua{sv})', [(83, {'pipewire-serial': GLib.Variant('t', 132)})])
        invocation.return_value(GLib.Variant('(o)', (handle,)))
        bus.emit_signal(sender, handle, REQUEST, 'Response', GLib.Variant('(ua{sv})', (status, data)))

    bus.register_object(OBJECT, iface, method, property_value, None)
    bus.call_sync('org.freedesktop.DBus', '/org/freedesktop/DBus', 'org.freedesktop.DBus', 'RequestName',
                  GLib.Variant('(su)', (PORTAL, 0)), GLib.VariantType.new('(u)'), Gio.DBusCallFlags.NONE, 3000, None)
    print('ready', flush=True)
    GLib.MainLoop().run()


class Recorder(unittest.TestCase):
    def test_126_portal_authorization_returns_only_selected_stream_and_releases_session(self):
        if not os.environ.get('DBUS_SESSION_BUS_ADDRESS'):
            self.skipTest('execute com dbus-run-session')
        with tempfile.TemporaryDirectory() as folder:
            closed = Path(folder) / 'closed'
            proc = subprocess.Popen([sys.executable, __file__, '--portal-fixture', str(closed)],
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            try:
                self.assertEqual(proc.stdout.readline().strip(), 'ready')
                portal = Portal()
                with self.assertRaises(SelectionCancelled):
                    portal.select(2)
                self.assertEqual(closed.read_text(), 'closed')
                closed.unlink()
                stream = portal.select(1)
                self.assertEqual((stream.node, stream.serial), (83, 132))
                self.assertEqual(os.read(stream.descriptor, 1), b'')
                stream.close()
                self.assertEqual(closed.read_text(), 'closed')
                self.assertEqual(stream.descriptor, -1)
            finally:
                proc.terminate()
                proc.communicate(timeout=3)

    def test_126_actual_audio_video_and_pause_without_a_gap(self):
        Gst = gst_api()
        gi.require_version('GstPbutils', '1.0')
        from gi.repository import GstPbutils

        with tempfile.TemporaryDirectory() as folder:
            video = Path(folder) / 'amostra.webm'
            recording = Recording(video, audio='fixture', fixture=True)
            try:
                recording.set_recording(True)
                time.sleep(.65)
                recording.set_recording(False)
                time.sleep(1.6)
                recording.set_recording(True)
                time.sleep(.65)
                recording.stop()
                expires = time.monotonic() + 7
                while not recording.event() and time.monotonic() < expires:
                    time.sleep(.02)
                self.assertLess(time.monotonic(), expires)
            finally:
                recording.close()
            inspected = GstPbutils.Discoverer.new(4 * Gst.SECOND).discover_uri(video.as_uri())
            self.assertEqual(len(inspected.get_audio_streams()), 1)
            self.assertEqual(len(inspected.get_video_streams()), 1)
            self.assertGreater(inspected.get_duration() / Gst.SECOND, .8)
            self.assertLess(inspected.get_duration() / Gst.SECOND, 2)
            self.assertEqual(video.read_bytes()[:4], b'\x1aE\xdf\xa3')


if __name__ == '__main__':
    if sys.argv[1:2] == ['--portal-fixture']:
        service(sys.argv[2])
    else:
        unittest.main(verbosity=2)
