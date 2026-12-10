#!/usr/bin/python3
"""Version-checked, reversible presentation patches for Debian Plasma 6.3.

Keep the upstream applets, models, translations, actions and notification server.
Never guess when an upstream layout changes; keep that component unmodified.
"""
import argparse
import hashlib
import json
from pathlib import Path

RETIRED_PATCHES = ('org.kde.plasma.taskmanager/contents/ui/main.qml',)


def replace(text, old, new):
    if text.count(old) != 1:
        raise ValueError('upstream layout changed: '+old[:65])
    return text.replace(old, new, 1)


def patches():
    return {
      "org.kde.panel/contents/ui/main.qml": [
        ("    id: root", '''    id: root
    Plasmoid.contextualActions: [
        PlasmaCore.Action { text: "Gerenciador de Tarefas"; icon.name: "utilities-system-monitor"; onTriggered: Qt.openUrlExternally("linuxbr-action:///tasks") },
        PlasmaCore.Action { text: "Barra de tarefas por monitor"; icon.name: "preferences-desktop-display"; onTriggered: Qt.openUrlExternally("linuxbr-action:///taskbar-monitors") },
        PlasmaCore.Action { text: "Modo de apresentação"; icon.name: "video-display"; onTriggered: Qt.openUrlExternally("linuxbr-action:///presentation-mode") }
    ]''')],
      "org.kde.plasma.taskmanager/contents/ui/ContextMenu.qml": [
        ("    id: menu", r"""    id: menu
    PlasmaExtras.MenuItem {
        text: "Gerenciador de Tarefas"
        icon: "utilities-system-monitor"
        onClicked: Qt.openUrlExternally("linuxbr-action:///tasks")
    }
    PlasmaExtras.MenuItem {
        text: "Mídia e microfone deste aplicativo"
        icon: "audio-volume-high"
        visible: menu.visualParent && !menu.get(atm.IsLauncher) && Number(menu.get(atm.AppPid)) > 1
        onClicked: Qt.openUrlExternally("linuxbr-action:///app-audio/" + Math.trunc(Number(menu.get(atm.AppPid))))
    }
    readonly property string linuxbrQuickApplication: {
        if (!visualParent || !modelIndex.valid) {
            return "";
        }
        const url = String(get(atm.LauncherUrlWithoutIcon));
        const match = /^(?:applications:|file:\/\/\/.*\/)([A-Za-z0-9_.+-]{1,240}\.desktop)$/.exec(url);
        return match ? match[1] : "";
    }
    PlasmaExtras.MenuItem {
        id: linuxbrQuickListItem
        text: "Lista rápida"
        icon: "pin"
        visible: !!menu.linuxbrQuickApplication
            && (menu.get(atm.IsLauncher) || launcherToggleAction.doesBelongToCurrentActivity())
        readonly property PlasmaExtras.Menu linuxbrQuickList: PlasmaExtras.Menu {
            id: linuxbrQuickEntries
            visualParent: linuxbrQuickListItem.action
            property var reader: null
            function refresh() {
                if (!linuxbrQuickListItem.visible || reader) {
                    return;
                }
                const application = menu.linuxbrQuickApplication;
                const route = "linuxbr-action:///quick-list/" + application;
                const item = menu.newMenuItem(linuxbrQuickEntries);
                item.text = "Editar itens fixados…";
                item.icon = "document-edit";
                item.clicked.connect(() => Qt.openUrlExternally(route));
                reader = Qt.createQmlObject(
                    'import org.kde.plasma.plasma5support as Support; Support.DataSource { engine: "executable" }',
                    linuxbrQuickEntries);
                const command = "/usr/bin/python3 /usr/lib/linuxbr-system/desktop_productivity.py quick-data " + application;
                reader.newData.connect((sourceName, result) => {
                    reader.disconnectSource(sourceName);
                    let entries = [];
                    try { entries = JSON.parse(result.stdout || "[]"); } catch (error) {}
                    if (!Array.isArray(entries)) {
                        return;
                    }
                    if (entries.length > 0) menu.newSeparator(linuxbrQuickEntries);
                    for (const entry of entries) {
                        if (!/^[0-9a-f]{32}$/.test(entry.id) || typeof entry.name !== "string") continue;
                        const link = menu.newMenuItem(linuxbrQuickEntries);
                        link.text = entry.name.slice(0, 80).replace(/&/g, "&&");
                        link.icon = entry.folder ? "folder" : "text-x-generic";
                        link.clicked.connect(() => Qt.openUrlExternally(route + "/" + entry.id));
                    }
                });
                reader.connectSource(command);
            }
            Component.onCompleted: Qt.callLater(refresh)
        }
    }
    PlasmaExtras.MenuItem { separator: true }""")],
      'org.kde.plasma.kickoff/contents/ui/main.qml': [
        ('''        Component.onCompleted: {
            favoritesModel.initForClient("org.kde.plasma.kickoff.favorites.instance-" + Plasmoid.id)

            if (!Plasmoid.configuration.favoritesPortedToKAstats) {
                if (favoritesModel.count < 1) {
                    favoritesModel.portOldFavorites(Plasmoid.configuration.favorites);
                }
                Plasmoid.configuration.favoritesPortedToKAstats = true;
            }
        }''', '''        // Wait until the initial layout has written the distribution favorites.
        Component.onCompleted: Qt.callLater(() => {
            favoritesModel.initForClient("org.kde.plasma.kickoff.favorites.instance-" + Plasmoid.id)

            if (!Plasmoid.configuration.favoritesPortedToKAstats) {
                if (favoritesModel.count < 1) {
                    favoritesModel.portOldFavorites(Plasmoid.configuration.favorites);
                }
                Plasmoid.configuration.favoritesPortedToKAstats = true;
            }
        })'''),
        ('    Plasmoid.contextualActions: [\n        PlasmaCore.Action {\n            text: i18n("Edit Applications…")', '''    Plasmoid.contextualActions: [
            PlasmaCore.Action { text: "Aplicativos instalados"; icon.name: "applications-all"; onTriggered: Qt.openUrlExternally("linuxbr-action:///apps") },
            PlasmaCore.Action { text: "Energia"; icon.name: "preferences-system-power-management"; onTriggered: Qt.openUrlExternally("linuxbr-action:///power-settings") },
            PlasmaCore.Action { text: "Logs do sistema"; icon.name: "view-list-text"; onTriggered: Qt.openUrlExternally("linuxbr-action:///logs") },
            PlasmaCore.Action { text: "Sobre o sistema"; icon.name: "help-about"; onTriggered: Qt.openUrlExternally("linuxbr-action:///system") },
            PlasmaCore.Action { text: "Gerenciador de dispositivos"; icon.name: "preferences-devices-tree"; onTriggered: Qt.openUrlExternally("linuxbr-action:///devices") },
            PlasmaCore.Action { text: "Usuários e grupos"; icon.name: "system-users"; onTriggered: Qt.openUrlExternally("linuxbr-action:///users") },
            PlasmaCore.Action { text: "Conexões de rede"; icon.name: "network-workgroup"; onTriggered: Qt.openUrlExternally("linuxbr-action:///network") },
            PlasmaCore.Action { text: "Gerenciamento de discos"; icon.name: "drive-harddisk"; onTriggered: Qt.openUrlExternally("linuxbr-action:///disks") },
            PlasmaCore.Action { text: "Firewall"; icon.name: "security-high"; onTriggered: Qt.openUrlExternally("linuxbr-action:///firewall") },
            PlasmaCore.Action { text: "Áudio e mixer"; icon.name: "audio-volume-high"; onTriggered: Qt.openUrlExternally("linuxbr-action:///audio") },
            PlasmaCore.Action { text: "Terminal"; icon.name: "utilities-terminal"; onTriggered: Qt.openUrlExternally("linuxbr-action:///terminal") },
            PlasmaCore.Action { text: "Rascunhos"; icon.name: "accessories-text-editor"; onTriggered: Qt.openUrlExternally("linuxbr-action:///draft-notes") },
            PlasmaCore.Action { text: "Configurações"; icon.name: "preferences-system"; onTriggered: Qt.openUrlExternally("linuxbr-action:///settings") },
            PlasmaCore.Action { text: "Explorador de arquivos"; icon.name: "system-file-manager"; onTriggered: Qt.openUrlExternally("linuxbr-action:///files") },
            PlasmaCore.Action { text: "Pesquisar"; icon.name: "system-search"; onTriggered: Qt.openUrlExternally("linuxbr-action:///search") },
            PlasmaCore.Action { text: "Executar…"; icon.name: "system-run"; onTriggered: Qt.openUrlExternally("linuxbr-action:///run") },
            PlasmaCore.Action { text: "Desligar ou sair…"; icon.name: "system-log-out"; onTriggered: Qt.openUrlExternally("linuxbr-action:///logout") },
        PlasmaCore.Action {
            text: i18n("Edit Applications…")''')],
      'org.kde.plasma.kickoff/contents/ui/NormalPage.qml': [
        ('import QtQuick\n', 'import QtQuick\nimport QtQuick.Layouts\nimport org.kde.plasma.plasmoid\nimport org.kde.plasma.components as PC3\n'),
        ('    contentItem: HorizontalStackView {', '''    contentItem: RowLayout {
        spacing: 12
        HorizontalStackView {
        Layout.fillWidth: true
        Layout.fillHeight: true
        Layout.preferredWidth: 460'''),
        ('    footer: Footer {', '''        ColumnLayout {
            id: linuxbrPins
            Layout.preferredWidth: 280
            Layout.fillHeight: true
            visible: footer.tabBar.currentIndex === 0
            property bool showFolders: Plasmoid.configuration.linuxbrPinnedFolders !== "[]"

            RowLayout {
                PC3.ToolButton {
                    text: "Fixados"
                    icon.name: "pin"
                    checkable: true
                    autoExclusive: true
                    checked: !linuxbrPins.showFolders
                    onClicked: linuxbrPins.showFolders = false
                }
                PC3.ToolButton {
                    text: "Pastas"
                    icon.name: "folder"
                    checkable: true
                    autoExclusive: true
                    checked: linuxbrPins.showFolders
                    onClicked: linuxbrPins.showFolders = true
                }
            }

            DropAreaGridView {
                Layout.fillWidth: true
                Layout.fillHeight: true
                model: kickoff.rootModel.favoritesModel
                visible: !linuxbrPins.showFolders
            }

            LinuxBRPinnedFolders {
                Layout.fillWidth: true
                Layout.fillHeight: true
                visible: linuxbrPins.showFolders
                favoritesModel: kickoff.rootModel.favoritesModel
                serializedFolders: Plasmoid.configuration.linuxbrPinnedFolders
                onFoldersEdited: text => { Plasmoid.configuration.linuxbrPinnedFolders = text; }
                onApplicationStarted: kickoff.expanded = false
            }
        }
    }

    footer: Footer {''')],
      'org.kde.plasma.kickoff/contents/config/main.xml': [
        ('    <group name="General">', '''    <group name="General">
        <entry name="linuxbrPinnedFolders" type="String">
            <label>Grupos de aplicativos fixados no Iniciar.</label>
            <default>[]</default>
        </entry>''')],
      'org.kde.plasma.kickoff/contents/ui/ApplicationsPage.qml': [
        ('initialItem: preferredFavoritesViewComponent', 'initialItem: preferredAllAppsViewComponent'),
        ('property int appsModelRow: 0', 'property int appsModelRow: 1')],
      'org.kde.plasma.kickoff/contents/ui/KickoffListView.qml': [
        ('currentIndex: count > 0 ? 0 : -1', 'currentIndex: count > 0 ? (model === kickoff.rootModel ? 1 : 0) : -1'),
        ('view.currentIndex = 0', 'view.currentIndex = view.model === kickoff.rootModel ? 1 : 0')],
      'org.kde.plasma.digitalclock/contents/ui/main.qml': [
        ('    Plasmoid.contextualActions: [', '''    Plasmoid.contextualActions: [
        PlasmaCore.Action {
            text: "Fusos do calendário…"
            icon.name: "preferences-system-time"
            onTriggered: Plasmoid.internalAction("configure").trigger()
        },
        PlasmaCore.Action {
            text: "Lembretes da agenda"
            icon.name: "view-calendar-agenda"
            onTriggered: Qt.openUrlExternally("linuxbr-action:///local-agenda")
        },'''),
        ('''        if (dateTime.getDay() !== dataSource.data["Local"]["DateTime"].getDay()) {
            formattedTime += " (" + compactRepresentationItem.item.dateFormatter(dateTime) + ")";
        }''', '''        const local = dataSource.data["Local"]?.["DateTime"];
        if (local) {
            const dayNumber = value => Date.UTC(value.getFullYear(), value.getMonth(), value.getDate()) / 86400000;
            const shift = dayNumber(dateTime) - dayNumber(local);
            if (shift) {
                const day = shift === 1 ? "amanhã · " : shift === -1 ? "ontem · " : "";
                formattedTime += " (" + day + Qt.formatDate(dateTime, "dd/MM") + ")";
            }
        }''')],
      'org.kde.plasma.digitalclock/contents/ui/CalendarView.qml': [
        ('''            function updateEventsForCurrentDate() {
                eventsList.model = monthView.daysModel.eventsForDate(monthView.currentDate);
            }''', r'''            function updateEventsForCurrentDate() {
                const normalize = value => String(value || "").toLocaleLowerCase().normalize("NFD").replace(/[\u0300-\u036f]/g, "");
                const subject = normalize(linuxbrAgendaSubject.text.trim());
                const events = Array.from(monthView.daysModel.eventsForDate(monthView.currentDate));
                eventsList.model = subject ? events.filter(event => normalize(event.title).includes(subject)) : events;
            }'''),
        ('''            PlasmaComponents.ScrollView {
                id: eventsView
                anchors.fill: parent''', r'''            RowLayout {
                id: linuxbrAgendaFilters
                width: parent.width
                spacing: Kirigami.Units.smallSpacing
                PlasmaComponents.TextField {
                    id: linuxbrAgendaSubject
                    Layout.fillWidth: true
                    placeholderText: "Buscar assunto"
                    Accessible.name: "Buscar assunto na agenda"
                    onTextEdited: agenda.updateEventsForCurrentDate()
                }
                PlasmaComponents.TextField {
                    id: linuxbrAgendaDate
                    Layout.preferredWidth: Kirigami.Units.gridUnit * 6
                    placeholderText: "dd/mm/aaaa"
                    Accessible.name: "Buscar compromissos por data"
                    maximumLength: 10
                    onAccepted: {
                        const dateParts = /^(\d{2})\/(\d{2})\/(\d{4})$/.exec(text.trim());
                        if (!dateParts) {
                            selectAll();
                            return;
                        }
                        const day = Number(dateParts[1]);
                        const month = Number(dateParts[2]);
                        const year = Number(dateParts[3]);
                        const date = new Date(year, month - 1, day);
                        if (date.getFullYear() === year && date.getMonth() === month - 1 && date.getDate() === day) {
                            monthView.currentDate = date;
                        } else {
                            selectAll();
                        }
                    }
                }
            }

            PlasmaComponents.ScrollView {
                id: eventsView
                anchors.top: linuxbrAgendaFilters.bottom
                anchors.bottom: parent.bottom
                anchors.left: parent.left
                anchors.right: parent.right'''),
        ('''                            id: eventGrid
                            columns: 3''', '''                            id: eventGrid
                            columns: 4'''),
        ('''                                maximumLineCount: 2
                                wrapMode: Text.Wrap
                            }
                        }
                    }
                }
            }

            PlasmaExtras.PlaceholderMessage {''', r'''                                maximumLineCount: 2
                                wrapMode: Text.Wrap
                            }
                            PlasmaComponents.ToolButton {
                                Layout.row: 0
                                Layout.column: 3
                                Layout.rowSpan: 2
                                icon.name: "appointment-new"
                                text: "Programar lembrete"
                                display: PlasmaComponents.AbstractButton.IconOnly
                                visible: eventItem.modelData.startDateTime.getTime() > Date.now()
                                onClicked: {
                                    const subject = String(eventItem.modelData.title || "").replace(/\s+/g, " ").trim().slice(0, 160);
                                    const time = Math.trunc(eventItem.modelData.startDateTime.getTime() / 1000);
                                    if (subject) Qt.openUrlExternally("linuxbr-action:///agenda-reminder/" + time + "/" + encodeURIComponent(subject));
                                }
                            }
                        }
                    }
                }
            }

            PlasmaExtras.PlaceholderMessage {''')],
      'org.kde.plasma.notifications/contents/ui/CompactRepresentation.qml': [
        ('    id: compactRoot', '    id: compactRoot\n    anchors.fill: parent\n    implicitWidth: 32\n    implicitHeight: 32')],
      'org.kde.plasma.notifications/contents/ui/main.qml': [
        ('import QtQuick 2.8', 'import QtQuick 2.8\nimport QtQuick.Layouts'),
        ('    id: root', '    id: root\n    Layout.minimumWidth: 32\n    Layout.minimumHeight: 32\n    preferredRepresentation: compactRepresentation')],
      'org.kde.plasma.notifications/contents/ui/global/Globals.qml': [
        ('import QtQml 2.15', 'import QtQml 2.15\nimport org.kde.plasma.workspace.dbus as LinuxBRDbus'),
        ('    id: globals', '''    id: globals

    property QtObject linuxbrPresentationWatcher: LinuxBRDbus.DBusServiceWatcher {
        busType: LinuxBRDbus.BusType.Session
        watchedService: {
            if (!globals.plasmoid) return "org.linuxbr.Presentation.NoScreen";
            const geometry = globals.plasmoid.containment.screenGeometry;
            const coordinates = [geometry.x, geometry.y, geometry.width, geometry.height];
            return "org.linuxbr.Presentation.Screen.g_"
                + coordinates.map(value => (value < 0 ? "n" : "p") + Math.abs(value)).join("_");
        }
        onRegisteredChanged: Qt.callLater(globals.positionPopups)
    }

    property var linuxbrSeenAlerts: []
    property QtObject linuxbrAlertOutput: P5Support.DataSource {
        engine: "executable"
        onNewData: (source, result) => disconnectSource(source)
    }
    function linuxbrSignalAlert(index, object) {
        if (linuxbrPresentationWatcher.registered || globals.inhibited) return;
        const entry = popupNotificationsModel.index(index, 0);
        const category = popupNotificationsModel.data(entry, NotificationManager.Notifications.CategoryRole);
        let type = "";
        if (category === "call" || category === "call.incoming") type = "call";
        if (["alarm", "alarm.clock", "x-kde.alarm.timer", "x-linuxbr.alarm.reminder"].includes(category)) type = "alarm";
        if (!type || linuxbrSeenAlerts.includes(object.notificationId)) return;
        linuxbrSeenAlerts.push(object.notificationId);
        linuxbrSeenAlerts = linuxbrSeenAlerts.slice(-128);
        const screen = globals.screenRect;
        const x = Math.trunc(screen.x + screen.width / 2);
        const y = Math.trunc(screen.y + screen.height / 2);
        linuxbrAlertOutput.connectSource("/usr/bin/python3 /usr/lib/linuxbr-system/accessibility_alerts.py --emitir " + type + " -- " + x + " " + y);
    }'''),
        ('            popup.visible = visible;', '            popup.visible = visible && !linuxbrPresentationWatcher.registered;'),
        ('''        onObjectAdded: (index, object) => {
            positionPopups();
            object.visible = true;
        }''','''        onObjectAdded: (index, object) => {
            positionPopups();
            object.visible = !linuxbrPresentationWatcher.registered;
            linuxbrSignalAlert(index, object);
        }''')],
      'org.kde.plasma.notifications/contents/ui/FullRepresentation.qml': [
        ('import QtQuick\n', 'import QtQuick\nimport QtQuick.Window\nimport org.kde.plasma.plasma5support as LinuxBRSupport\n'),
        ('PlasmaExtras.Representation {', '''PlasmaExtras.Representation {

    LinuxBRSupport.DataSource {
        id: linuxbrNotificationRouter
        engine: "executable"
        property string pendingCommand: ""
        property var openAction: null
        function route(entry, action) {
            if (!/^[A-Za-z0-9_][A-Za-z0-9_.+-]{0,248}$/.test(entry || "") || openAction) {
                action();
                return;
            }
            pendingCommand = "/usr/bin/linuxbr-workspaces --notification " + entry;
            openAction = action;
            connectSource(pendingCommand);
            linuxbrNotificationTimeout.restart();
        }
        function finish() {
            const action = openAction;
            disconnectSource(pendingCommand);
            linuxbrNotificationTimeout.stop();
            openAction = null;
            pendingCommand = "";
            if (action) {
                action();
            }
        }
        onNewData: (sourceName, data) => {
            if (sourceName === pendingCommand) {
                finish();
            }
        }
    }
    Timer {
        id: linuxbrNotificationTimeout
        interval: 3500
        repeat: false
        onTriggered: linuxbrNotificationRouter.finish()
    }'''),
        ('                    historyModel.invokeDefaultAction(idx);', '''                    const entry = historyModel.data(idx, NotificationManager.Notifications.DesktopEntryRole);
                    linuxbrNotificationRouter.route(entry, function() {
                        if (historyModel.data(idx, NotificationManager.Notifications.DesktopEntryRole) === entry) {
                            historyModel.invokeDefaultAction(idx);
                        }
                    });'''),
        ('''                        onActionInvoked: {
                            if (actionName === "default") {
                                historyModel.invokeDefaultAction(historyModel.index(index, 0));
                            } else {
                                historyModel.invokeAction(historyModel.index(index, 0), actionName);
                            }

                            delegateLoader.expire();
                        }''', '''                        onActionInvoked: {
                             const idx = historyModel.index(index, 0);
                             const entry = model.desktopEntry;
                             const selectedAction = actionName;
                             linuxbrNotificationRouter.route(entry, function() {
                                 if (historyModel.data(idx, NotificationManager.Notifications.DesktopEntryRole) !== entry) {
                                     return;
                                 }
                                 if (selectedAction === "default") {
                                     historyModel.invokeDefaultAction(idx);
                                 } else {
                                     historyModel.invokeAction(idx, selectedAction);
                                 }
                                 delegateLoader.expire();
                             });
                        }'''),
        ('Layout.preferredWidth: Kirigami.Units.gridUnit * 18', 'Layout.preferredWidth: Kirigami.Units.gridUnit * 22'),
        ('Layout.preferredHeight: Kirigami.Units.gridUnit * 24', 'Layout.preferredHeight: Math.min(Screen.desktopAvailableHeight * 0.85, Kirigami.Units.gridUnit * 42)'),
        ('Layout.maximumHeight: Kirigami.Units.gridUnit * 40', 'Layout.maximumHeight: Kirigami.Units.gridUnit * 48')],
      'org.kde.plasma.private.systemtray/contents/ui/HiddenItemsView.qml': [
        ('readonly property int columns: 2', 'readonly property int columns: 3'),
        ('readonly property int delegateHeight: (metrics.height * delegateMaxTextLines) + (delegateMargins * 2)', 'readonly property int delegateHeight: Math.max(80, (metrics.height * delegateMaxTextLines) + (delegateMargins * 2))')],
    }


