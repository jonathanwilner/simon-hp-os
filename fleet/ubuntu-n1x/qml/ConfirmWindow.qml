import QtQuick
import QtQuick.Layouts
import QtQuick.Window

Window {
    id: win
    width: 468
    height: 288
    visible: true
    color: "transparent"
    title: "Confirm GMT-OS Update"
    flags: Qt.FramelessWindowHint | Qt.Window

    readonly property bool isDark: confirmBackend.theme === "dark"
    readonly property color colCanvas: isDark ? "#18181A" : "#F1F3F5"
    readonly property color colSurface: isDark ? "#202224" : "#FFFFFF"
    readonly property color colElevated: isDark ? "#2C2F33" : "#E8EDF3"
    readonly property color colRim: isDark ? "#26FFFFFF" : "#260A59F7"
    readonly property color colBrand: isDark ? "#5291FF" : "#0A59F7"
    readonly property color colBrandFill: isDark ? "#317AF7" : "#0A59F7"
    readonly property color colText: isDark ? "#ECEFF4" : "#182431"
    readonly property color colSubtext: isDark ? "#AFB8C6" : "#5B6573"
    readonly property color colDivider: isDark ? "#1AFFFFFF" : "#17000000"

    Rectangle {
        anchors.fill: parent
        radius: 22
        color: win.colCanvas
        border.width: 1
        border.color: "#58CFD8E6"

        MouseArea {
            anchors.fill: parent
            onPressed: win.startSystemMove()
        }

        Rectangle {
            anchors.fill: parent
            anchors.margins: 14
            radius: 18
            color: win.colSurface
            border.width: 1
            border.color: win.colRim

            ColumnLayout {
                anchors.fill: parent
                anchors.margins: 18
                spacing: 12

                // Obsidian 904L Silver "Pepsi" Header Bar + HP 4-Slash Emblem
                Rectangle {
                    Layout.fillWidth: true
                    implicitHeight: 46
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
                        anchors.rightMargin: 12
                        spacing: 9
                        Image {
                            source: confirmBackend.medallionUrl
                            Layout.preferredWidth: 24
                            Layout.preferredHeight: 24
                            fillMode: Image.PreserveAspectFit
                            smooth: true
                        }
                        Text {
                            text: "GMT-OS"
                            font.family: confirmBackend.silverFontFamily
                            font.pixelSize: 15
                            font.weight: Font.Bold
                            font.letterSpacing: 1.2
                            color: "#E8EEF7"
                        }
                        Text {
                            text: "Confirm Update"
                            font.family: confirmBackend.dialFontFamily
                            font.pixelSize: 13
                            font.weight: Font.DemiBold
                            color: "#9AA6B8"
                        }
                        Item { Layout.fillWidth: true }
                        Image {
                            visible: confirmBackend.slashLogoUrl.length > 0
                            source: confirmBackend.slashLogoUrl
                            sourceSize: Qt.size(44, 52)
                            Layout.preferredWidth: 22
                            Layout.preferredHeight: 26
                            fillMode: Image.PreserveAspectFit
                            smooth: true
                        }
                    }
                }

                RowLayout {
                    Layout.fillWidth: true
                    Text { text: "Target"; font.family: confirmBackend.dialFontFamily; font.pixelSize: 13; color: win.colSubtext }
                    Item { Layout.fillWidth: true }
                    Text { text: confirmBackend.targetText; font.family: confirmBackend.dialFontFamily; font.pixelSize: 13; font.weight: Font.DemiBold; color: win.colText }
                }
                Rectangle { Layout.fillWidth: true; height: 1; color: win.colDivider }
                RowLayout {
                    Layout.fillWidth: true
                    Text { text: "NVIDIA Driver"; font.family: confirmBackend.dialFontFamily; font.pixelSize: 13; color: win.colSubtext }
                    Item { Layout.fillWidth: true }
                    Text { text: confirmBackend.nvidiaText; font.family: confirmBackend.dialFontFamily; font.pixelSize: 13; font.weight: Font.DemiBold; color: win.colText }
                }
                Rectangle { Layout.fillWidth: true; height: 1; color: win.colDivider }
                RowLayout {
                    Layout.fillWidth: true
                    Text { text: "Action"; font.family: confirmBackend.dialFontFamily; font.pixelSize: 13; color: win.colSubtext }
                    Item { Layout.fillWidth: true }
                    Text { text: confirmBackend.actionText; font.family: confirmBackend.dialFontFamily; font.pixelSize: 13; font.weight: Font.DemiBold; color: win.colText }
                }

                Item { Layout.fillHeight: true }

                RowLayout {
                    Layout.fillWidth: true
                    spacing: 10
                    Rectangle {
                        Layout.fillWidth: true
                        implicitHeight: 40
                        radius: 13
                        color: win.colElevated
                        border.width: 1
                        border.color: win.colRim
                        Text {
                            anchors.centerIn: parent
                            text: "Cancel"
                            font.family: confirmBackend.dialFontFamily
                            font.pixelSize: 13
                            font.weight: Font.DemiBold
                            color: win.colText
                        }
                        MouseArea {
                            anchors.fill: parent
                            cursorShape: Qt.PointingHandCursor
                            onClicked: confirmBackend.cancel()
                        }
                    }
                    Rectangle {
                        Layout.fillWidth: true
                        implicitHeight: 40
                        radius: 13
                        color: win.colBrandFill
                        border.width: 1
                        border.color: win.colBrand
                        Text {
                            anchors.centerIn: parent
                            text: "Run Update"
                            font.family: confirmBackend.dialFontFamily
                            font.pixelSize: 13
                            font.weight: Font.Bold
                            color: "#FFFFFF"
                        }
                        MouseArea {
                            anchors.fill: parent
                            cursorShape: Qt.PointingHandCursor
                            onClicked: confirmBackend.accept()
                        }
                    }
                }
            }
        }
    }
}
