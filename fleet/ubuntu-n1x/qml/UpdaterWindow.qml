import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import QtQuick.Window

Window {
    id: win
    width: 804
    height: 576
    visible: true
    color: "transparent"
    title: "GMT-OS N1X Updater"
    flags: Qt.FramelessWindowHint | Qt.Window

    readonly property bool isDark: backend.theme === "dark"
    readonly property color colCanvas: isDark ? "#18181A" : "#F1F3F5"
    readonly property color colSurface: isDark ? "#202224" : "#FFFFFF"
    readonly property color colElevated: isDark ? "#2C2F33" : "#E8EDF3"
    readonly property color colElevatedHover: isDark ? "#363A40" : "#DFE6EE"
    readonly property color colRim: isDark ? "#24FFFFFF" : "#260A59F7"
    readonly property color colSilverRim: "#58CFD8E6"
    readonly property color colBrand: isDark ? "#5291FF" : "#0A59F7"
    readonly property color colBrandFill: isDark ? "#317AF7" : "#0A59F7"
    readonly property color colAccentSoft: isDark ? "#335291FF" : "#220A59F7"
    readonly property color colSilverText: "#E8EEF7"
    readonly property color colSilverSubtext: "#9AA6B8"
    readonly property color colPepsiBlue: "#1D4ED8"
    readonly property color colPepsiRed: "#C82333"
    readonly property color colText: isDark ? "#ECEFF4" : "#182431"
    readonly property color colSubtext: isDark ? "#AFB8C6" : "#5B6573"
    readonly property color colDivider: isDark ? "#1AFFFFFF" : "#17000000"
    readonly property string fontSilver: backend.silverFontFamily
    readonly property string fontDial: backend.dialFontFamily
    readonly property string fontMono: "DejaVu Sans Mono"

    Rectangle {
        id: rootSurface
        anchors.fill: parent
        radius: 22
        color: win.colCanvas
        border.width: 1
        border.color: win.isDark ? "#38CFD8E6" : "#2E0A59F7"
        clip: true

        ColumnLayout {
            anchors.fill: parent
            anchors.margins: 16
            spacing: 14

            // HarmonyOS 7 / GMT-OS Top Optical Capsule Bar (zero OS window dots or status pills)
            Rectangle {
                Layout.fillWidth: true
                implicitHeight: 54
                radius: 22
                color: win.colSurface
                border.width: 1
                border.color: win.colRim

                MouseArea {
                    anchors.fill: parent
                    onPressed: win.startSystemMove()
                }

                RowLayout {
                    anchors.fill: parent
                    anchors.leftMargin: 12
                    anchors.rightMargin: 12
                    spacing: 10

                    // Obsidian horological brand capsule so 904L Platinum-Silver has >= 11:1 contrast in Light & Dark
                    Rectangle {
                        implicitHeight: 36
                        implicitWidth: brandRow.implicitWidth + 18
                        radius: 18
                        color: "#111215"
                        border.width: 1
                        border.color: win.colSilverRim

                        RowLayout {
                            id: brandRow
                            anchors.centerIn: parent
                            spacing: 8

                            Image {
                                source: backend.medallionUrl
                                Layout.preferredWidth: 24
                                Layout.preferredHeight: 24
                                fillMode: Image.PreserveAspectFit
                                smooth: true
                                mipmap: true
                            }

                            Text {
                                text: "GMT-OS"
                                font.family: win.fontSilver
                                font.pixelSize: 15
                                font.weight: Font.Bold
                                font.letterSpacing: 1.2
                                color: win.colSilverText
                            }

                            Text {
                                text: "N1X"
                                font.family: win.fontDial
                                font.pixelSize: 12
                                font.weight: Font.Bold
                                font.letterSpacing: 0.9
                                color: win.colSilverSubtext
                            }
                        }
                    }

                    RowLayout {
                        spacing: 6
                        NavPillButton {
                            label: "Updater"
                            active: backend.tab === "updater"
                            onClicked: backend.setTab("updater")
                        }
                        NavPillButton {
                            label: "Rollback"
                            active: backend.tab === "rollback"
                            onClicked: backend.setTab("rollback")
                        }
                    }

                    Item { Layout.fillWidth: true }

                    NavPillButton {
                        label: win.isDark ? "Light" : "Dark"
                        active: false
                        onClicked: backend.toggleTheme()
                    }
                    NavPillButton {
                        label: "Portal"
                        active: false
                        onClicked: backend.openPortal()
                    }
                    NavPillButton {
                        label: "Close"
                        active: false
                        onClicked: backend.closeWindow()
                    }
                }
            }

            // ---------------- VIEW 1: UPDATER ----------------
            RowLayout {
                Layout.fillWidth: true
                Layout.fillHeight: true
                visible: backend.tab === "updater"
                spacing: 14

                // Left Card: Controls
                Rectangle {
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    Layout.preferredWidth: 1
                    radius: 20
                    color: win.colSurface
                    border.width: 1
                    border.color: win.colRim

                    ColumnLayout {
                        anchors.fill: parent
                        anchors.margins: 18
                        spacing: 12

                        Text {
                            text: "Controls"
                            font.family: win.fontDial
                            font.pixelSize: 15
                            font.weight: Font.DemiBold
                            color: win.colText
                        }

                        Text {
                            text: "Channel"
                            font.family: win.fontDial
                            font.pixelSize: 12
                            color: win.colSubtext
                        }

                        RowLayout {
                            Layout.fillWidth: true
                            spacing: 8
                            SegChoiceButton {
                                Layout.fillWidth: true
                                label: "main"
                                selected: backend.channel === "main"
                                onClicked: backend.setChannel("main")
                            }
                            SegChoiceButton {
                                Layout.fillWidth: true
                                label: "fleet-stable"
                                selected: backend.channel === "fleet-stable"
                                onClicked: backend.setChannel("fleet-stable")
                            }
                        }

                        Text {
                            text: "Automatic Updates (6h)"
                            font.family: win.fontDial
                            font.pixelSize: 12
                            color: win.colSubtext
                        }

                        RowLayout {
                            Layout.fillWidth: true
                            spacing: 8
                            SegChoiceButton {
                                Layout.fillWidth: true
                                label: "Auto"
                                selected: backend.autoupdate === "auto"
                                onClicked: backend.setAutoupdate("auto")
                            }
                            SegChoiceButton {
                                Layout.fillWidth: true
                                label: "Stage"
                                selected: backend.autoupdate === "stage"
                                onClicked: backend.setAutoupdate("stage")
                            }
                            SegChoiceButton {
                                Layout.fillWidth: true
                                label: "Manual"
                                selected: backend.autoupdate === "manual"
                                onClicked: backend.setAutoupdate("manual")
                            }
                        }

                        Rectangle {
                            Layout.fillWidth: true
                            implicitHeight: 48
                            radius: 14
                            color: win.colElevated
                            border.width: 1
                            border.color: backend.nvidiaEnabled ? win.colBrand : "transparent"

                            MouseArea {
                                anchors.fill: parent
                                cursorShape: Qt.PointingHandCursor
                                onClicked: backend.setNvidia(!backend.nvidiaEnabled)
                            }

                            RowLayout {
                                anchors.fill: parent
                                anchors.leftMargin: 14
                                anchors.rightMargin: 14
                                spacing: 10

                                Text {
                                    Layout.fillWidth: true
                                    text: "NVIDIA 620.85.02 + Omarchy N1X"
                                    font.family: win.fontDial
                                    font.pixelSize: 13
                                    font.weight: Font.DemiBold
                                    color: win.colText
                                    elide: Text.ElideRight
                                }

                                Rectangle {
                                    implicitWidth: 42
                                    implicitHeight: 24
                                    radius: 12
                                    color: backend.nvidiaEnabled ? win.colBrandFill : win.colDivider

                                    Rectangle {
                                        width: 18
                                        height: 18
                                        radius: 9
                                        y: 3
                                        x: backend.nvidiaEnabled ? 21 : 3
                                        color: "#FFFFFF"
                                        Behavior on x { NumberAnimation { duration: 140; easing.type: Easing.OutCubic } }
                                    }
                                }
                            }
                        }

                        Item { Layout.fillHeight: true }

                        ActionButton {
                            Layout.fillWidth: true
                            label: "Check & Update Now"
                            primary: true
                            enabled: !backend.busy
                            onClicked: backend.runUpdate()
                        }

                        ActionButton {
                            Layout.fillWidth: true
                            label: "Open Rollback"
                            primary: false
                            onClicked: backend.setTab("rollback")
                        }
                    }
                }

                // Right Card: Horological Dial Header + Live Telemetry
                Rectangle {
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    Layout.preferredWidth: 1
                    radius: 20
                    color: win.colSurface
                    border.width: 1
                    border.color: win.colRim

                    ColumnLayout {
                        anchors.fill: parent
                        anchors.margins: 18
                        spacing: 10

                        // Obsidian GMT-OS 904L Silver "Pepsi" Horological Dial Plate Banner + HP 4-Slash Emblem
                        Rectangle {
                            id: dialPlate
                            Layout.fillWidth: true
                            implicitHeight: 78
                            radius: 16
                            color: "#0E1013"
                            border.width: 1
                            border.color: win.colSilverRim

                            // 2px Horological "Pepsi" Bi-Color Split Bar along top edge (Cobalt Blue #1D4ED8 | Crimson #C82333)
                            Item {
                                anchors.top: parent.top
                                anchors.topMargin: 1
                                anchors.left: parent.left
                                anchors.leftMargin: 14
                                anchors.right: parent.right
                                anchors.rightMargin: 14
                                height: 2

                                Rectangle {
                                    anchors.left: parent.left
                                    anchors.top: parent.top
                                    anchors.bottom: parent.bottom
                                    width: Math.floor(parent.width / 2)
                                    color: win.colPepsiBlue
                                }
                                Rectangle {
                                    anchors.right: parent.right
                                    anchors.top: parent.top
                                    anchors.bottom: parent.bottom
                                    width: parent.width - Math.floor(parent.width / 2)
                                    color: win.colPepsiRed
                                }
                            }

                            RowLayout {
                                anchors.fill: parent
                                anchors.topMargin: 3
                                anchors.leftMargin: 12
                                anchors.rightMargin: 13
                                spacing: 10

                                Image {
                                    source: backend.medallionUrl
                                    Layout.preferredWidth: 48
                                    Layout.preferredHeight: 48
                                    fillMode: Image.PreserveAspectFit
                                    smooth: true
                                    mipmap: true
                                }

                                ColumnLayout {
                                    Layout.fillWidth: true
                                    spacing: 2
                                    Text {
                                        text: "GMT-OS"
                                        font.family: win.fontSilver
                                        font.pixelSize: 18
                                        font.weight: Font.Bold
                                        font.letterSpacing: 1.5
                                        color: win.colSilverText
                                    }
                                    Text {
                                        text: "SUPERLATIVE OPERATING SYSTEM"
                                        font.family: win.fontDial
                                        font.pixelSize: 10
                                        font.weight: Font.DemiBold
                                        font.letterSpacing: 0.45
                                        color: "#DCE2EC"
                                        elide: Text.ElideRight
                                        Layout.fillWidth: true
                                    }
                                    Text {
                                        text: "OFFICIALLY CERTIFIED · ARM64 N1X"
                                        font.family: win.fontDial
                                        font.pixelSize: 9
                                        font.letterSpacing: 0.55
                                        color: win.colSilverSubtext
                                    }
                                }

                                Image {
                                    visible: backend.slashLogoUrl.length > 0
                                    source: backend.slashLogoUrl
                                    sourceSize: Qt.size(44, 52)
                                    Layout.preferredWidth: 22
                                    Layout.preferredHeight: 26
                                    Layout.alignment: Qt.AlignVCenter
                                    fillMode: Image.PreserveAspectFit
                                    smooth: true
                                }
                            }
                        }

                        TelemetryRow { keyLabel: "Device ID"; valueText: backend.deviceId; mono: true }
                        Rectangle { Layout.fillWidth: true; height: 1; color: win.colDivider }
                        TelemetryRow { keyLabel: "Kernel"; valueText: backend.kernelRelease; mono: true }
                        Rectangle { Layout.fillWidth: true; height: 1; color: win.colDivider }
                        TelemetryRow { keyLabel: "NVIDIA Driver"; valueText: backend.nvidiaDisplay; mono: true }
                        Rectangle { Layout.fillWidth: true; height: 1; color: win.colDivider }
                        TelemetryRow { keyLabel: "Auto-Update"; valueText: backend.autoupdateLabel; mono: false }
                        Rectangle { Layout.fillWidth: true; height: 1; color: win.colDivider }
                        TelemetryRow { keyLabel: "Unified Memory"; valueText: "NVreg_EnableSystemMemoryPools=0"; mono: true }
                        Rectangle { Layout.fillWidth: true; height: 1; color: win.colDivider }
                        TelemetryRow { keyLabel: "Active Commit"; valueText: backend.activeCommit; mono: true }

                        Item { Layout.fillHeight: true }
                    }
                }
            }

            // ---------------- VIEW 2: ROLLBACK GUI ----------------
            Rectangle {
                Layout.fillWidth: true
                Layout.fillHeight: true
                visible: backend.tab === "rollback"
                radius: 20
                color: win.colSurface
                border.width: 1
                border.color: win.colRim

                ColumnLayout {
                    anchors.fill: parent
                    anchors.margins: 18
                    spacing: 10

                    RowLayout {
                        Layout.fillWidth: true
                        Text {
                            text: "Home Manager Generations"
                            font.family: win.fontDial
                            font.pixelSize: 15
                            font.weight: Font.DemiBold
                            color: win.colText
                        }
                        Item { Layout.fillWidth: true }
                        Text {
                            text: backend.generationCountText
                            font.family: win.fontDial
                            font.pixelSize: 12
                            color: win.colSubtext
                        }
                    }

                    Rectangle {
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        radius: 14
                        color: win.colCanvas
                        border.width: 1
                        border.color: win.colDivider
                        clip: true

                        ListView {
                            id: genList
                            anchors.fill: parent
                            anchors.margins: 8
                            spacing: 6
                            clip: true
                            model: backend.generations

                            delegate: Rectangle {
                                id: genRow
                                required property var modelData
                                width: genList.width
                                height: 56
                                radius: 12
                                readonly property bool isSelected: backend.selectedGenPath === modelData.storePath
                                color: isSelected ? win.colAccentSoft : win.colSurface
                                border.width: isSelected ? 2 : 1
                                border.color: isSelected ? win.colBrand : win.colDivider

                                MouseArea {
                                    anchors.fill: parent
                                    cursorShape: Qt.PointingHandCursor
                                    onClicked: backend.selectGeneration(genRow.modelData.storePath)
                                }

                                RowLayout {
                                    anchors.fill: parent
                                    anchors.leftMargin: 14
                                    anchors.rightMargin: 14
                                    spacing: 12

                                    ColumnLayout {
                                        Layout.fillWidth: true
                                        spacing: 2
                                        Text {
                                            text: "Generation #" + genRow.modelData.number + (genRow.modelData.isCurrent ? "  ·  Current" : "")
                                            font.family: win.fontDial
                                            font.pixelSize: 13
                                            font.weight: Font.DemiBold
                                            color: genRow.isSelected ? win.colBrand : win.colText
                                            elide: Text.ElideRight
                                            Layout.fillWidth: true
                                        }
                                        Text {
                                            text: genRow.modelData.summary + "  ·  " + genRow.modelData.storePath
                                            font.family: win.fontMono
                                            font.pixelSize: 11
                                            color: win.colSubtext
                                            elide: Text.ElideMiddle
                                            Layout.fillWidth: true
                                        }
                                    }

                                    Text {
                                        text: genRow.modelData.createdUtc
                                        font.family: win.fontDial
                                        font.pixelSize: 12
                                        color: win.colSubtext
                                    }
                                }
                            }
                        }

                        Text {
                            anchors.centerIn: parent
                            visible: genList.count === 0
                            text: "No Home Manager generations recorded yet"
                            font.family: win.fontDial
                            font.pixelSize: 13
                            color: win.colSubtext
                        }
                    }

                    Text {
                        visible: backend.nvidiaBackupText.length > 0
                        text: backend.nvidiaBackupText
                        font.family: win.fontMono
                        font.pixelSize: 11
                        color: win.colSubtext
                        elide: Text.ElideMiddle
                        Layout.fillWidth: true
                    }

                    Rectangle {
                        Layout.fillWidth: true
                        implicitHeight: 74
                        radius: 12
                        color: win.colElevated
                        border.width: 1
                        border.color: win.colDivider
                        clip: true

                        ScrollView {
                            anchors.fill: parent
                            anchors.margins: 8
                            TextArea {
                                readOnly: true
                                text: backend.logText
                                font.family: win.fontMono
                                font.pixelSize: 11
                                color: win.colText
                                wrapMode: TextEdit.Wrap
                                background: null
                            }
                        }
                    }

                    RowLayout {
                        Layout.fillWidth: true
                        spacing: 10

                        ActionButton {
                            implicitWidth: 116
                            label: "Refresh"
                            primary: false
                            enabled: !backend.busy
                            onClicked: backend.refreshGenerations()
                        }

                        ActionButton {
                            Layout.fillWidth: true
                            label: backend.busy ? "Restoring Generation…" : "Restore Selected Generation"
                            primary: true
                            enabled: backend.canRestore && !backend.busy
                            onClicked: backend.restoreSelected()
                        }
                    }
                }
            }
        }
    }

    component NavPillButton: Rectangle {
        id: pill
        required property string label
        property bool active: false
        signal clicked()
        implicitHeight: 34
        implicitWidth: pillText.implicitWidth + 26
        radius: 15
        color: pill.active ? win.colAccentSoft : (pillMouse.containsMouse ? win.colElevatedHover : win.colElevated)
        border.width: 1
        border.color: pill.active ? win.colBrand : "transparent"

        Text {
            id: pillText
            anchors.centerIn: parent
            text: pill.label
            font.family: win.fontDial
            font.pixelSize: 13
            font.weight: pill.active ? 700 : 600
            color: pill.active ? win.colBrand : win.colText
        }

        MouseArea {
            id: pillMouse
            anchors.fill: parent
            hoverEnabled: true
            cursorShape: Qt.PointingHandCursor
            onClicked: pill.clicked()
        }
    }

    component SegChoiceButton: Rectangle {
        id: seg
        required property string label
        required property bool selected
        signal clicked()
        implicitHeight: 38
        radius: 13
        color: seg.selected ? win.colAccentSoft : (segMouse.containsMouse ? win.colElevatedHover : win.colElevated)
        border.width: 1
        border.color: seg.selected ? win.colBrand : "transparent"

        Text {
            anchors.centerIn: parent
            text: seg.label
            font.family: win.fontDial
            font.pixelSize: 13
            font.weight: seg.selected ? 700 : 600
            color: seg.selected ? win.colBrand : win.colSubtext
        }

        MouseArea {
            id: segMouse
            anchors.fill: parent
            hoverEnabled: true
            cursorShape: Qt.PointingHandCursor
            onClicked: seg.clicked()
        }
    }

    component ActionButton: Rectangle {
        id: act
        required property string label
        property bool primary: false
        signal clicked()
        implicitHeight: primary ? 44 : 40
        radius: 14
        opacity: enabled ? 1.0 : 0.45
        color: act.primary
            ? (actMouse.containsMouse && enabled ? win.colBrand : win.colBrandFill)
            : (actMouse.containsMouse && enabled ? win.colElevatedHover : win.colElevated)
        border.width: 1
        border.color: act.primary ? win.colBrand : win.colRim

        Text {
            anchors.centerIn: parent
            text: act.label
            font.family: win.fontDial
            font.pixelSize: act.primary ? 14 : 13
            font.weight: act.primary ? 700 : 600
            color: act.primary ? "#FFFFFF" : win.colText
        }

        MouseArea {
            id: actMouse
            anchors.fill: parent
            hoverEnabled: true
            enabled: act.enabled
            cursorShape: Qt.PointingHandCursor
            onClicked: act.clicked()
        }
    }

    component TelemetryRow: RowLayout {
        id: trow
        required property string keyLabel
        required property string valueText
        property bool mono: false
        Layout.fillWidth: true
        spacing: 10

        Text {
            text: trow.keyLabel
            font.family: win.fontDial
            font.pixelSize: 13
            color: win.colSubtext
        }
        Text {
            text: trow.valueText
            font.family: trow.mono ? win.fontMono : win.fontDial
            font.pixelSize: trow.mono ? 11 : 13
            font.weight: Font.DemiBold
            color: win.colText
            horizontalAlignment: Text.AlignRight
            elide: Text.ElideMiddle
            Layout.fillWidth: true
        }
    }
}
