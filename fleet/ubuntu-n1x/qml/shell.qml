import QtQuick
import Quickshell

FloatingWindow {
    title: "GMT-OS N1X Updates"
    implicitWidth: 520
    implicitHeight: 540
    QuickshellUpdaterPanel {
        anchors.fill: parent
        compact: false
    }
}
