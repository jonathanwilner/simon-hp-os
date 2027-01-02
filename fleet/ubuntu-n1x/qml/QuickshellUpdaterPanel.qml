import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import Quickshell
import Quickshell.Io

// Native Quickshell Control Center & Popout panel for GMT-OS / HP-OS N1X Updates & Rollback.
// Shared between HP-OS Control Center (UpdaterControl.qml) and DankMaterialShell (UpdaterWidget.qml).
Pane {
    id: root
    property bool compact: true
    property string initialTab: "updater"
    property string tab: initialTab
    property string cli: "@updaterBin@"
    property color errorColor: "#E64548"
    property var state: ({})
    property bool loaded: false
    property bool nvidiaEnabled: true
    property string selectedGenPath: ""
    property string logText: ""
    readonly property bool busy: poll.running || mutate.running || restoreProc.running
    readonly property string stateSummary: !loaded
        ? "Checking system state…"
        : ("NVIDIA " + (state.nvidiaDisplay || "620.85.02") + " · " + (state.channel || "main"))

    onInitialTabChanged: root.tab = root.initialTab
    padding: compact ? 10 : 16

    FontLoader {
        id: silverFont
        source: Qt.resolvedUrl("../fonts/GMTOSSilver-Bold.ttf")
    }
    FontLoader {
        id: dialFont
        source: Qt.resolvedUrl("../fonts/GMTOSDial-Regular.ttf")
    }

    function resolvedCli() {
        return (root.cli && root.cli.indexOf("@") < 0) ? root.cli : "hp-os-n1x-updater";
    }

    function refresh() {
        if (!poll.running) {
            poll.command = [resolvedCli(), "--json-state"];
            poll.running = true;
        }
    }

    function setChannel(ch) {
        if (busy) return;
        mutate.command = [resolvedCli(), "--set-channel", ch];
        mutate.running = true;
    }

    function setAutoupdate(mode) {
        if (busy) return;
        mutate.command = [resolvedCli(), "--set-autoupdate", mode];
        mutate.running = true;
    }

    function spawnUpdate() {
        const args = [resolvedCli(), "--spawn-update", "--channel", state.channel || "main"];
        if (!root.nvidiaEnabled) args.push("--no-nvidia");
        launcher.command = args;
        launcher.running = true;
    }

    function openStandalone() {
        launcher.command = [resolvedCli(), "--standalone"];
        launcher.running = true;
    }

    function restoreGeneration() {
        if (busy || !root.selectedGenPath) return;
        root.logText = "Activating " + root.selectedGenPath + " …\n";
        restoreProc.command = [resolvedCli(), "--activate-generation", root.selectedGenPath];
        restoreProc.running = true;
    }

    Component.onCompleted: refresh()

    Process {
        id: poll
        stdout: StdioCollector {
            onStreamFinished: {
                try {
                    const parsed = JSON.parse(text);
                    root.state = parsed;
                    root.loaded = true;
                    root.nvidiaEnabled = Boolean(parsed.defaultNvidiaToggle);
                    const gens = parsed.generations || [];
                    if (!root.selectedGenPath && gens.length > 0) {
                        const prev = gens.find(g => !g.isCurrent);
                        root.selectedGenPath = prev ? prev.storePath : gens[0].storePath;
                    }
                } catch (e) {}
            }
        }
    }

    Process {
        id: mutate
        onExited: (code, status) => root.refresh()
    }

    Process {
        id: launcher
    }

    Process {
        id: restoreProc
        stdout: SplitParser { onRead: data => { root.logText += data + "\n"; } }
        stderr: SplitParser { onRead: data => { root.logText += data + "\n"; } }
        onExited: (code, status) => {
            root.logText += (code === 0 ? "Rollback complete.\n" : ("Rollback exited " + code + ".\n"));
            root.refresh();
        }
    }

    ColumnLayout {
        anchors.fill: parent
        spacing: 10

        // Obsidian GMT-OS 904L Silver "Pepsi" Horological Header + HP 4-Slash Emblem + Tab Switcher
        Rectangle {
            Layout.fillWidth: true
            implicitHeight: 54
            radius: 15
            color: "#101215"
            border.width: 1
            border.color: "#58CFD8E6"

            Item {
                anchors.top: parent.top
                anchors.topMargin: 1
                anchors.left: parent.left
                anchors.leftMargin: 13
                anchors.right: parent.right
                anchors.rightMargin: 13
                height: 2

                Rectangle {
                    anchors.left: parent.left
                    anchors.top: parent.top
                    anchors.bottom: parent.bottom
                    width: Math.floor(parent.width / 2)
                    color: "#1D4ED8"
                }
                Rectangle {
                    anchors.right: parent.right
                    anchors.top: parent.top
                    anchors.bottom: parent.bottom
                    width: parent.width - Math.floor(parent.width / 2)
                    color: "#C82333"
                }
            }

            RowLayout {
                anchors.fill: parent
                anchors.topMargin: 2
                anchors.leftMargin: 12
                anchors.rightMargin: 10
                spacing: 8

                Image {
                    source: Qt.resolvedUrl("assets/gmt-dial-medallion.png")
                    Layout.preferredWidth: 28
                    Layout.preferredHeight: 28
                    fillMode: Image.PreserveAspectFit
                    smooth: true
                }

                ColumnLayout {
                    spacing: 0
                    Text {
                        text: "GMT-OS"
                        font.family: silverFont.status === FontLoader.Ready ? silverFont.name : "Sans Serif"
                        font.pixelSize: 14
                        font.weight: Font.Bold
                        font.letterSpacing: 1.2
                        color: "#E8EEF7"
                    }
                    Text {
                        text: "N1X SYSTEM UPDATES"
                        font.family: dialFont.status === FontLoader.Ready ? dialFont.name : "Sans Serif"
                        font.pixelSize: 9
                        font.letterSpacing: 0.9
                        color: "#9AA6B8"
                    }
                }

                Item { Layout.fillWidth: true }

                Image {
                    source: Qt.resolvedUrl("assets/hp-slash-silver.svg")
                    sourceSize: Qt.size(44, 52)
                    Layout.preferredWidth: 22
                    Layout.preferredHeight: 26
                    fillMode: Image.PreserveAspectFit
                    smooth: true
                }

                Button {
                    text: "Updater"
                    highlighted: root.tab === "updater"
                    onClicked: root.tab = "updater"
                }
                Button {
                    text: "Rollback"
                    highlighted: root.tab === "rollback"
                    onClicked: { root.tab = "rollback"; root.refresh(); }
                }
            }
        }

        // UPDATER PANE
        ColumnLayout {
            Layout.fillWidth: true
            Layout.fillHeight: true
            visible: root.tab === "updater"
            spacing: 8

            RowLayout {
                Layout.fillWidth: true
                spacing: 6
                Label { text: "Channel"; Layout.preferredWidth: 84 }
                Button {
                    Layout.fillWidth: true
                    text: "main"
                    highlighted: (root.state.channel || "main") === "main"
                    onClicked: root.setChannel("main")
                }
                Button {
                    Layout.fillWidth: true
                    text: "fleet-stable"
                    highlighted: root.state.channel === "fleet-stable"
                    onClicked: root.setChannel("fleet-stable")
                }
            }

            RowLayout {
                Layout.fillWidth: true
                spacing: 6
                Label { text: "Auto (6h)"; Layout.preferredWidth: 84 }
                Button {
                    Layout.fillWidth: true
                    text: "Auto"
                    highlighted: (root.state.autoupdate || "auto") === "auto"
                    onClicked: root.setAutoupdate("auto")
                }
                Button {
                    Layout.fillWidth: true
                    text: "Stage"
                    highlighted: root.state.autoupdate === "stage"
                    onClicked: root.setAutoupdate("stage")
                }
                Button {
                    Layout.fillWidth: true
                    text: "Manual"
                    highlighted: root.state.autoupdate === "manual"
                    onClicked: root.setAutoupdate("manual")
                }
            }

            CheckBox {
                Layout.fillWidth: true
                checked: root.nvidiaEnabled
                text: "NVIDIA 620.85.02 + Omarchy N1X"
                onToggled: root.nvidiaEnabled = checked
            }

            GridLayout {
                Layout.fillWidth: true
                columns: 2
                rowSpacing: 4
                columnSpacing: 10
                Label { text: "NVIDIA Driver"; opacity: 0.72 }
                Label { text: root.state.nvidiaDisplay || "—"; Layout.fillWidth: true; horizontalAlignment: Text.AlignRight }
                Label { text: "Kernel"; opacity: 0.72 }
                Label { text: root.state.kernelRelease || "—"; Layout.fillWidth: true; horizontalAlignment: Text.AlignRight; elide: Text.ElideLeft }
                Label { text: "Active Commit"; opacity: 0.72 }
                Label { text: root.state.activeCommit || "—"; Layout.fillWidth: true; horizontalAlignment: Text.AlignRight }
            }

            Item { Layout.fillHeight: true }

            RowLayout {
                Layout.fillWidth: true
                spacing: 8
                Button {
                    Layout.fillWidth: true
                    highlighted: true
                    text: "Check & Update Now"
                    enabled: !root.busy
                    onClicked: root.spawnUpdate()
                }
                Button {
                    text: "Window"
                    onClicked: root.openStandalone()
                }
            }
        }

        // ROLLBACK PANE
        ColumnLayout {
            Layout.fillWidth: true
            Layout.fillHeight: true
            visible: root.tab === "rollback"
            spacing: 8

            ListView {
                id: rbList
                Layout.fillWidth: true
                Layout.fillHeight: true
                Layout.minimumHeight: 160
                clip: true
                spacing: 4
                model: root.state.generations || []
                delegate: ItemDelegate {
                    required property var modelData
                    width: rbList.width
                    highlighted: root.selectedGenPath === modelData.storePath
                    text: "#" + modelData.number + (modelData.isCurrent ? " · Current · " : " · ") + modelData.summary + " (" + modelData.createdUtc + ")"
                    onClicked: root.selectedGenPath = modelData.storePath
                }
            }

            Label {
                Layout.fillWidth: true
                visible: root.logText.length > 0
                text: root.logText.trim()
                wrapMode: Text.Wrap
                maximumLineCount: 4
                elide: Text.ElideLeft
                font.pixelSize: 11
            }

            RowLayout {
                Layout.fillWidth: true
                spacing: 8
                Button {
                    text: "Refresh"
                    enabled: !root.busy
                    onClicked: root.refresh()
                }
                Button {
                    Layout.fillWidth: true
                    highlighted: true
                    text: restoreProc.running ? "Restoring…" : "Restore Generation"
                    enabled: !root.busy && root.selectedGenPath.length > 0
                    onClicked: root.restoreGeneration()
                }
            }
        }
    }
}
