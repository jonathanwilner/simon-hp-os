(() => {
  const state = {
    view: "updater",
    channel: "main",
    nvidia: true,
    dryRun: false,
    agentPresent: false,
    release: null,
    analytics: null,
    selectedDeviceId: "",
  };

  const root = document.documentElement;
  const themeBtn = document.getElementById("theme-toggle");
  const primaryBtn = document.getElementById("btn-primary");
  const secondaryLaunchBtn = document.getElementById("btn-secondary-launch");
  const optNvidia = document.getElementById("opt-nvidia");
  const optDryRun = document.getElementById("opt-dryrun");
  const channelBtns = Array.from(document.querySelectorAll("[data-channel]"));
  const viewTabs = Array.from(document.querySelectorAll("[data-view]"));
  const viewUpdater = document.getElementById("view-updater");
  const viewAnalytics = document.getElementById("view-analytics");
  const btnRefreshAnalytics = document.getElementById("btn-refresh-analytics");
  const btnExportCsv = document.getElementById("btn-export-csv");
  const fileVerify = document.getElementById("file-verify");
  const verifyOutput = document.getElementById("verify-output");
  const filterText = document.getElementById("event-filter-text");
  const filterType = document.getElementById("event-filter-type");

  function currentTheme() {
    const attr = root.getAttribute("data-theme");
    if (attr === "light" || attr === "dark") return attr;
    return window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
  }

  function syncThemeLabel() {
    themeBtn.textContent = currentTheme() === "dark" ? "Light" : "Dark";
  }

  const savedTheme = localStorage.getItem("hpos-n1x-theme") || localStorage.getItem("ea-hds-theme");
  if (savedTheme === "light" || savedTheme === "dark") {
    root.setAttribute("data-theme", savedTheme);
  }
  syncThemeLabel();

  themeBtn.addEventListener("click", () => {
    const next = currentTheme() === "dark" ? "light" : "dark";
    root.setAttribute("data-theme", next);
    localStorage.setItem("hpos-n1x-theme", next);
    localStorage.setItem("ea-hds-theme", next);
    syncThemeLabel();
  });

  function switchView(nextView) {
    state.view = nextView === "analytics" ? "analytics" : "updater";
    viewTabs.forEach((tab) => {
      const active = tab.dataset.view === state.view;
      tab.classList.toggle("is-active", active);
      tab.setAttribute("aria-selected", active ? "true" : "false");
    });
    viewUpdater.classList.toggle("is-hidden", state.view !== "updater");
    viewAnalytics.classList.toggle("is-hidden", state.view !== "analytics");
    btnRefreshAnalytics.classList.toggle("is-hidden", state.view !== "analytics");
    btnExportCsv.classList.toggle("is-hidden", state.view !== "analytics");
    if (state.view === "analytics") {
      window.location.hash = "analytics";
      loadAnalytics();
    } else if (window.location.hash === "#analytics") {
      history.replaceState(null, "", window.location.pathname);
    }
  }

  viewTabs.forEach((tab) => {
    tab.addEventListener("click", () => switchView(tab.dataset.view));
  });

  btnRefreshAnalytics.addEventListener("click", () => loadAnalytics());

  function buildProtocolUri() {
    const nv = state.nvidia && !state.dryRun ? "1" : "0";
    const dr = state.dryRun ? "1" : "0";
    return `hpos-updater://launch?channel=${encodeURIComponent(state.channel)}&nvidia=${nv}&dry_run=${dr}`;
  }

  function syncActionLinks() {
    const uri = buildProtocolUri();
    const debName = (state.release && state.release.debFilename) || "hp-os-n1x-updater_2027.01.01-1_arm64.deb";
    const debUrl = (state.release && state.release.debUrl) || `/downloads/${debName}`;
    if (state.agentPresent) {
      primaryBtn.href = uri;
      primaryBtn.removeAttribute("download");
      primaryBtn.textContent = state.dryRun ? "Run Dry-Run Build" : "Launch Update";
      secondaryLaunchBtn.href = debUrl;
      secondaryLaunchBtn.setAttribute("download", debName);
      secondaryLaunchBtn.textContent = "Installer (.deb)";
    } else {
      primaryBtn.href = debUrl;
      primaryBtn.setAttribute("download", debName);
      primaryBtn.textContent = "Download Installer (.deb)";
      secondaryLaunchBtn.href = uri;
      secondaryLaunchBtn.removeAttribute("download");
      secondaryLaunchBtn.textContent = "Launch Updater";
    }
  }

  channelBtns.forEach((btn) => {
    btn.addEventListener("click", () => {
      state.channel = btn.dataset.channel || "main";
      channelBtns.forEach((b) => b.classList.toggle("is-active", b === btn));
      syncActionLinks();
    });
  });

  optNvidia.addEventListener("change", () => {
    state.nvidia = optNvidia.checked;
    syncActionLinks();
  });

  optDryRun.addEventListener("change", () => {
    state.dryRun = optDryRun.checked;
    syncActionLinks();
  });

  function shortHash(hex) {
    if (!hex || hex.length < 18) return hex || "—";
    return `${hex.slice(0, 12)}…${hex.slice(-4)}`;
  }

  function setHashButton(id, fullHex) {
    const el = document.getElementById(id);
    if (!el || !fullHex) return;
    el.dataset.full = fullHex;
    el.textContent = shortHash(fullHex);
  }

  document.querySelectorAll(".copy-hash").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const full = btn.dataset.full;
      if (!full || !navigator.clipboard) return;
      try {
        await navigator.clipboard.writeText(full);
        const prev = btn.textContent;
        btn.textContent = "Copied";
        setTimeout(() => {
          btn.textContent = shortHash(full) || prev;
        }, 1200);
      } catch (_) {}
    });
  });

  async function loadReleaseMetadata() {
    try {
      const resp = await fetch("/api/release", { cache: "no-store" });
      if (!resp.ok) return;
      const data = await resp.json();
      state.release = data;
      setHashButton("hash-deb", data.debSha256);
      setHashButton("hash-zip", data.zipSha256);
      setHashButton("hash-mod", data.modulesSha256);
      if (data.zipUrl) document.getElementById("btn-zip").href = data.zipUrl;
      if (data.modulesUrl) document.getElementById("btn-modules").href = data.modulesUrl;
      syncActionLinks();
    } catch (_) {}
  }

  async function probeLocalAgent() {
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), 1400);
    try {
      const resp = await fetch("http://127.0.0.1:47831/v1/status", {
        signal: ctrl.signal,
        cache: "no-store",
      });
      clearTimeout(timer);
      if (!resp.ok) return;
      const s = await resp.json();
      state.agentPresent = true;
      if (s.model) {
        document.getElementById("val-host").textContent = s.board ? `${s.model} (${s.board})` : s.model;
      }
      if (s.distro || s.arch) {
        document.getElementById("val-os").textContent = `${s.distro || "Ubuntu"} ${s.arch || ""}`.trim();
      }
      if (s.kernel) {
        document.getElementById("val-kernel").textContent = s.kernel;
      }
      const curNv = s.nvidiaOnDisk || s.nvidiaLoaded || "";
      const tgtNv = s.targetNvidiaVersion || "620.85.02";
      if (curNv && curNv !== tgtNv) {
        document.getElementById("val-nvidia").textContent = `${curNv} → ${tgtNv}`;
      } else {
        document.getElementById("val-nvidia").textContent = curNv || tgtNv;
      }
      if (s.secureBoot) {
        document.getElementById("val-sb").textContent =
          s.secureBoot === "enabled" ? "Enabled" : s.secureBoot === "disabled" ? "Disabled" : "MOK Preflight";
      }
      if (s.autoupdateMode) {
        const modeMap = { auto: "Automatic (6h)", stage: "Build Only (6h)", manual: "Manual" };
        document.getElementById("val-autoupdate").textContent = modeMap[s.autoupdateMode] || s.autoupdateMode;
      }
      if (s.installedRevision) {
        document.getElementById("val-rev").textContent = s.installedRevision.slice(0, 12);
      }
      syncActionLinks();
    } catch (_) {
      clearTimeout(timer);
    }
  }

  fileVerify.addEventListener("change", async () => {
    const file = fileVerify.files && fileVerify.files[0];
    if (!file) return;
    verifyOutput.className = "verify-output hds-tabular";
    verifyOutput.textContent = "Computing SHA-256…";
    try {
      const buf = await file.arrayBuffer();
      const digestBuf = await crypto.subtle.digest("SHA-256", buf);
      const hex = Array.from(new Uint8Array(digestBuf))
        .map((b) => b.toString(16).padStart(2, "0"))
        .join("");
      const known = {};
      if (state.release) {
        if (state.release.debSha256) known[state.release.debSha256] = "Installer (.deb)";
        if (state.release.zipSha256) known[state.release.zipSha256] = "Updater (.zip)";
        if (state.release.modulesSha256) known[state.release.modulesSha256] = "Modules (.zip)";
      }
      const modBtn = document.getElementById("hash-mod");
      if (modBtn && modBtn.dataset.full) known[modBtn.dataset.full] = "Modules (.zip)";
      if (known[hex]) {
        verifyOutput.classList.add("is-match");
        verifyOutput.textContent = `Match (${known[hex]}): ${hex}`;
      } else {
        verifyOutput.classList.add("is-mismatch");
        verifyOutput.textContent = `Unmatched SHA-256: ${hex}`;
      }
    } catch (err) {
      verifyOutput.classList.add("is-mismatch");
      verifyOutput.textContent = String(err);
    }
  });

  /* Analytics Rendering */
  function esc(val) {
    const d = document.createElement("div");
    d.textContent = val == null ? "" : String(val);
    return d.innerHTML;
  }

  function fmtLoc(item) {
    const parts = [item.city, item.region, item.country].filter(Boolean);
    const loc = parts.join(", ") || "—";
    const net = [item.isp_org, item.asn, item.cf_colo || item.last_colo].filter(Boolean).join(" · ");
    return { loc, net };
  }

  function fmtTs(iso) {
    if (!iso) return "—";
    return iso.replace("T", " ").replace("Z", "");
  }

  async function loadAnalytics() {
    try {
      const resp = await fetch("/api/analytics/summary?limit=250", { cache: "no-store" });
      if (!resp.ok) return;
      const data = await resp.json();
      state.analytics = data;
      const k = data.kpis || {};
      document.getElementById("kpi-devices").textContent = `${k.totalDevices || 0}`;
      document.getElementById("kpi-nvidia").textContent = `${k.onNvidia620 || 0} / ${k.totalDevices || 0}`;
      document.getElementById("kpi-autoupdate").textContent = `${k.autoupdateEnabled || 0}`;
      document.getElementById("kpi-updates").textContent =
        `${k.updatesSucceeded || 0} ok / ${k.updatesFailed || 0} err · ${k.debDownloads || 0} deb`;
      document.getElementById("analytics-updated").textContent = fmtTs(data.generatedAtUtc);

      renderDevicesTable(data.devices || []);
      renderEventsTable(data.events || []);

      if (state.selectedDeviceId) {
        loadDeviceDetail(state.selectedDeviceId);
      } else if ((data.devices || []).length > 0) {
        loadDeviceDetail(data.devices[0].device_id);
      }
    } catch (_) {}
  }

  function renderDevicesTable(devices) {
    const tbody = document.getElementById("devices-tbody");
    if (!devices.length) {
      tbody.innerHTML = '<tr><td colspan="8">No devices reported yet</td></tr>';
      return;
    }
    tbody.innerHTML = devices
      .map((d) => {
        const { loc, net } = fmtLoc(d);
        const rev = d.installed_revision ? d.installed_revision.slice(0, 10) : "—";
        const nv = d.nvidia_on_disk || d.nvidia_loaded || "—";
        const sel = d.device_id === state.selectedDeviceId ? " is-selected" : "";
        return `<tr class="device-row${sel}" data-device-id="${esc(d.device_id)}">
          <td><strong>${esc(d.hostname || d.device_id)}</strong><span class="cell-sub kv-mono">${esc(d.device_id)}${d.username ? " · " + esc(d.username) : ""}</span></td>
          <td>${esc(d.dmi_model || "—")}<span class="cell-sub">${esc([d.board_name, d.ram_gib ? d.ram_gib + " GiB" : ""].filter(Boolean).join(" · "))}</span></td>
          <td class="kv-mono">${esc(rev)}<span class="cell-sub">${esc(d.channel || "main")} · ${d.total_updates || 0} upd</span></td>
          <td class="kv-mono">${esc(nv)}<span class="cell-sub">${esc(d.kernel_release || "—")}</span></td>
          <td>${esc(d.autoupdate_mode || "auto")}</td>
          <td class="kv-mono">${esc(d.last_ip || "—")}</td>
          <td>${esc(loc)}<span class="cell-sub">${esc(net)}</span></td>
          <td class="kv-mono">${esc(fmtTs(d.last_seen_utc))}</td>
        </tr>`;
      })
      .join("");

    tbody.querySelectorAll(".device-row").forEach((tr) => {
      tr.addEventListener("click", () => {
        const id = tr.getAttribute("data-device-id");
        if (id) loadDeviceDetail(id);
      });
    });
  }

  async function loadDeviceDetail(deviceId) {
    state.selectedDeviceId = deviceId;
    document.querySelectorAll(".device-row").forEach((tr) => {
      tr.classList.toggle("is-selected", tr.getAttribute("data-device-id") === deviceId);
    });
    try {
      const resp = await fetch(`/api/analytics/device/${encodeURIComponent(deviceId)}`, { cache: "no-store" });
      if (!resp.ok) return;
      const detail = await resp.json();
      const d = detail.device || {};
      const ips = detail.observedIps || [];
      const inspector = document.getElementById("device-inspector");
      inspector.classList.remove("is-hidden");
      document.getElementById("inspector-title").textContent = `${d.hostname || d.device_id} (${d.device_id})`;

      const ipLines = ips
        .map((ip) => {
          const { loc, net } = fmtLoc(ip);
          const coords = ip.latitude && ip.longitude ? ` (${ip.latitude}, ${ip.longitude})` : "";
          return `${ip.client_ip} — ${loc}${coords}${net ? " · " + net : ""}`;
        })
        .join(" | ");

      const kvPairs = [
        ["Host / User", `${d.hostname || "—"} (${d.username || "—"})`],
        ["Model / Board", `${d.dmi_model || "—"} ${d.board_name ? "(" + d.board_name + ")" : ""} ${d.ram_gib ? "· " + d.ram_gib + " GiB" : ""}`.trim()],
        ["OS / Arch", `${d.distro || "—"} ${d.arch || ""}`.trim()],
        ["Kernel", d.kernel_release || "—"],
        ["NVIDIA (Loaded / Disk)", `${d.nvidia_loaded || "—"} / ${d.nvidia_on_disk || "—"}`],
        ["Secure Boot / Reboot", `${d.secure_boot || "—"} · Reboot pending: ${d.reboot_pending ? "Yes" : "No"}`],
        ["Channel / Commit", `${d.channel || "main"} · ${d.installed_revision ? d.installed_revision.slice(0, 12) : "—"}`],
        ["Auto-Update / Totals", `${d.autoupdate_mode || "auto"} · ${d.total_updates || 0} ok / ${d.failed_updates || 0} failed`],
        ["First / Last Seen", `${fmtTs(d.first_seen_utc)} → ${fmtTs(d.last_seen_utc)}`],
        ["Observed IPs & Geo", ipLines || d.last_ip || "—"],
      ];

      document.getElementById("inspector-kv").innerHTML = kvPairs
        .map(
          ([k, v]) => `<div class="kv-row"><span class="kv-key">${esc(k)}</span><span class="kv-val hds-tabular">${esc(v)}</span></div>`
        )
        .join("");

      const hbody = document.getElementById("inspector-history-tbody");
      hbody.innerHTML = (detail.history || [])
        .map((ev) => {
          const { loc } = fmtLoc(ev);
          const rev =
            ev.from_revision && ev.to_revision && ev.from_revision !== ev.to_revision
              ? `${ev.from_revision.slice(0, 8)} → ${ev.to_revision.slice(0, 8)}`
              : (ev.to_revision || ev.from_revision || "—").slice(0, 10);
          const exitCls = ev.exit_code ? "cell-err" : "cell-ok";
          return `<tr>
            <td class="kv-mono">${esc(fmtTs(ev.ts_utc))}</td>
            <td>${esc(ev.event_type)}</td>
            <td>${esc(ev.trigger_source || "—")}</td>
            <td class="kv-mono">${esc(rev)}</td>
            <td class="kv-mono">${ev.duration_sec ? esc(ev.duration_sec + "s") : "—"}</td>
            <td class="kv-mono">${esc(ev.client_ip || "—")}</td>
            <td>${esc(loc)}${ev.cf_colo ? " · " + esc(ev.cf_colo) : ""}</td>
            <td class="kv-mono ${exitCls}">${esc(ev.exit_code)}${ev.error_summary ? '<span class="cell-sub cell-err">' + esc(ev.error_summary) + "</span>" : ""}</td>
          </tr>`;
        })
        .join("");
    } catch (_) {}
  }

  document.getElementById("inspector-close").addEventListener("click", () => {
    state.selectedDeviceId = "";
    document.getElementById("device-inspector").classList.add("is-hidden");
    document.querySelectorAll(".device-row").forEach((tr) => tr.classList.remove("is-selected"));
  });

  function renderEventsTable(events) {
    const q = (filterText.value || "").trim().toLowerCase();
    const kind = filterType.value || "";
    const filtered = events.filter((ev) => {
      if (kind === "updates" && !["install_start", "update_start", "update_success", "update_fail", "nvidia_upgrade_start", "nvidia_upgrade_done"].includes(ev.event_type)) {
        return false;
      }
      if (kind === "heartbeat" && !["heartbeat", "check", "autoupdate_config"].includes(ev.event_type)) {
        return false;
      }
      if (kind === "deb" && !["deb_download", "deb_installed"].includes(ev.event_type)) {
        return false;
      }
      if (kind === "auth" && !["login_sso", "login_password", "page_view"].includes(ev.event_type)) {
        return false;
      }
      if (!q) return true;
      const hay = [
        ev.hostname,
        ev.device_id,
        ev.actor_email,
        ev.client_ip,
        ev.city,
        ev.region,
        ev.country,
        ev.isp_org,
        ev.event_type,
        ev.to_revision,
      ]
        .filter(Boolean)
        .join(" ")
        .toLowerCase();
      return hay.includes(q);
    });

    const tbody = document.getElementById("events-tbody");
    if (!filtered.length) {
      tbody.innerHTML = '<tr><td colspan="9">No matching events</td></tr>';
      return;
    }
    tbody.innerHTML = filtered
      .map((ev) => {
        const { loc, net } = fmtLoc(ev);
        const actor = ev.hostname || ev.device_id || ev.actor_email || "—";
        const actorSub = ev.hostname && ev.device_id ? ev.device_id : ev.actor_email && ev.device_id ? ev.actor_email : "";
        const rev = (ev.to_revision || ev.from_revision || "—").slice(0, 10);
        const exitCls = ev.exit_code ? "cell-err" : "cell-ok";
        return `<tr>
          <td class="kv-mono">${esc(fmtTs(ev.ts_utc))}</td>
          <td>${esc(ev.event_type)}</td>
          <td>${esc(actor)}${actorSub ? '<span class="cell-sub kv-mono">' + esc(actorSub) + "</span>" : ""}</td>
          <td>${esc(ev.trigger_source || "—")}</td>
          <td class="kv-mono">${esc(rev)}</td>
          <td class="kv-mono">${ev.duration_sec ? esc(ev.duration_sec + "s") : "—"}</td>
          <td class="kv-mono">${esc(ev.client_ip || "—")}</td>
          <td>${esc(loc)}<span class="cell-sub">${esc(net)}</span></td>
          <td class="kv-mono ${exitCls}">${esc(ev.exit_code)}${ev.error_summary ? '<span class="cell-sub cell-err">' + esc(ev.error_summary) + "</span>" : ""}</td>
        </tr>`;
      })
      .join("");
  }

  filterText.addEventListener("input", () => {
    if (state.analytics) renderEventsTable(state.analytics.events || []);
  });

  filterType.addEventListener("change", () => {
    if (state.analytics) renderEventsTable(state.analytics.events || []);
  });

  if (window.location.hash === "#analytics") {
    switchView("analytics");
  }

  loadReleaseMetadata();
  probeLocalAgent();
})();
