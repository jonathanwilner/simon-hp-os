pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Layouts
import Quickshell.Io
import qs.services
import qs.modules.common.widgets
import qs.modules.iris.components
import qs.modules.iris.style
import qs.modules.hpos.design

ColumnLayout {
    id: root
    readonly property real d: IrisStyle.density
    spacing: 8 * root.d

    // Cloudflare WARP state
    property bool warpChecked: false
    property bool warpAvailable: false
    property bool warpGuiAvailable: false
    property string warpStatus: "Disconnected"
    property bool warpBusy: false
    property string warpError: ""
    readonly property bool warpConnected: root.warpStatus === "Connected"
    readonly property bool warpConnecting: root.warpStatus === "Connecting"

    // Fleet Proxy (GFW / Hysteria2 / Reality) state
    property bool proxyChecked: false
    property bool proxyAvailable: false
    property var proxyState: ({})
    property string lastProfile: "hysteria-us-direct"
    property bool proxyBusy: false
    property string proxyError: ""
    readonly property bool proxyActive: Boolean(root.proxyState?.active)
    readonly property var proxyProfiles: Array.isArray(root.proxyState?.profiles) ? root.proxyState.profiles : []
    readonly property var routingModes: Array.isArray(root.proxyState?.routingModes) ? root.proxyState.routingModes : []

    function refreshAll(): void {
        Vpn.refresh()
        if (!warpProbe.running) warpProbe.running = true
        if (!proxyProbe.running) proxyProbe.running = true
    }

    function runWarp(args: var): void {
        if (warpAction.running) return
        root.warpError = ""
        root.warpBusy = true
        warpAction.command = ["warp-cli", "--accept-tos"].concat(args)
        warpAction.running = true
    }

    function runProxy(args: var): void {
        if (proxyAction.running) return
        root.proxyError = ""
        root.proxyBusy = true
        const helper = "helper=$(command -v fleet-proxy-control || echo /usr/local/bin/fleet-proxy-control); exec sudo -n \"$helper\" \"$@\""
        proxyAction.command = ["sh", "-c", helper, "_"].concat(args)
        proxyAction.running = true
    }

    Component.onCompleted: refreshAll()
    Timer {
        interval: 8000
        repeat: true
        running: root.visible
        onTriggered: root.refreshAll()
    }

    Process {
        id: warpProbe
        command: ["sh", "-c", "if ! command -v warp-cli >/dev/null 2>&1; then echo __MISSING__; exit 0; fi; command -v warp-gui >/dev/null 2>&1 && echo __HAS_GUI__; warp-cli --accept-tos status 2>&1 || true"]
        stdout: StdioCollector {
            onStreamFinished: {
                root.warpChecked = true
                const out = text.trim()
                if (out.includes("__MISSING__")) {
                    root.warpAvailable = false
                    return
                }
                root.warpAvailable = true
                root.warpGuiAvailable = out.includes("__HAS_GUI__")
                if (out.includes("Status update: Connected")) root.warpStatus = "Connected"
                else if (out.includes("Status update: Connecting")) root.warpStatus = "Connecting"
                else if (out.includes("Unable")) root.warpStatus = "Unable"
                else root.warpStatus = "Disconnected"
            }
        }
    }

    Process {
        id: warpAction
        stderr: StdioCollector { onStreamFinished: if (text.trim()) root.warpError = text.trim() }
        onExited: {
            root.warpBusy = false
            warpProbe.running = true
        }
    }

    Process { id: warpGuiLaunch; command: ["warp-gui"] }

    Process {
        id: proxyProbe
        command: ["sh", "-c", "helper=$(command -v fleet-proxy-control || ([ -x /usr/local/bin/fleet-proxy-control ] && echo /usr/local/bin/fleet-proxy-control) || true); if [ -z \"$helper\" ]; then echo __MISSING__; exit 0; fi; sudo -n \"$helper\" widget-json"]
        stdout: StdioCollector {
            onStreamFinished: {
                root.proxyChecked = true
                const out = text.trim()
                if (!out || out.includes("__MISSING__")) {
                    root.proxyAvailable = false
                    return
                }
                try {
                    const parsed = JSON.parse(out)
                    root.proxyAvailable = true
                    root.proxyState = parsed
                    if (parsed.current) root.lastProfile = String(parsed.current)
                    root.proxyError = ""
                } catch (e) {
                    root.proxyAvailable = true
                    root.proxyError = HposTokens.tr("Could not read GFW / Reality status", "无法读取 GFW / Reality 状态")
                }
            }
        }
        stderr: StdioCollector {
            onStreamFinished: {
                if (text.trim() && root.proxyAvailable) root.proxyError = text.trim()
            }
        }
    }

    Process {
        id: proxyAction
        stderr: StdioCollector { onStreamFinished: if (text.trim()) root.proxyError = text.trim() }
        onExited: (code) => {
            root.proxyBusy = false
            if (code !== 0 && !root.proxyError)
                root.proxyError = HposTokens.tr("Routing change failed (exit %1)", "路由切换失败（退出码 %1）").arg(code)
            proxyProbe.running = true
        }
    }

    // --- 1. Tailscale VPN ---
    Rectangle {
        Layout.fillWidth: true
        visible: Vpn.tailscaleInstalled
        implicitHeight: tsCol.implicitHeight + 20 * root.d
        radius: 16 * root.d
        color: IrisStyle.fillQuiet
        ColumnLayout {
            id: tsCol
            anchors.fill: parent
            anchors.margins: 10 * root.d
            spacing: 8 * root.d
            RowLayout {
                Layout.fillWidth: true
                spacing: 10 * root.d
                IrisIconButton {
                    implicitWidth: 40 * root.d
                    implicitHeight: 40 * root.d
                    buttonRadius: height / 2
                    materialIcon: "vpn_lock"
                    colBackground: Vpn.tailscaleUp ? IrisStyle.accent : IrisStyle.fill
                    foreground: Vpn.tailscaleUp ? IrisStyle.inkOnAccent : IrisStyle.text
                    enabled: !Vpn.busy
                    Accessible.name: HposTokens.tr("Toggle Tailscale", "切换 Tailscale")
                    Accessible.checkable: true
                    Accessible.checked: Vpn.tailscaleUp
                    onClicked: Vpn.toggleTailscale()
                }
                ColumnLayout {
                    Layout.fillWidth: true
                    spacing: 2 * root.d
                    IrisText { text: "Tailscale"; font.pixelSize: IrisStyle.typeLabel }
                    IrisText {
                        Layout.fillWidth: true
                        elide: Text.ElideRight
                        font.pixelSize: IrisStyle.typeCaption
                        color: IrisStyle.subtext
                        text: {
                            if (Vpn.tailscaleState === "NeedsLogin") return HposTokens.tr("Sign in required", "需要登录")
                            if (!Vpn.tailscaleUp) return HposTokens.tr("Disconnected", "已断开")
                            const parts = [Vpn.tailscaleAddress || HposTokens.tr("Connected", "已连接")]
                            if (Vpn.tailscaleExitName) parts.push(HposTokens.tr("Exit: %1", "出口：%1").arg(Vpn.tailscaleExitName))
                            return parts.join(" · ")
                        }
                    }
                }
                IrisButton {
                    visible: Vpn.tailscaleState === "NeedsLogin"
                    text: HposTokens.tr("Sign in", "登录")
                    implicitHeight: 34 * root.d
                    enabled: !Vpn.busy
                    onClicked: Vpn.signInTailscale()
                }
            }
        }
    }

    // --- 2. Cloudflare WARP ---
    Rectangle {
        Layout.fillWidth: true
        visible: root.warpAvailable
        implicitHeight: warpCol.implicitHeight + 20 * root.d
        radius: 16 * root.d
        color: IrisStyle.fillQuiet
        ColumnLayout {
            id: warpCol
            anchors.fill: parent
            anchors.margins: 10 * root.d
            spacing: 6 * root.d
            RowLayout {
                Layout.fillWidth: true
                spacing: 10 * root.d
                IrisIconButton {
                    implicitWidth: 40 * root.d
                    implicitHeight: 40 * root.d
                    buttonRadius: height / 2
                    materialIcon: root.warpConnected ? "cloud_done" : "cloud_off"
                    colBackground: root.warpConnected ? IrisStyle.accent : IrisStyle.fill
                    foreground: root.warpConnected ? IrisStyle.inkOnAccent : IrisStyle.text
                    enabled: !root.warpBusy
                    Accessible.name: HposTokens.tr("Toggle Cloudflare WARP", "切换 Cloudflare WARP")
                    Accessible.checkable: true
                    Accessible.checked: root.warpConnected
                    onClicked: root.runWarp([root.warpConnected || root.warpConnecting ? "disconnect" : "connect"])
                }
                ColumnLayout {
                    Layout.fillWidth: true
                    spacing: 2 * root.d
                    IrisText { text: "Cloudflare WARP"; font.pixelSize: IrisStyle.typeLabel }
                    IrisText {
                        Layout.fillWidth: true
                        elide: Text.ElideRight
                        font.pixelSize: IrisStyle.typeCaption
                        color: root.warpStatus === "Unable" ? IrisStyle.danger : IrisStyle.subtext
                        text: root.warpBusy ? HposTokens.tr("Updating…", "正在更新…")
                            : root.warpConnected ? HposTokens.tr("Connected (Zero Trust)", "已连接（Zero Trust）")
                            : root.warpConnecting ? HposTokens.tr("Connecting…", "正在连接…")
                            : root.warpStatus === "Unable" ? HposTokens.tr("Unable to connect", "无法连接")
                            : HposTokens.tr("Disconnected", "已断开")
                    }
                }
                IrisButton {
                    visible: root.warpGuiAvailable
                    text: HposTokens.tr("Open", "打开")
                    implicitHeight: 34 * root.d
                    onClicked: if (!warpGuiLaunch.running) warpGuiLaunch.running = true
                }
            }
            IrisText {
                Layout.fillWidth: true
                visible: root.warpError.length > 0
                text: root.warpError
                color: IrisStyle.danger
                font.pixelSize: IrisStyle.typeCaption
                wrapMode: Text.WordWrap
            }
        }
    }

    // --- 3. Fleet Proxy (GFW / Hysteria2 / Reality Routing) ---
    Rectangle {
        Layout.fillWidth: true
        visible: root.proxyAvailable
        implicitHeight: proxyCol.implicitHeight + 20 * root.d
        radius: 16 * root.d
        color: IrisStyle.fillQuiet
        ColumnLayout {
            id: proxyCol
            anchors.fill: parent
            anchors.margins: 10 * root.d
            spacing: 8 * root.d
            RowLayout {
                Layout.fillWidth: true
                spacing: 10 * root.d
                IrisIconButton {
                    implicitWidth: 40 * root.d
                    implicitHeight: 40 * root.d
                    buttonRadius: height / 2
                    materialIcon: root.proxyActive ? "public" : "vpn_key_off"
                    colBackground: root.proxyActive ? IrisStyle.accent : IrisStyle.fill
                    foreground: root.proxyActive ? IrisStyle.inkOnAccent : IrisStyle.text
                    enabled: !root.proxyBusy
                    Accessible.name: HposTokens.tr("Toggle GFW / Reality routing", "切换 GFW / Reality 路由")
                    Accessible.checkable: true
                    Accessible.checked: root.proxyActive
                    onClicked: root.proxyActive ? root.runProxy(["off"]) : root.runProxy(["use", root.lastProfile])
                }
                ColumnLayout {
                    Layout.fillWidth: true
                    spacing: 2 * root.d
                    IrisText { text: HposTokens.tr("GFW / Reality Routing", "GFW / Reality 路由"); font.pixelSize: IrisStyle.typeLabel }
                    IrisText {
                        Layout.fillWidth: true
                        elide: Text.ElideRight
                        font.pixelSize: IrisStyle.typeCaption
                        color: IrisStyle.subtext
                        text: {
                            if (root.proxyBusy) return HposTokens.tr("Switching route…", "正在切换路由…")
                            const ep = root.proxyState?.endpoint ?? ""
                            if (!root.proxyActive) return ep ? HposTokens.tr("Off · %1", "已关闭 · %1").arg(ep) : HposTokens.tr("Off", "已关闭")
                            const shortName = root.proxyState?.short || root.proxyState?.current || HposTokens.tr("Active", "已启用")
                            const mode = root.proxyState?.localProxy || ""
                            return [shortName, mode].filter(Boolean).join(" · ")
                        }
                    }
                }
            }

            // Routing mode selector (China split vs Global direct)
            RowLayout {
                Layout.fillWidth: true
                visible: root.routingModes.length > 1
                spacing: 6 * root.d
                Repeater {
                    model: root.routingModes
                    IrisButton {
                        required property string modelData
                        Layout.fillWidth: true
                        implicitHeight: 34 * root.d
                        enabled: !root.proxyBusy
                        selected: (root.proxyState?.routing ?? "") === modelData
                        text: modelData === "china"
                            ? HposTokens.tr("China split", "国内分流")
                            : HposTokens.tr("Global direct", "海外直连")
                        onClicked: root.runProxy(["routing", modelData])
                    }
                }
            }

            // Exit profile picker
            GridLayout {
                Layout.fillWidth: true
                visible: root.proxyProfiles.length > 0
                columns: 2
                rowSpacing: 6 * root.d
                columnSpacing: 6 * root.d
                Repeater {
                    model: root.proxyProfiles
                    IrisButton {
                        required property var modelData
                        Layout.fillWidth: true
                        implicitHeight: 36 * root.d
                        enabled: !root.proxyBusy
                        selected: root.proxyActive && (root.proxyState?.current ?? "") === modelData.id
                        text: (modelData.short ? modelData.short + " · " : "") + (modelData.title || modelData.id)
                        onClicked: root.runProxy(["use", modelData.id])
                    }
                }
            }

            // Footer actions
            RowLayout {
                Layout.fillWidth: true
                spacing: 6 * root.d
                IrisButton {
                    Layout.fillWidth: true
                    implicitHeight: 34 * root.d
                    enabled: !root.proxyBusy
                    text: HposTokens.tr("Sync profiles", "同步配置")
                    onClicked: root.runProxy(["sync"])
                }
                IrisButton {
                    Layout.fillWidth: true
                    implicitHeight: 34 * root.d
                    enabled: !root.proxyBusy
                    text: HposTokens.tr("Refresh", "刷新")
                    onClicked: root.refreshAll()
                }
            }

            IrisText {
                Layout.fillWidth: true
                visible: root.proxyError.length > 0
                text: root.proxyError
                color: IrisStyle.danger
                font.pixelSize: IrisStyle.typeCaption
                wrapMode: Text.WordWrap
            }
        }
    }
}
