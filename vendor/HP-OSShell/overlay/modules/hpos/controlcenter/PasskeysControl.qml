pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Layouts
import Quickshell
import Quickshell.Io
import qs.modules.common.widgets
import qs.modules.iris.components
import qs.modules.iris.pieces
import qs.modules.iris.style
import qs.modules.hpos.design

ColumnLayout {
    id: root
    property bool expanded: false
    signal detailsRequested()
    property var state: ({})
    property string errorText: ""
    property string statusNote: ""

    readonly property bool escaped: Boolean(state.escape && state.escape.escaped)
    readonly property int enabledRules: Number((state.allowlist && state.allowlist.enabledCount) || 0)
    readonly property int totalRules: Number((state.allowlist && state.allowlist.ruleCount) || 0)
    readonly property bool tpmEnrolled: Boolean(state.tpmWallet && state.tpmWallet.enrolled)
    readonly property bool ksecretdUnlocked: Boolean(state.vault && state.vault.ksecretdUnlocked)
    readonly property int chromeLoginCount: Number((state.vault && state.vault.chromeLoginCount) || 0)
    readonly property int passlessKeyCount: Number((state.passless && state.passless.totalCredentials) || 0)
    readonly property bool passlessReady: Boolean(state.passless && state.passless.virtualKeyPresent)

    readonly property string detail: escaped
        ? HposTokens.tr("Escape Valve active — auto-auth paused", "应急阀门已启用 — 自动认证已暂停")
        : totalRules > 0
            ? (enabledRules + "/" + totalRules + HposTokens.tr(" trusted sites · TPM No PCR 7", " 个信任站点 · TPM 无 PCR 7"))
            : HposTokens.tr("Passkeys & Vault ready", "通行密钥与密钥库就绪")

    function refresh() {
        if (!statusProc.running) statusProc.running = true
    }

    function toggleEscape() {
        if (actionProc.running) return
        root.errorText = ""
        root.statusNote = root.escaped
            ? HposTokens.tr("Re-enabling auto-auth…", "正在重新启用自动认证…")
            : HposTokens.tr("Activating Escape Valve…", "正在启用应急阀门…")
        actionProc.command = ["hp-os-auth-escape", root.escaped ? "enable" : "disable"]
        actionProc.running = true
    }

    function unlockWallet() {
        if (actionProc.running) return
        root.errorText = ""
        root.statusNote = HposTokens.tr("Checking TPM 2.0 wallet unlock…", "正在检查 TPM 2.0 钱包解锁…")
        actionProc.command = ["hp-os-auth", "unlock-wallet"]
        actionProc.running = true
    }

    function openCenter() {
        IrisPieces.openPasskeysCenter()
    }

    Component.onCompleted: refresh()
    Timer { interval: 10000; repeat: true; running: root.visible; onTriggered: root.refresh() }

    Process {
        id: statusProc
        command: ["hp-os-auth", "status", "--json"]
        stdout: StdioCollector {
            onStreamFinished: {
                try {
                    root.state = JSON.parse(text)
                    root.errorText = ""
                } catch (e) {
                    root.errorText = HposTokens.tr("hp-os-auth status unavailable", "无法读取 hp-os-auth 状态")
                }
            }
        }
    }

    Process {
        id: actionProc
        stderr: StdioCollector { onStreamFinished: if (text.trim()) root.errorText = text.trim() }
        onExited: root.refresh()
    }

    spacing: 8 * IrisStyle.density

    IrisButton {
        Layout.fillWidth: true
        implicitHeight: 66 * IrisStyle.density
        buttonRadius: 16 * IrisStyle.density
        colBackground: IrisStyle.fillQuiet
        colBackgroundHover: IrisStyle.fillHover
        Accessible.name: "Passkeys & Vault: " + root.detail
        onClicked: root.detailsRequested()
        RowLayout {
            anchors.fill: parent
            anchors.margins: 10 * IrisStyle.density
            spacing: 10 * IrisStyle.density
            IrisIconButton {
                implicitWidth: 42 * IrisStyle.density
                implicitHeight: 42 * IrisStyle.density
                buttonRadius: height / 2
                materialIcon: root.escaped ? "gpp_bad" : "verified_user"
                colBackground: root.escaped ? IrisStyle.danger : IrisStyle.accent
                foreground: IrisStyle.inkOnAccent
                enabled: !actionProc.running
                Accessible.name: HposTokens.tr("Toggle HP-OS Passkeys Escape Valve", "切换 HP-OS 通行密钥应急阀门")
                Accessible.checkable: true
                Accessible.checked: !root.escaped
                onClicked: root.toggleEscape()
            }
            ColumnLayout {
                Layout.fillWidth: true
                spacing: 2 * IrisStyle.density
                IrisText { text: HposTokens.tr("Passkeys & Vault", "通行密钥与密钥库"); font.pixelSize: IrisStyle.typeLabel }
                IrisText {
                    Layout.fillWidth: true
                    text: root.detail
                    color: root.escaped ? IrisStyle.danger : IrisStyle.subtext
                    font.pixelSize: IrisStyle.typeCaption
                    elide: Text.ElideRight
                }
            }
            MaterialSymbol {
                text: root.expanded ? "expand_less" : "chevron_right"
                iconSize: 22 * IrisStyle.density
                color: IrisStyle.subtext
            }
        }
    }

    ColumnLayout {
        Layout.fillWidth: true
        visible: root.expanded
        spacing: 6 * IrisStyle.density

        IrisText {
            Layout.fillWidth: true
            wrapMode: Text.WordWrap
            color: IrisStyle.subtext
            font.pixelSize: IrisStyle.typeCaption
            text: "TPM 2.0: " + (root.tpmEnrolled ? "SEALED" : "NOT ENROLLED")
                + " · Chrome: " + root.chromeLoginCount + " (" + (root.ksecretdUnlocked ? "OPEN" : "LOCKED") + ")"
                + (root.state.passless ? (" · Passless: " + root.passlessKeyCount + (root.passlessReady ? " (UHID)" : "")) : "")
        }

        IrisText {
            Layout.fillWidth: true
            visible: !!root.statusNote && !root.errorText
            text: root.statusNote
            wrapMode: Text.WordWrap
            color: IrisStyle.subtext
            font.pixelSize: IrisStyle.typeCaption
        }

        IrisText {
            Layout.fillWidth: true
            visible: !!root.errorText
            text: root.errorText
            wrapMode: Text.WordWrap
            color: IrisStyle.danger
            font.pixelSize: IrisStyle.typeCaption
        }

        IrisButton {
            Layout.fillWidth: true
            text: HposTokens.tr("Open Passkeys & Vault Center", "打开通行密钥与密钥库中心")
            onClicked: root.openCenter()
        }

        IrisButton {
            Layout.fillWidth: true
            text: HposTokens.tr("Unlock KWallet via TPM 2.0", "通过 TPM 2.0 解锁 KWallet")
            enabled: !actionProc.running
            onClicked: root.unlockWallet()
        }

        IrisButton {
            Layout.fillWidth: true
            text: root.escaped
                ? HposTokens.tr("Re-Enable Auto-Auth", "重新启用自动认证")
                : HposTokens.tr("Emergency Pause (Escape Valve)", "紧急暂停（应急阀门）")
            enabled: !actionProc.running
            onClicked: root.toggleEscape()
        }
    }
}
