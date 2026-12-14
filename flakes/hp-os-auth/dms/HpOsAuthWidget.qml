import QtQuick
import QtQuick.Layouts
import Quickshell.Io
import qs.Common
import qs.Services
import qs.Widgets
import qs.Modules.Plugins

PluginComponent {
    id: root

    property string authBin: pluginData.authBin || "/run/current-system/sw/bin/hp-os-auth"
    property string escapeBin: pluginData.escapeBin || "/run/current-system/sw/bin/hp-os-auth-escape"
    property string centerBin: pluginData.centerBin || "/run/current-system/sw/bin/hp-os-auth-center"

    property bool escaped: false
    property bool busy: false
    property int enabledRules: 0
    property int totalRules: 0
    property bool tpmEnrolled: false
    property bool ksecretdUnlocked: false
    property int chromeLoginCount: 0
    property string statusNote: ""
    property string errorText: ""

    popoutWidth: 340
    popoutHeight: 430

    pillRightClickAction: () => {
        root.refresh();
        root.triggerPopout();
    }

    Component.onCompleted: root.refresh()

    Timer {
        interval: 30000
        repeat: true
        running: true
        triggeredOnStart: false
        onTriggered: root.refresh()
    }

    function refresh() {
        if (statusProcess.running)
            return;
        statusProcess.command = [root.authBin, "status", "--json"];
        statusProcess.running = true;
    }

    function runAction(cmd, note) {
        if (actionProcess.running)
            return;
        root.busy = true;
        root.errorText = "";
        root.statusNote = note || "";
        actionProcess.command = cmd;
        actionProcess.running = true;
    }

    function openCenter() {
        launchCenterProcess.command = [root.centerBin];
        launchCenterProcess.running = true;
        root.statusNote = "Opened Passkeys & Vault Control Center";
    }

    Process {
        id: statusProcess
        stdout: StdioCollector {}

        onExited: (exitCode, exitStatus) => {
            const text = String(statusProcess.stdout.text || "").trim();
            if (exitCode !== 0 || text.length === 0) {
                root.errorText = "Unable to read hp-os-auth status";
                return;
            }
            try {
                const data = JSON.parse(text);
                root.escaped = Boolean(data.escape && data.escape.escaped);
                root.enabledRules = Number((data.allowlist && data.allowlist.enabledCount) || 0);
                root.totalRules = Number((data.allowlist && data.allowlist.ruleCount) || 0);
                root.tpmEnrolled = Boolean(data.tpmWallet && data.tpmWallet.enrolled);
                root.ksecretdUnlocked = Boolean(data.vault && data.vault.ksecretdUnlocked);
                root.chromeLoginCount = Number((data.vault && data.vault.chromeLoginCount) || 0);
                root.errorText = "";
            } catch (err) {
                root.errorText = "Invalid status JSON";
            }
        }
    }

    Process {
        id: actionProcess
        stdout: StdioCollector {}

        onExited: (exitCode, exitStatus) => {
            root.busy = false;
            if (exitCode !== 0) {
                root.errorText = "Command exited with status " + exitCode;
            }
            root.refresh();
        }
    }

    Process {
        id: launchCenterProcess
    }

    horizontalBarPill: Component {
        Row {
            spacing: 5

            Rectangle {
                width: root.iconSize + 2
                height: Math.max(16, root.iconSize - 2)
                radius: 5
                anchors.verticalCenter: parent.verticalCenter
                color: root.escaped
                    ? Qt.rgba(0.90, 0.27, 0.28, 0.22)
                    : Qt.rgba(Theme.primary.r, Theme.primary.g, Theme.primary.b, 0.16)
                border.width: 1
                border.color: root.escaped
                    ? Qt.rgba(0.90, 0.27, 0.28, 0.55)
                    : Qt.rgba(Theme.primary.r, Theme.primary.g, Theme.primary.b, 0.48)

                DankIcon {
                    anchors.centerIn: parent
                    name: root.escaped ? "gpp_bad" : "verified_user"
                    size: root.iconSize - 6
                    color: root.escaped ? "#E64548" : Theme.primary
                }
            }

            StyledText {
                text: root.escaped ? "Auth OFF" : ("Passkeys " + root.enabledRules)
                font.pixelSize: Theme.barTextSize(root.barThickness, root.barConfig?.fontScale, root.barConfig?.maximizeWidgetText)
                color: root.escaped ? "#E64548" : Theme.surfaceText
                anchors.verticalCenter: parent.verticalCenter
            }
        }
    }

    verticalBarPill: Component {
        Column {
            spacing: 2

            Rectangle {
                width: root.iconSize + 2
                height: Math.max(16, root.iconSize - 2)
                radius: 5
                anchors.horizontalCenter: parent.horizontalCenter
                color: root.escaped
                    ? Qt.rgba(0.90, 0.27, 0.28, 0.22)
                    : Qt.rgba(Theme.primary.r, Theme.primary.g, Theme.primary.b, 0.16)
                border.width: 1
                border.color: root.escaped
                    ? Qt.rgba(0.90, 0.27, 0.28, 0.55)
                    : Qt.rgba(Theme.primary.r, Theme.primary.g, Theme.primary.b, 0.48)

                DankIcon {
                    anchors.centerIn: parent
                    name: root.escaped ? "gpp_bad" : "verified_user"
                    size: root.iconSize - 6
                    color: root.escaped ? "#E64548" : Theme.primary
                }
            }

            StyledText {
                text: root.escaped ? "OFF" : String(root.enabledRules)
                font.pixelSize: Theme.barTextSize(root.barThickness, root.barConfig?.fontScale, root.barConfig?.maximizeWidgetText)
                color: root.escaped ? "#E64548" : Theme.surfaceText
                anchors.horizontalCenter: parent.horizontalCenter
            }
        }
    }

    popoutContent: Component {
        PopoutComponent {
            id: popout
            headerText: "HP-OS Passkeys & Vault"
            detailsText: root.escaped
                ? "Escape Valve active — auto-auth paused"
                : (root.enabledRules + "/" + root.totalRules + " trusted sites · TPM No PCR 7")
            showCloseButton: true

            Column {
                width: parent.width
                spacing: Theme.spacingS

                // Status Overview Card
                Rectangle {
                    width: parent.width
                    height: 92
                    radius: Theme.cornerRadius
                    color: Theme.surfaceContainerHigh
                    border.width: 1
                    border.color: Qt.rgba(Theme.primary.r, Theme.primary.g, Theme.primary.b, 0.28)

                    ColumnLayout {
                        anchors.fill: parent
                        anchors.margins: Theme.spacingM
                        spacing: 4

                        RowLayout {
                            Layout.fillWidth: true
                            StyledText {
                                text: "Unattended Passkeys"
                                font.pixelSize: Theme.fontSizeSmall
                                color: Theme.surfaceVariantText
                                Layout.fillWidth: true
                            }
                            StyledText {
                                text: root.escaped ? "DISABLED" : (root.enabledRules + " / " + root.totalRules + " ACTIVE")
                                font.pixelSize: Theme.fontSizeSmall
                                font.weight: Font.DemiBold
                                color: root.escaped ? "#E64548" : Theme.primary
                            }
                        }

                        RowLayout {
                            Layout.fillWidth: true
                            StyledText {
                                text: "TPM 2.0 Wallet (Owner)"
                                font.pixelSize: Theme.fontSizeSmall
                                color: Theme.surfaceVariantText
                                Layout.fillWidth: true
                            }
                            StyledText {
                                text: root.tpmEnrolled ? "SEALED" : "NOT ENROLLED"
                                font.pixelSize: Theme.fontSizeSmall
                                font.weight: Font.DemiBold
                                color: root.tpmEnrolled ? "#58C979" : Theme.surfaceText
                            }
                        }

                        RowLayout {
                            Layout.fillWidth: true
                            StyledText {
                                text: "Chrome / ksecretd Vault"
                                font.pixelSize: Theme.fontSizeSmall
                                color: Theme.surfaceVariantText
                                Layout.fillWidth: true
                            }
                            StyledText {
                                text: root.chromeLoginCount + " logins · " + (root.ksecretdUnlocked ? "OPEN" : "LOCKED")
                                font.pixelSize: Theme.fontSizeSmall
                                font.weight: Font.DemiBold
                                color: Theme.surfaceText
                            }
                        }
                    }
                }

                // Primary Action: Open Full Control Center GUI
                Rectangle {
                    width: parent.width
                    height: 44
                    radius: Theme.cornerRadius
                    color: centerMouse.containsMouse
                        ? Qt.rgba(Theme.primary.r, Theme.primary.g, Theme.primary.b, 0.92)
                        : Theme.primary

                    RowLayout {
                        anchors.fill: parent
                        anchors.margins: Theme.spacingM
                        spacing: Theme.spacingS

                        DankIcon {
                            name: "tune"
                            size: Theme.iconSize - 4
                            color: "#FFFFFF"
                        }
                        StyledText {
                            text: "Open Passkeys & Vault Center"
                            font.pixelSize: Theme.fontSizeMedium
                            font.weight: Font.DemiBold
                            color: "#FFFFFF"
                            Layout.fillWidth: true
                        }
                        DankIcon {
                            name: "open_in_new"
                            size: Theme.iconSize - 6
                            color: "#FFFFFF"
                        }
                    }

                    MouseArea {
                        id: centerMouse
                        anchors.fill: parent
                        hoverEnabled: true
                        cursorShape: Qt.PointingHandCursor
                        onClicked: root.openCenter()
                    }
                }

                // Secondary Action: Test TPM Auto-Open Wallet
                Rectangle {
                    width: parent.width
                    height: 40
                    radius: Theme.cornerRadius
                    color: unlockMouse.containsMouse ? Theme.surfaceContainerHighest : Theme.surfaceContainerHigh

                    RowLayout {
                        anchors.fill: parent
                        anchors.margins: Theme.spacingM
                        spacing: Theme.spacingS

                        DankIcon {
                            name: "lock_open"
                            size: Theme.iconSize - 5
                            color: Theme.primary
                        }
                        StyledText {
                            text: "Unlock KWallet via TPM 2.0"
                            font.pixelSize: Theme.fontSizeSmall
                            color: Theme.surfaceText
                            Layout.fillWidth: true
                        }
                    }

                    MouseArea {
                        id: unlockMouse
                        anchors.fill: parent
                        hoverEnabled: true
                        cursorShape: Qt.PointingHandCursor
                        enabled: !root.busy
                        onClicked: root.runAction([root.authBin, "unlock-wallet"], "Checked TPM 2.0 wallet unlock")
                    }
                }

                // Emergency Escape Valve Toggle
                Rectangle {
                    width: parent.width
                    height: 42
                    radius: Theme.cornerRadius
                    color: root.escaped
                        ? (escMouse.containsMouse ? Qt.rgba(0.03, 0.48, 0.27, 0.95) : "#087A45")
                        : (escMouse.containsMouse ? Qt.rgba(0.90, 0.27, 0.28, 0.95) : "#D9262A")

                    RowLayout {
                        anchors.fill: parent
                        anchors.margins: Theme.spacingM
                        spacing: Theme.spacingS

                        DankIcon {
                            name: root.escaped ? "check_circle" : "emergency_home"
                            size: Theme.iconSize - 5
                            color: "#FFFFFF"
                        }
                        StyledText {
                            text: root.escaped ? "Re-Enable Auto-Auth" : "Emergency Pause (Escape Valve)"
                            font.pixelSize: Theme.fontSizeSmall
                            font.weight: Font.DemiBold
                            color: "#FFFFFF"
                            Layout.fillWidth: true
                        }
                    }

                    MouseArea {
                        id: escMouse
                        anchors.fill: parent
                        hoverEnabled: true
                        cursorShape: Qt.PointingHandCursor
                        enabled: !root.busy
                        onClicked: root.runAction(
                            [root.escapeBin, root.escaped ? "enable" : "disable"],
                            root.escaped ? "Re-enabled auto-auth" : "Escape Valve activated"
                        )
                    }
                }

                // Footer: Refresh + Feedback
                RowLayout {
                    width: parent.width
                    spacing: Theme.spacingS

                    StyledText {
                        text: root.errorText.length > 0 ? root.errorText : root.statusNote
                        font.pixelSize: Theme.fontSizeSmall - 1
                        color: root.errorText.length > 0 ? "#E64548" : Theme.surfaceVariantText
                        elide: Text.ElideRight
                        Layout.fillWidth: true
                    }

                    Rectangle {
                        width: 84
                        height: 30
                        radius: Theme.cornerRadius
                        color: refreshMouse.containsMouse ? Theme.surfaceContainerHighest : Theme.surfaceContainerHigh

                        Row {
                            anchors.centerIn: parent
                            spacing: 4
                            DankIcon { name: "refresh"; size: Theme.iconSize - 7; color: Theme.surfaceText }
                            StyledText { text: "Refresh"; font.pixelSize: Theme.fontSizeSmall - 1; color: Theme.surfaceText }
                        }

                        MouseArea {
                            id: refreshMouse
                            anchors.fill: parent
                            hoverEnabled: true
                            cursorShape: Qt.PointingHandCursor
                            onClicked: root.refresh()
                        }
                    }
                }
            }
        }
    }
}
