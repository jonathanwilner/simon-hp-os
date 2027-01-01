(() => {
  const state = {
    channel: "main",
    nvidia: true,
    dryRun: false,
    agentPresent: false,
    release: null,
  };

  const root = document.documentElement;
  const themeBtn = document.getElementById("theme-toggle");
  const primaryBtn = document.getElementById("btn-primary");
  const secondaryLaunchBtn = document.getElementById("btn-secondary-launch");
  const optNvidia = document.getElementById("opt-nvidia");
  const optDryRun = document.getElementById("opt-dryrun");
  const channelBtns = Array.from(document.querySelectorAll("[data-channel]"));
  const fileVerify = document.getElementById("file-verify");
  const verifyOutput = document.getElementById("verify-output");

  function currentTheme() {
    const attr = root.getAttribute("data-theme");
    if (attr === "light" || attr === "dark") return attr;
    return window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
  }

  function syncThemeLabel() {
    themeBtn.textContent = currentTheme() === "dark" ? "Light" : "Dark";
  }

  const savedTheme = localStorage.getItem("hpos-n1x-theme");
  if (savedTheme === "light" || savedTheme === "dark") {
    root.setAttribute("data-theme", savedTheme);
  }
  syncThemeLabel();

  themeBtn.addEventListener("click", () => {
    const next = currentTheme() === "dark" ? "light" : "dark";
    root.setAttribute("data-theme", next);
    localStorage.setItem("hpos-n1x-theme", next);
    syncThemeLabel();
  });

  function buildProtocolUri() {
    const nv = state.nvidia && !state.dryRun ? "1" : "0";
    const dr = state.dryRun ? "1" : "0";
    return `hpos-updater://launch?channel=${encodeURIComponent(state.channel)}&nvidia=${nv}&dry_run=${dr}`;
  }

  function syncActionLinks() {
    const uri = buildProtocolUri();
    const debUrl = (state.release && state.release.debUrl) || "/downloads/hp-os-n1x-updater_2027.01.01-1_arm64.deb";
    if (state.agentPresent) {
      primaryBtn.href = uri;
      primaryBtn.removeAttribute("download");
      primaryBtn.textContent = state.dryRun ? "Run Dry-Run Build" : "Launch Update";
      secondaryLaunchBtn.href = debUrl;
      secondaryLaunchBtn.textContent = "Installer (.deb)";
    } else {
      primaryBtn.href = debUrl;
      primaryBtn.setAttribute("download", "hp-os-n1x-updater_2027.01.01-1_arm64.deb");
      primaryBtn.textContent = "Download Installer (.deb)";
      secondaryLaunchBtn.href = uri;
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

  loadReleaseMetadata();
  probeLocalAgent();
})();
