"""Portal authorization and the local recording pipeline."""
from dataclasses import dataclass
import json
import os
import subprocess
from uuid import uuid4

from gi.repository import Gio, GLib


PORTAL = 'org.freedesktop.portal.Desktop'
OBJECT = '/org/freedesktop/portal/desktop'
SCREENCAST = 'org.freedesktop.portal.ScreenCast'
SESSION = 'org.freedesktop.portal.Session'
REQUEST = 'org.freedesktop.portal.Request'


def gst_api():
    try:
        import gi
        gi.require_version('Gst', '1.0')
        from gi.repository import Gst
    except (ImportError, ValueError) as error:
        raise ValueError('Instale python3-gst-1.0 e os componentes de gravação do GStreamer.') from error
    Gst.init(None)
    return Gst


class SelectionCancelled(ValueError):
    pass


@dataclass
class Stream:
    connection: object
    handle: str
    descriptor: int
    node: int
    serial: int | None

    def close(self):
        if self.descriptor < 0:
            return
        os.close(self.descriptor)
        self.descriptor = -1
        close_handle(self.connection, self.handle, SESSION)


def close_handle(connection, handle, interface):
    try:
        connection.call_sync(PORTAL, handle, interface, 'Close', None, None,
                             Gio.DBusCallFlags.NONE, 1500, None)
    except GLib.Error:
        pass


class Portal:
    def __init__(self, connection=None):
        self.connection = connection or Gio.bus_get_sync(Gio.BusType.SESSION)
        self.context = GLib.MainContext.new()

    def call(self, method, parameters, reply, interface=SCREENCAST):
        return self.connection.call_sync(PORTAL, OBJECT, interface, method, parameters, GLib.VariantType.new(reply),
                                         Gio.DBusCallFlags.NONE, 5000, None)

    def request(self, method, arguments, options, interface=SCREENCAST):
        token = 'linuxbr' + uuid4().hex
        sender = self.connection.get_unique_name().removeprefix(':').replace('.', '_')
        handle = OBJECT + '/request/' + sender + '/' + token
        # Bind the receiver before issuing the request. The portal may reply immediately.
        loop = GLib.MainLoop.new(self.context, False)
        result = []

        def response(_connection, _sender, _path, _interface, _signal, parameters, *_):
            result.append(parameters.unpack())
            loop.quit()

        def expired(*_):
            loop.quit()
            return GLib.SOURCE_REMOVE

        subscription = self.connection.signal_subscribe(PORTAL, REQUEST, 'Response', handle, None,
                                                        Gio.DBusSignalFlags.NONE, response)
        timer = GLib.timeout_source_new_seconds(100)
        timer.set_callback(expired)
        timer.attach(self.context)
        try:
            variant = GLib.Variant('(a{sv})' if not arguments else '(oa{sv})' if len(arguments) == 1 else '(osa{sv})',
                                   (*arguments, {**options, 'handle_token': GLib.Variant('s', token)}))
            actual, = self.call(method, variant, '(o)', interface).unpack()
            if actual != handle:
                close_handle(self.connection, actual, REQUEST)
                raise ValueError('O portal retornou uma autorização incompatível com a sessão.')
            loop.run()
            if not result:
                close_handle(self.connection, handle, REQUEST)
                raise ValueError('A seleção de captura não foi concluída a tempo.')
            status, payload = result[0]
            if status == 1:
                raise SelectionCancelled('Seleção de captura cancelada.')
            if status:
                raise ValueError('O sistema não pôde autorizar a captura da tela.')
            return payload
        finally:
            self.connection.signal_unsubscribe(subscription)
            timer.destroy()

    def properties(self, name, interface=SCREENCAST):
        value, = self.call('Get', GLib.Variant('(ss)', (interface, name)), '(v)',
                           'org.freedesktop.DBus.Properties').unpack()
        return value

    def select(self, source_type, parent_window=''):
        if source_type not in (1, 2):
            raise ValueError('Escolha monitor ou janela.')
        handle = None
        self.context.push_thread_default()
        try:
            if not self.properties('AvailableSourceTypes') & source_type:
                raise ValueError('A sessão gráfica não oferece a captura escolhida.')
            response = self.request('CreateSession', (), {
                'session_handle_token': GLib.Variant('s', 'linuxbr' + uuid4().hex)})
            handle = response.get('session_handle')
            if not isinstance(handle, str) or not handle.startswith(OBJECT + '/session/'):
                raise ValueError('A sessão de captura não pôde ser criada.')
            options = {'types': GLib.Variant('u', source_type), 'multiple': GLib.Variant('b', False)}
            if self.properties('AvailableCursorModes') & 2:
                options['cursor_mode'] = GLib.Variant('u', 2)
            self.request('SelectSources', (handle,), options)
            started = self.request('Start', (handle, parent_window), {})
            streams = started.get('streams', [])
            if len(streams) != 1:
                raise ValueError('Selecione uma única janela ou monitor.')
            node, properties = streams[0]
            output, descriptors = self.connection.call_with_unix_fd_list_sync(
                PORTAL, OBJECT, SCREENCAST, 'OpenPipeWireRemote', GLib.Variant('(oa{sv})', (handle, {})),
                GLib.VariantType.new('(h)'), Gio.DBusCallFlags.NONE, 5000, None, None)
            index, = output.unpack()
            return Stream(self.connection, handle, descriptors.get(index), node, properties.get('pipewire-serial'))
        except (GLib.Error, ValueError):
            if handle:
                close_handle(self.connection, handle, SESSION)
            raise
        finally:
            self.context.pop_thread_default()


