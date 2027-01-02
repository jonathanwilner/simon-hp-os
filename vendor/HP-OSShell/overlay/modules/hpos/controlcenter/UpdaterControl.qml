pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Layouts
import Quickshell
import qs.modules.common.functions
import qs.modules.common.widgets
import qs.modules.iris.components
import qs.modules.iris.style
import qs.modules.hpos.design

// Native HP-OS Control Center entry for GMT-OS / HP-OS N1X Updates & Home Manager Rollback.
ColumnLayout {
    id: root
    property bool expanded: false
    property string initialTab: "updater"
    signal detailsRequested()
    readonly property var panel: details.item
    readonly property string stateText: details.status === Loader.Error
        ? HposTokens.tr("Open standalone updater", "打开独立更新器")
        : panel?.busy ? HposTokens.tr("Working…", "正在处理…")
        : (panel?.stateSummary || HposTokens.tr("Updates & generation rollback", "系统更新与版本回滚"))
    function refresh() { if (panel && !panel.busy) panel.refresh(); }
    spacing: 8 * IrisStyle.density
    IrisButton {
        id: card
        Layout.fillWidth: true
        implicitHeight: 66 * IrisStyle.density
        buttonRadius: 16 * IrisStyle.density
        colBackground: IrisStyle.fillQuiet
        colBackgroundHover: IrisStyle.fillHover
        activeFocusOnTab: true
        Accessible.name: "GMT-OS Updates: " + root.stateText
        onClicked: root.detailsRequested()
        RowLayout {
            anchors.fill: parent
            anchors.margins: 10 * IrisStyle.density
            spacing: 10 * IrisStyle.density
            IrisIconButton {
                implicitWidth: 42 * IrisStyle.density
                implicitHeight: 42 * IrisStyle.density
                buttonRadius: height / 2
                materialIcon: "system_update_alt"
                colBackground: root.expanded ? IrisStyle.accent : IrisStyle.fill
                colBackgroundHover: root.expanded ? IrisStyle.accent : IrisStyle.fillHover
                foreground: root.expanded ? IrisStyle.inkOnAccent : IrisStyle.text
                Accessible.name: HposTokens.tr("Open GMT-OS Updates", "打开 GMT-OS 更新")
                onClicked: root.detailsRequested()
            }
            ColumnLayout {
                Layout.fillWidth: true
                spacing: 2 * IrisStyle.density
                IrisText { text: HposTokens.tr("GMT-OS Updates", "GMT-OS 系统更新"); font.pixelSize: IrisStyle.typeLabel; color: IrisStyle.text }
                IrisText { Layout.fillWidth: true; text: root.stateText; font.pixelSize: IrisStyle.typeCaption; color: IrisStyle.subtext; elide: Text.ElideRight }
            }
            MaterialSymbol { text: root.expanded ? "expand_less" : "chevron_right"; iconSize: 22 * IrisStyle.density; color: IrisStyle.subtext }
        }
    }
    Loader {
        id: details
        Layout.fillWidth: true
        Layout.preferredHeight: visible ? 430 * IrisStyle.density : 0
        visible: root.expanded
        source: "file://" + (Quickshell.env("XDG_CONFIG_HOME") || Quickshell.env("HOME") + "/.config") + "/hp-os/updater/QuickshellUpdaterPanel.qml"
        onLoaded: {
            item.compact = true
            item.initialTab = root.initialTab
        }
    }
    Binding { target: details.item; property: "initialTab"; value: root.initialTab; when: !!details.item }
    Binding { target: details.item; property: "errorColor"; value: IrisStyle.danger; when: !!details.item }
    Binding { target: details.item; property: "palette.window"; value: IrisStyle.fill; when: !!details.item }
    Binding { target: details.item; property: "palette.base"; value: IrisStyle.fillQuiet; when: !!details.item }
    Binding { target: details.item; property: "palette.text"; value: IrisStyle.text; when: !!details.item }
    Binding { target: details.item; property: "palette.windowText"; value: IrisStyle.text; when: !!details.item }
    Binding { target: details.item; property: "palette.button"; value: IrisStyle.fillQuiet; when: !!details.item }
    Binding { target: details.item; property: "palette.buttonText"; value: IrisStyle.text; when: !!details.item }
    Binding { target: details.item; property: "palette.highlight"; value: IrisStyle.accent; when: !!details.item }
    Binding { target: details.item; property: "palette.highlightedText"; value: IrisStyle.inkOnAccent; when: !!details.item }
    IrisButton {
        Layout.fillWidth: true
        visible: root.expanded && details.status === Loader.Error
        text: HposTokens.tr("Launch GMT-OS Updater", "启动 GMT-OS 更新器")
        onClicked: ShellExec.execDetachedArgs(["hp-os-n1x-updater", "--standalone"])
    }
}
