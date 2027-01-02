import QtQuick
import qs.Common
import qs.Widgets
import qs.Modules.Plugins

PluginComponent {
    id: root
    ccWidgetIcon: "system_update_alt"
    ccWidgetPrimaryText: "GMT-OS Updates"
    ccWidgetSecondaryText: statusPanel.stateSummary
    ccWidgetIsActive: (statusPanel.state.autoupdate || "auto") === "auto"
    ccWidgetIsToggle: false
    ccDetailHeight: 430
    onCcWidgetExpanded: statusPanel.refresh()

    QuickshellUpdaterPanel {
        id: statusPanel
        visible: false
        width: 440
        height: 430
    }

    ccDetailContent: Component {
        QuickshellUpdaterPanel {
            compact: true
            palette.window: Theme.surface
            palette.base: Theme.surfaceContainer
            palette.windowText: Theme.surfaceText
            palette.text: Theme.surfaceText
            palette.buttonText: Theme.surfaceText
            palette.button: Theme.surfaceContainer
            palette.highlight: Theme.primary
        }
    }

    horizontalBarPill: Component { DankIcon { name: "system_update_alt"; anchors.centerIn: parent } }
    verticalBarPill: Component { DankIcon { name: "system_update_alt"; anchors.centerIn: parent } }
    popoutWidth: 500
    popoutHeight: 560
    popoutContent: Component {
        PopoutComponent {
            QuickshellUpdaterPanel {
                width: parent.width
                height: 520
                compact: false
                palette.window: Theme.surface
                palette.windowText: Theme.surfaceText
                palette.text: Theme.surfaceText
                palette.buttonText: Theme.surfaceText
                palette.button: Theme.surfaceContainer
            }
        }
    }
}