def audio_sources():
    try:
        read = subprocess.run(['/usr/bin/pactl', '--format=json', 'list', 'sources'], capture_output=True,
                              timeout=4, text=True, check=True)
        data = json.loads(read.stdout)
    except (OSError, ValueError, subprocess.SubprocessError):
        return []
    candidates = []
    for item in data:
        name = item.get('name', '')
        description = item.get('description', name)
        if name and isinstance(name, str):
            label = 'Som do sistema' if name.endswith('.monitor') else 'Entrada de áudio'
            candidates.append((f'{label} · {description}', name))
    return sorted(candidates)


class Recording:
    def __init__(self, target, stream=None, audio='', *, fixture=False):
        self.Gst = gst_api()
        self.stream = stream
        self.pipeline = self.Gst.Pipeline.new()
        self.bus = self.pipeline.get_bus()
        try:
            video = self.element('videotestsrc' if fixture else 'pipewiresrc',
                                 **({'is-live': True, 'pattern': 18} if fixture else
                                    {'fd': stream.descriptor, 'client-name': 'Gravador do Linux BR'}))
            if not fixture:
                if stream.serial and video.find_property('target-object'):
                    video.set_property('target-object', str(stream.serial))
                else:
                    video.set_property('path', str(stream.node))
            muxer = self.element('webmmux')
            file = self.element('filesink', location=str(target), sync=False)
            video_elements = [video, self.element('queue'), self.element('videoconvert'),
                              self.element('vp8enc', deadline=1, **{'cpu-used': 5, 'threads': 4}),
                              self.element('queue'), muxer, file]
            self.link(video_elements)
            if audio:
                source = self.element('audiotestsrc', **{'is-live': True}) if fixture else self.element('pulsesrc', device=audio)
                self.link([source, self.element('queue'), self.element('audioconvert'), self.element('audioresample'),
                           self.element('opusenc'), self.element('queue'), muxer])
        except BaseException:
            self.close()
            raise

    def element(self, factory, **properties):
        element = self.Gst.ElementFactory.make(factory, None)
        if not element:
            raise ValueError(f'O componente de gravação {factory} está indisponível.')
        for key, value in properties.items():
            element.set_property(key, value)
        self.pipeline.add(element)
        return element

    def link(self, elements):
        for previous, next_element in zip(elements, elements[1:]):
            if not previous.link(next_element):
                raise ValueError('Não foi possível preparar os canais de áudio e vídeo.')

    def set_recording(self, running):
        state = self.Gst.State.PLAYING if running else self.Gst.State.PAUSED
        result = self.pipeline.set_state(state)
        if result == self.Gst.StateChangeReturn.FAILURE:
            raise ValueError('A captura não pôde ser alterada.')

    def stop(self):
        self.set_recording(True)
        if not self.pipeline.send_event(self.Gst.Event.new_eos()):
            raise ValueError('A gravação não pôde ser finalizada.')

    def event(self):
        message = self.bus.pop_filtered(self.Gst.MessageType.ERROR | self.Gst.MessageType.EOS)
        if message and message.type == self.Gst.MessageType.ERROR:
            error, _ = message.parse_error()
            raise ValueError(f'A gravação foi interrompida. {error.message}')
        return message is not None

    def close(self):
        self.pipeline.set_state(self.Gst.State.NULL)
        if self.stream:
            self.stream.close()
            self.stream = None