def apply(root, restore=False):
    base=root/'usr/share/plasma/plasmoids'
    state=root/'var/lib/linuxbr/plasma-layout';state.mkdir(parents=True,exist_ok=True)
    manifest=state/'manifest.json'
    records=json.loads(manifest.read_text()) if manifest.exists() else {}
    # The panel supplies the task manager action to empty applet menus.
    # Retire the previous applet action on upgrades without overwriting edits.
    for name in RETIRED_PATCHES:
        record=records.pop(name,None)
        path=base/name
        if record and path.is_file():
            digest=hashlib.sha256(path.read_text().encode()).hexdigest()
            if digest==record['patched']:
                path.write_text(record['original'])
    for name,edits in patches().items():
        path=base/name
        if not path.exists():continue
        text=path.read_text();digest=hashlib.sha256(text.encode()).hexdigest()
        record=records.get(name)
        if restore:
            if record and digest==record['patched']:
                path.write_text(record['original'])
            records.pop(name,None)
            continue
        # Reapply from the saved upstream source so package upgrades can revise
        # our patch definitions without accumulating edits or losing restore.
        if record and digest==record['patched']:
            text=record['original']
        try:
            changed=text
            for old,new in edits:changed=replace(changed,old,new)
        except ValueError as error:
            print('Linux BR: mantendo '+name+': '+str(error));continue
        records[name]={'original':text,'patched':hashlib.sha256(changed.encode()).hexdigest()}
        path.write_text(changed)
    manifest.write_text(json.dumps(records,ensure_ascii=False))

if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--root',type=Path,default=Path('/'));parser.add_argument('--restore',action='store_true')
    args=parser.parse_args();apply(args.root,args.restore)
