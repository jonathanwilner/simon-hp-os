import QtQuick
import qs.Common

// DankMaterialShell Settings -> Plugins -> GMT-OS Updates embedded settings panel.
FocusScope {
    id: root
    property var pluginService: null
    implicitHeight: 500
    height: implicitHeight

    QuickshellUpdaterPanel {
        id: settingsPanel
        anchors.fill: parent
        compact: false
        palette.window: Theme.surface
        palette.base: Theme.surfaceContainer
        palette.windowText: Theme.surfaceText
        palette.text: Theme.surfaceText
        palette.buttonText: Theme.surfaceText
        palette.button: Theme.surfaceContainer
        palette.highlight: Theme.primary
    }
}
