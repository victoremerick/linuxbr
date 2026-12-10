pragma ComponentBehavior: Bound

import QtQuick
import QtQuick.Layouts
import org.kde.kitemmodels as KItemModels
import org.kde.kirigami as Kirigami
import org.kde.plasma.components as PC3
import "linuxbrPinnedFolders.js" as Folders

ColumnLayout {
    id: root
    required property var favoritesModel
    required property string serializedFolders
    property var folders: Folders.readFolders(serializedFolders)
    property var favorites: []
    property int activeFolder: -1
    property string currentApp: ""
    property bool editing: false
    readonly property var currentFolder: folders[activeFolder] || null
    readonly property var shownApps: {
        if (currentFolder) {
            return currentFolder.apps.map(id => favorites.find(item => item.id === id)).filter(item => !!item);
        }
        const assigned = new Set();
        for (const folder of folders) {
            for (const app of folder.apps) assigned.add(app);
        }
        return favorites.filter(item => !assigned.has(item.id));
    }
    signal foldersEdited(string text)
    signal applicationStarted
    spacing: Kirigami.Units.smallSpacing

    function refresh() {
        if (!favoritesModel) return;
        const idRole = favoritesModel.KItemModels.KRoleNames.role("favoriteId");
        const updated = [];
        for (let row = 0; row < favoritesModel.count; ++row) {
            const index = favoritesModel.index(row, 0);
            const id = String(favoritesModel.data(index, idRole));
            if (/^(?:applications:)?[A-Za-z0-9_.+-]{1,240}\.desktop$/.test(id)) {
                updated.push({id: id, row: row, label: String(favoritesModel.data(index, Qt.DisplayRole)),
                              icon: favoritesModel.data(index, Qt.DecorationRole)});
            }
        }
        favorites = updated;
    }

    function save(data) {
        foldersEdited(JSON.stringify(data));
    }

    function openFolder(index) {
        activeFolder = index;
        currentApp = "";
        editing = false;
    }

    function launch(app) {
        if (favoritesModel.trigger(app.row, "", null)) applicationStarted();
    }

    function beginEdit() {
        editor.text = currentFolder ? currentFolder.name : "";
        editing = true;
        editor.forceActiveFocus();
        editor.selectAll();
    }

    function commitName() {
        const value = editor.text.trim();
        if (!value) return;
        const index = activeFolder;
        if (folders.some((item, position) => item.name.toLocaleLowerCase() === value.toLocaleLowerCase() && position !== index)) {
            result.text = "Já existe uma pasta com este nome.";
            return;
        }
        if (index < 0) {
            if (folders.length >= 24) return;
            const next = folders.length;
            save([...folders, {name: value, apps: []}]);
            activeFolder = next;
        } else {
            save(folders.map((folder, position) => position === index ? {name: value, apps: folder.apps} : folder));
        }
        editing = false;
        result.text = "";
    }

    Component.onCompleted: refresh()
    onVisibleChanged: if (visible) refresh()
    Connections {
        target: root.favoritesModel
        function onModelReset() { root.refresh(); }
        function onRowsInserted() { root.refresh(); }
        function onRowsRemoved() { root.refresh(); }
        function onRowsMoved() { root.refresh(); }
        function onDataChanged() { root.refresh(); }
    }

    RowLayout {
        Layout.fillWidth: true
        PC3.ToolButton {
            visible: root.activeFolder >= 0
            icon.name: "go-previous"
            text: "Voltar às pastas"
            display: PC3.AbstractButton.IconOnly
            onClicked: root.openFolder(-1)
        }
        Kirigami.Heading {
            Layout.fillWidth: true
            level: 4
            elide: Text.ElideRight
            textFormat: Text.PlainText
            text: root.currentFolder ? root.currentFolder.name : "Pastas do Iniciar"
        }
        PC3.ToolButton {
            icon.name: root.currentFolder ? "edit-rename" : "folder-new"
            text: root.currentFolder ? "Renomear pasta" : "Nova pasta"
            display: PC3.AbstractButton.IconOnly
            enabled: !!root.currentFolder || root.folders.length < 24
            onClicked: root.beginEdit()
        }
    }

    RowLayout {
        Layout.fillWidth: true
        visible: root.editing
        PC3.TextField {
            id: editor
            Layout.fillWidth: true
            placeholderText: "Nome da pasta"
            Accessible.name: "Nome da pasta"
            maximumLength: 45
            onAccepted: root.commitName()
            Keys.onEscapePressed: root.editing = false
        }
        PC3.ToolButton {
            icon.name: "dialog-ok-apply"
            text: "Salvar nome"
            display: PC3.AbstractButton.IconOnly
            onClicked: root.commitName()
        }
        PC3.ToolButton {
            icon.name: "dialog-cancel"
            text: "Cancelar"
            display: PC3.AbstractButton.IconOnly
            onClicked: root.editing = false
        }
    }

    PC3.Label {
        id: result
        visible: text !== ""
        Layout.fillWidth: true
        wrapMode: Text.WordWrap
    }

    PC3.ScrollView {
        Layout.fillWidth: true
        Layout.fillHeight: true
        contentWidth: availableWidth
        ColumnLayout {
            spacing: 1
            Repeater {
                model: root.currentFolder ? [] : root.folders
                PC3.ItemDelegate {
                    required property int index
                    required property var modelData
                    Layout.fillWidth: true
                    icon.name: "folder"
                    text: modelData.name
                    onClicked: root.openFolder(index)
                }
            }
            Repeater {
                model: root.shownApps
                PC3.ItemDelegate {
                    id: launchEntry
                    required property var modelData
                    Layout.fillWidth: true
                    highlighted: root.currentApp === modelData.id
                    text: modelData.label
                    Accessible.name: modelData.label
                    onClicked: root.currentApp = modelData.id
                    onDoubleClicked: root.launch(modelData)
                    Keys.onReturnPressed: root.launch(modelData)
                    contentItem: RowLayout {
                        Kirigami.Icon {
                            Layout.preferredWidth: Kirigami.Units.iconSizes.smallMedium
                            Layout.preferredHeight: Kirigami.Units.iconSizes.smallMedium
                            source: launchEntry.modelData.icon || "application-x-executable"
                        }
                        PC3.Label {
                            Layout.fillWidth: true
                            textFormat: Text.PlainText
                            text: launchEntry.modelData.label
                            elide: Text.ElideRight
                        }
                    }
                }
            }
            PC3.Label {
                visible: !!root.currentFolder && root.shownApps.length === 0
                Layout.fillWidth: true
                wrapMode: Text.WordWrap
                text: "Escolha um aplicativo fora das pastas e mova-o para cá."
            }
        }
    }

    RowLayout {
        Layout.fillWidth: true
        visible: root.currentApp !== ""
        PC3.ToolButton {
            icon.name: "system-run"
            text: "Abrir aplicativo"
            display: PC3.AbstractButton.IconOnly
            onClicked: {
                const selected = root.shownApps.find(app => app.id === root.currentApp);
                if (selected) root.launch(selected);
            }
        }
        PC3.ComboBox {
            id: destinations
            Layout.fillWidth: true
            model: [{name: "Fora das pastas"}].concat(root.folders)
            textRole: "name"
            Accessible.name: "Pasta de destino"
            currentIndex: root.activeFolder + 1
        }
        PC3.ToolButton {
            icon.name: "document-send"
            text: "Mover para a pasta escolhida"
            display: PC3.AbstractButton.IconOnly
            enabled: destinations.currentIndex !== root.activeFolder + 1
            onClicked: {
                const target = destinations.currentIndex - 1;
                if (target >= 0 && root.folders[target].apps.length >= 40) {
                    result.text = "A pasta aceita até 40 aplicativos.";
                    return;
                }
                root.save(Folders.assign(root.folders, root.currentApp, target));
                root.currentApp = "";
                result.text = "";
            }
        }
        PC3.ToolButton {
            visible: root.activeFolder >= 0
            icon.name: "go-up"
            text: "Subir aplicativo"
            display: PC3.AbstractButton.IconOnly
            onClicked: root.save(Folders.reorder(root.folders, root.activeFolder, root.currentApp, -1))
        }
        PC3.ToolButton {
            visible: root.activeFolder >= 0
            icon.name: "go-down"
            text: "Descer aplicativo"
            display: PC3.AbstractButton.IconOnly
            onClicked: root.save(Folders.reorder(root.folders, root.activeFolder, root.currentApp, 1))
        }
    }

    PC3.Button {
        visible: !!root.currentFolder
        text: "Desfazer pasta"
        icon.name: "folder-remove"
        onClicked: {
            const removed = root.activeFolder;
            root.openFolder(-1);
            root.save(root.folders.filter((folder, index) => index !== removed));
        }
    }
}
