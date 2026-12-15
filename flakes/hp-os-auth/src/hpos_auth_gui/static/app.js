(() => {
  "use strict";

  const csrfMeta = document.querySelector('meta[name="hpos-csrf"]');
  const csrfToken = csrfMeta ? csrfMeta.getAttribute("content") || "" : "";

  const els = {
    hostBadge: document.getElementById("host-badge"),
    capPassless: document.getElementById("cap-passless"),
    capPasslessText: document.getElementById("cap-passless-text"),
    capAllowlist: document.getElementById("cap-allowlist"),
    capAllowlistText: document.getElementById("cap-allowlist-text"),
    capTpm: document.getElementById("cap-tpm"),
    capTpmText: document.getElementById("cap-tpm-text"),
    capVaultText: document.getElementById("cap-vault-text"),
    capEscape: document.getElementById("cap-escape"),
    capEscapeText: document.getElementById("cap-escape-text"),
    allowlistSummary: document.getElementById("allowlist-summary-badge"),
    globalToggle: document.getElementById("global-unattended-toggle"),
    resetDefaultsBtn: document.getElementById("reset-defaults-btn"),
    addDomainForm: document.getElementById("add-domain-form"),
    addDomainInput: document.getElementById("add-domain-input"),
    addGroupSelect: document.getElementById("add-group-select"),
    addSubdomainsCheck: document.getElementById("add-subdomains-check"),
    testRpForm: document.getElementById("test-rp-form"),
    testRpInput: document.getElementById("test-rp-input"),
    testRegCheck: document.getElementById("test-reg-check"),
    testVerdictBadge: document.getElementById("test-verdict-badge"),
    groupsContainer: document.getElementById("domain-groups-container"),
    passlessCardTag: document.getElementById("passless-card-tag"),
    passlessSvcPill: document.getElementById("passless-svc-pill"),
    passlessUhidPill: document.getElementById("passless-uhid-pill"),
    passlessCountPill: document.getElementById("passless-count-pill"),
    passlessMsBadge: document.getElementById("passless-ms-badge"),
    passlessPingoneBadge: document.getElementById("passless-pingone-badge"),
    passlessStorageHealth: document.getElementById("passless-storage-health"),
    passlessRpChips: document.getElementById("passless-rp-chips"),
    tpmDevPill: document.getElementById("tpm-dev-pill"),
    tpmKsecretPill: document.getElementById("tpm-ksecret-pill"),
    tpmSealPill: document.getElementById("tpm-seal-pill"),
    tpmSealForm: document.getElementById("tpm-seal-form"),
    tpmPasswordInput: document.getElementById("tpm-password-input"),
    tpmUnlockBtn: document.getElementById("tpm-unlock-btn"),
    tpmClearBtn: document.getElementById("tpm-clear-btn"),
    tpmFeedback: document.getElementById("tpm-feedback"),
    vaultChromeCount: document.getElementById("vault-chrome-count"),
    vaultChromeStatus: document.getElementById("vault-chrome-status"),
    vaultPassCount: document.getElementById("vault-pass-count"),
    vaultPassStatus: document.getElementById("vault-pass-status"),
    vaultLookupForm: document.getElementById("vault-lookup-form"),
    vaultDomainInput: document.getElementById("vault-domain-input"),
    vaultLookupResult: document.getElementById("vault-lookup-result"),
    escapeCardTag: document.getElementById("escape-card-tag"),
    escapeToggleBtn: document.getElementById("escape-toggle-btn"),
    auditCountBadge: document.getElementById("audit-count-badge"),
    auditTbody: document.getElementById("audit-tbody"),
    statusToast: document.getElementById("status-toast"),
    refreshStateBtn: document.getElementById("refresh-state-btn"),
  };

  let currentState = null;

  function showToast(msg, isError = false) {
    if (!els.statusToast) return;
    els.statusToast.textContent = msg;
    els.statusToast.style.color = isError ? "var(--hds-crimson)" : "var(--hds-brand)";
    clearTimeout(showToast._t);
    showToast._t = setTimeout(() => {
      if (els.statusToast.textContent === msg) els.statusToast.textContent = "";
    }, 4500);
  }

  async function apiGet(path) {
    const res = await fetch(path, { credentials: "same-origin" });
    const data = await res.json();
    if (!res.ok || data.ok === false) {
      throw new Error(data.message || data.error || `HTTP ${res.status}`);
    }
    return data;
  }

  async function apiPost(path, payload = {}) {
    const res = await fetch(path, {
      method: "POST",
      credentials: "same-origin",
      headers: {
        "Content-Type": "application/json",
        "X-HPOS-CSRF": csrfToken,
      },
      body: JSON.stringify(payload),
    });
    const data = await res.json();
    if (!res.ok || data.ok === false) {
      throw new Error(data.message || data.error || `HTTP ${res.status}`);
    }
    return data;
  }

  function setTone(el, tone) {
    if (!el) return;
    el.classList.remove("tone-green", "tone-ice", "tone-gold", "tone-crimson", "tone-neutral");
    el.classList.add(`tone-${tone}`);
  }

  function renderAllowlist(allowlist) {
    if (!allowlist) return;
    const rules = Array.isArray(allowlist.rules) ? allowlist.rules : [];
    const enabledCount = rules.filter((r) => r.enabled !== false).length;
    const unattended = allowlist.unattendedEnabled !== false;

    els.globalToggle.checked = unattended;
    els.allowlistSummary.textContent = `${enabledCount} / ${rules.length} ACTIVE`;

    if (unattended) {
      setTone(els.capAllowlist, "green");
      els.capAllowlistText.textContent = `PASSKEY ALLOWLIST: ACTIVE (${enabledCount})`;
    } else {
      setTone(els.capAllowlist, "gold");
      els.capAllowlistText.textContent = "PASSKEY ALLOWLIST: PAUSED";
    }

    const order = ["HP", "Microsoft", "Google", "Custom"];
    const grouped = new Map(order.map((g) => [g, []]));
    for (const r of rules) {
      const g = order.includes(r.group) ? r.group : "Custom";
      grouped.get(g).push(r);
    }

    els.groupsContainer.innerHTML = "";
    for (const groupName of order) {
      const items = grouped.get(groupName) || [];
      if (items.length === 0 && groupName === "Custom") continue;

      const card = document.createElement("div");
      card.className = "domain-group-card";

      const hdr = document.createElement("div");
      hdr.className = "domain-group-header";
      const activeInGroup = items.filter((r) => r.enabled !== false).length;
      hdr.innerHTML = `<span>${groupName.toUpperCase()}</span><span class="font-mono">${activeInGroup}/${items.length}</span>`;
      card.appendChild(hdr);

      for (const rule of items) {
        const row = document.createElement("div");
        row.className = "domain-rule-row";

        const info = document.createElement("div");
        info.className = "domain-rule-info";
        const pattern = rule.includeSubdomains !== false ? `*.${rule.domain}` : rule.domain;
        const regLabel = rule.allowRegistration ? "Assertion + Reg" : "Assertion only";
        info.innerHTML = `<span class="domain-rule-name font-mono"></span><span class="domain-rule-meta font-mono"></span>`;
        info.querySelector(".domain-rule-name").textContent = pattern;
        info.querySelector(".domain-rule-meta").textContent = regLabel;

        const actions = document.createElement("div");
        actions.className = "domain-rule-actions";

        const swLabel = document.createElement("label");
        swLabel.className = "master-switch-wrap";
        const cb = document.createElement("input");
        cb.type = "checkbox";
        cb.className = "sr-only";
        cb.checked = rule.enabled !== false;
        cb.setAttribute("aria-label", `Toggle ${rule.domain}`);
        cb.addEventListener("change", async () => {
          try {
            const resp = await apiPost("/api/allowlist/upsert", {
              domain: rule.domain,
              group: rule.group || groupName,
              includeSubdomains: rule.includeSubdomains !== false,
              enabled: cb.checked,
              allowRegistration: Boolean(rule.allowRegistration),
            });
            renderAllowlist(resp.allowlist);
            renderAudit(resp.audit);
            showToast(`${rule.domain}: ${cb.checked ? "enabled" : "disabled"}`);
          } catch (err) {
            cb.checked = !cb.checked;
            showToast(err.message, true);
          }
        });
        const sw = document.createElement("span");
        sw.className = "gmt-switch";
        swLabel.appendChild(cb);
        swLabel.appendChild(sw);

        const rmBtn = document.createElement("button");
        rmBtn.type = "button";
        rmBtn.className = "btn-remove-rule font-mono";
        rmBtn.textContent = "×";
        rmBtn.title = `Remove ${rule.domain}`;
        rmBtn.addEventListener("click", async () => {
          try {
            const resp = await apiPost("/api/allowlist/remove", { domain: rule.domain });
            renderAllowlist(resp.allowlist);
            renderAudit(resp.audit);
            showToast(`Removed ${rule.domain}`);
          } catch (err) {
            showToast(err.message, true);
          }
        });

        actions.appendChild(swLabel);
        actions.appendChild(rmBtn);
        row.appendChild(info);
        row.appendChild(actions);
        card.appendChild(row);
      }
      els.groupsContainer.appendChild(card);
    }
  }

  function renderPassless(passless) {
    if (!passless || typeof passless !== "object") return;
    const svcActive = Boolean(passless.serviceActive);
    const uhidOk = Boolean(passless.uhidPresent);
    const vkeyOk = Boolean(passless.virtualKeyPresent);
    const usbId = passless.virtualKeyUsbId || "1050:0402";
    const total = Number(passless.totalCredentials || 0);
    const rpCount = Number(passless.rpCount || 0);
    const backend = (passless.backendType || "pass").toUpperCase();
    const transportReady = Boolean(passless.transportReady);

    if (els.passlessSvcPill) {
      els.passlessSvcPill.textContent = `passless.service: ${svcActive ? "ACTIVE" : "INACTIVE"}`;
    }
    if (els.passlessUhidPill) {
      const uhidState = vkeyOk ? `YubiKey (${usbId}) READY` : uhidOk ? "UHID PRESENT · KEY IDLE" : "ABSENT";
      els.passlessUhidPill.textContent = `/dev/uhid: ${uhidState}`;
    }
    if (els.passlessCountPill) {
      els.passlessCountPill.textContent = `LOCAL KEYS: ${total} (${rpCount} RPs · ${backend})`;
    }
    if (els.passlessCardTag) {
      setTone(els.passlessCardTag, transportReady ? "green" : "gold");
      els.passlessCardTag.textContent = transportReady
        ? `UHID ${usbId} · READY`
        : `UHID ${usbId} · CHECK SERVICE`;
    }
    if (els.capPassless && els.capPasslessText) {
      setTone(els.capPassless, transportReady && total > 0 ? "green" : transportReady ? "ice" : "gold");
      els.capPasslessText.textContent = `PASSLESS UHID: ${usbId} · ${total} LOCAL KEYS`;
    }

    const keyRps = passless.keyRps || {};
    const msInfo = keyRps["microsoft.com"] || {};
    const pgInfo = keyRps["pingone.com"] || {};
    const msCount = Number(msInfo.credentialCount || 0);
    const pgCount = Number(pgInfo.credentialCount || 0);

    if (els.passlessMsBadge) {
      if (msCount > 0 && transportReady) {
        setTone(els.passlessMsBadge, "green");
        els.passlessMsBadge.textContent = `READY · ${msCount} KEY${msCount === 1 ? "" : "S"}`;
      } else if (msCount > 0) {
        setTone(els.passlessMsBadge, "ice");
        els.passlessMsBadge.textContent = `${msCount} KEY${msCount === 1 ? "" : "S"} · SVC OFF`;
      } else {
        setTone(els.passlessMsBadge, "gold");
        els.passlessMsBadge.textContent = "0 LOCAL KEYS · ENROLL";
      }
    }

    if (els.passlessPingoneBadge) {
      if (pgCount > 0 && transportReady) {
        setTone(els.passlessPingoneBadge, "green");
        els.passlessPingoneBadge.textContent = `READY · ${pgCount} KEY${pgCount === 1 ? "" : "S"}`;
      } else if (pgCount > 0) {
        setTone(els.passlessPingoneBadge, "ice");
        els.passlessPingoneBadge.textContent = `${pgCount} KEY${pgCount === 1 ? "" : "S"} · SVC OFF`;
      } else {
        setTone(els.passlessPingoneBadge, "gold");
        els.passlessPingoneBadge.textContent = "0 LOCAL KEYS · ENROLL";
      }
    }

    if (els.passlessStorageHealth) {
      const storagePath = passless.storagePath || "~/.local/share/passless";
      const healthy = Boolean(passless.storageHealthy);
      els.passlessStorageHealth.textContent = `${storagePath} · ${healthy ? "HEALTHY" : "UNINITIALIZED"}`;
    }

    if (els.passlessRpChips) {
      const rps = Array.isArray(passless.relyingParties) ? passless.relyingParties : [];
      els.passlessRpChips.innerHTML = "";
      if (rps.length === 0) {
        const empty = document.createElement("span");
        empty.className = "muted-text";
        empty.textContent = "No local FIDO2 credentials stored yet — enroll a USB security key below for offline/GFW-proof sign-in.";
        els.passlessRpChips.appendChild(empty);
      } else {
        for (const item of rps) {
          const chip = document.createElement("span");
          chip.className = "rp-chip";
          const nameSpan = document.createElement("span");
          nameSpan.textContent = String(item.rpId || "");
          const countSpan = document.createElement("span");
          countSpan.className = "rp-chip-count";
          countSpan.textContent = `×${Number(item.count || 0)}`;
          chip.appendChild(nameSpan);
          chip.appendChild(countSpan);
          els.passlessRpChips.appendChild(chip);
        }
      }
    }
  }

  function renderTpm(tpm, vault) {
    if (!tpm) return;
    const devOk = Boolean(tpm.devicePresent || tpm.tpmAvailable);
    const enrolled = Boolean(tpm.enrolled);
    const ksecOpen = Boolean(vault && vault.ksecretdUnlocked);

    els.tpmDevPill.textContent = `${tpm.tpmDevice || "/dev/tpmrm0"}: ${devOk ? "READY" : "ABSENT"}`;
    els.tpmKsecretPill.textContent = `ksecretd: ${ksecOpen ? "UNLOCKED" : "LOCKED"}`;
    els.tpmSealPill.textContent = `SEAL: ${enrolled ? "ENROLLED" : "NOT ENROLLED"}`;
    els.tpmFeedback.textContent = `${tpm.hierarchy || "ESYS_TR_RH_OWNER"} · bindPcr7=${Boolean(tpm.bindPcr7)}`;

    setTone(els.capTpm, enrolled ? "green" : "ice");
    els.capTpmText.textContent = enrolled
      ? "TPM 2.0 OWNER · SEALED (NO PCR 7)"
      : "TPM 2.0 OWNER · NO PCR 7";
  }

  function renderVault(vault) {
    if (!vault) return;
    els.vaultChromeCount.textContent = String(vault.chromeLoginCount ?? 0);
    els.vaultChromeStatus.textContent = vault.ksecretdUnlocked ? "PRIMARY · OPEN" : "PRIMARY · LOCKED";
    els.vaultPassCount.textContent = String(vault.passEntryCount ?? 0);
    els.vaultPassStatus.textContent = vault.passAvailable === false ? "FALLBACK · N/A" : "FALLBACK · READY";
    els.capVaultText.textContent = `PRIMARY: ${(vault.primary || "CHROME/KSECRETD").toUpperCase()} → ${(vault.fallback || "PASS").toUpperCase()}`;
  }

  function renderEscape(escape) {
    if (!escape) return;
    const escaped = Boolean(escape.escaped);
    if (escaped) {
      setTone(els.capEscape, "crimson");
      els.capEscapeText.textContent = "ESCAPE VALVE: ACTIVE (AUTO-AUTH OFF)";
      setTone(els.escapeCardTag, "crimson");
      els.escapeCardTag.textContent = "DISABLED";
      els.escapeToggleBtn.textContent = "RE-ENABLE AUTO-AUTH (CLEAR ESCAPE VALVE)";
      els.escapeToggleBtn.classList.remove("btn-crimson");
      els.escapeToggleBtn.classList.add("btn-green");
    } else {
      setTone(els.capEscape, "green");
      els.capEscapeText.textContent = "ESCAPE VALVE: ARMED";
      setTone(els.escapeCardTag, "green");
      els.escapeCardTag.textContent = "ARMED";
      els.escapeToggleBtn.textContent = "ACTIVATE ESCAPE VALVE (DISABLE AUTO-AUTH)";
      els.escapeToggleBtn.classList.remove("btn-green");
      els.escapeToggleBtn.classList.add("btn-crimson");
    }
  }

  function renderAudit(events) {
    const list = Array.isArray(events) ? events : [];
    els.auditCountBadge.textContent = `${list.length} EVENTS · 0 SECRET BYTES`;
    els.auditTbody.innerHTML = "";
    if (list.length === 0) {
      els.auditTbody.innerHTML = '<tr><td colspan="5" class="audit-empty">No non-secret activity recorded yet.</td></tr>';
      return;
    }
    for (const ev of list.slice(0, 20)) {
      const tr = document.createElement("tr");
      const cells = [
        ev.timestamp || ev.ts || "—",
        ev.event || ev.action || "—",
        ev.rpId || ev.domain || ev.target || "—",
        ev.source || ev.hierarchy || "hpos-auth",
        ev.verdict || ev.handle || ev.reason || ev.status || "ok",
      ];
      for (const val of cells) {
        const td = document.createElement("td");
        td.textContent = String(val);
        tr.appendChild(td);
      }
      els.auditTbody.appendChild(tr);
    }
  }

  async function loadState() {
    try {
      const data = await apiGet("/api/state");
      currentState = data;
      if (data.host) els.hostBadge.textContent = `HOST · ${data.host}`;
      renderAllowlist(data.allowlist);
      renderPassless(data.passless);
      renderVault(data.vault);
      renderTpm(data.tpmWallet, data.vault);
      renderEscape(data.escape);
      renderAudit(data.audit);
    } catch (err) {
      showToast(`Failed to load state: ${err.message}`, true);
    }
  }

  // Event listeners
  els.globalToggle.addEventListener("change", async () => {
    try {
      const resp = await apiPost("/api/allowlist/toggle-global", {
        unattendedEnabled: els.globalToggle.checked,
      });
      renderAllowlist(resp.allowlist);
      renderAudit(resp.audit);
      showToast(`Unattended passkeys ${els.globalToggle.checked ? "enabled" : "paused"}`);
    } catch (err) {
      els.globalToggle.checked = !els.globalToggle.checked;
      showToast(err.message, true);
    }
  });

  els.resetDefaultsBtn.addEventListener("click", async () => {
    try {
      const resp = await apiPost("/api/allowlist/reset-defaults", { keepCustom: true });
      renderAllowlist(resp.allowlist);
      renderAudit(resp.audit);
      showToast("Restored default HP / Microsoft / Google rules");
    } catch (err) {
      showToast(err.message, true);
    }
  });

  els.addDomainForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    const domain = els.addDomainInput.value.trim();
    if (!domain) return;
    try {
      const resp = await apiPost("/api/allowlist/upsert", {
        domain,
        group: els.addGroupSelect.value,
        includeSubdomains: els.addSubdomainsCheck.checked,
        enabled: true,
        allowRegistration: false,
      });
      els.addDomainInput.value = "";
      renderAllowlist(resp.allowlist);
      renderAudit(resp.audit);
      showToast(`Added ${domain} to passkey allowlist`);
    } catch (err) {
      showToast(err.message, true);
    }
  });

  els.testRpForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    const rpId = els.testRpInput.value.trim();
    if (!rpId) return;
    try {
      const resp = await apiPost("/api/allowlist/test", {
        rpId,
        isRegistration: els.testRegCheck.checked,
      });
      const v = resp.verdict || {};
      const allowed = Boolean(v.allowed || v.autoApprove);
      setTone(els.testVerdictBadge, allowed ? "green" : "gold");
      els.testVerdictBadge.textContent = allowed
        ? `ALLOW · ${v.matchedRule || v.reason || "MATCH"}`
        : `PROMPT · ${v.reason || "NOT ALLOWLISTED"}`;
    } catch (err) {
      setTone(els.testVerdictBadge, "crimson");
      els.testVerdictBadge.textContent = `ERROR · ${err.message}`;
    }
  });

  els.tpmSealForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    const pw = els.tpmPasswordInput.value;
    if (!pw) return;
    try {
      const resp = await apiPost("/api/tpm-wallet/seal", { password: pw });
      els.tpmPasswordInput.value = "";
      renderTpm(resp.tpmWallet, currentState && currentState.vault);
      renderAudit(resp.audit);
      showToast("Sealed KWallet password into TPM 2.0 Owner hierarchy");
    } catch (err) {
      els.tpmPasswordInput.value = "";
      showToast(err.message, true);
    }
  });

  els.tpmUnlockBtn.addEventListener("click", async () => {
    try {
      const resp = await apiPost("/api/tpm-wallet/unlock", {});
      renderTpm(resp.tpmWallet, currentState && currentState.vault);
      renderAudit(resp.audit);
      showToast(resp.result && resp.result.unlocked ? "ksecretd / KWallet unlocked via TPM 2.0" : "Auto-open checked");
    } catch (err) {
      showToast(err.message, true);
    }
  });

  els.tpmClearBtn.addEventListener("click", async () => {
    try {
      const resp = await apiPost("/api/tpm-wallet/clear", {});
      renderTpm(resp.tpmWallet, currentState && currentState.vault);
      renderAudit(resp.audit);
      showToast("Cleared TPM 2.0 wallet seal");
    } catch (err) {
      showToast(err.message, true);
    }
  });

  els.vaultLookupForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    const domain = els.vaultDomainInput.value.trim();
    if (!domain) return;
    try {
      const resp = await apiPost("/api/vault/lookup", { domain });
      const l = resp.lookup || {};
      if (l.found && l.handle) {
        els.vaultLookupResult.textContent = `FOUND (${l.source || "vault"}): ${l.handle} · user=${l.username || "—"}`;
      } else {
        els.vaultLookupResult.textContent = `NOT FOUND for ${domain} (0 secret bytes exposed)`;
      }
      renderAudit(resp.audit);
    } catch (err) {
      els.vaultLookupResult.textContent = `LOOKUP ERROR: ${err.message}`;
    }
  });

  els.escapeToggleBtn.addEventListener("click", async () => {
    const currentlyEscaped = Boolean(currentState && currentState.escape && currentState.escape.escaped);
    try {
      const resp = await apiPost("/api/escape", { disabled: !currentlyEscaped });
      if (currentState) currentState.escape = resp.escape;
      renderEscape(resp.escape);
      renderAudit(resp.audit);
      showToast(!currentlyEscaped ? "Escape Valve activated — auto-auth disabled" : "Auto-auth re-enabled");
    } catch (err) {
      showToast(err.message, true);
    }
  });

  els.refreshStateBtn.addEventListener("click", loadState);

  document.querySelectorAll("[data-enroll-target]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const targetId = btn.getAttribute("data-enroll-target") || "";
      if (!targetId) return;
      try {
        const resp = await apiPost("/api/passless/enroll-open", { targetId });
        const enr = resp.enrollment || {};
        renderAudit(resp.audit);
        if (enr.launched) {
          showToast(`Opened ${enr.label || targetId} in Chrome — choose USB security key (HP-OS Passkeys)`);
        } else {
          showToast(`Enrollment URL: ${enr.url || targetId}`, true);
        }
      } catch (err) {
        showToast(err.message, true);
      }
    });
  });

  document.querySelectorAll("[data-copy-cmd]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const cmd = btn.getAttribute("data-copy-cmd") || "";
      try {
        await navigator.clipboard.writeText(cmd);
        showToast(`Copied: ${cmd}`);
      } catch (_) {
        showToast(cmd);
      }
    });
  });

  // HarmonyOS 7 Pointer-Following Specular Light (光随指动)
  document.querySelectorAll(".specular-card").forEach((card) => {
    card.addEventListener("pointermove", (e) => {
      const r = card.getBoundingClientRect();
      card.style.setProperty("--mx", `${e.clientX - r.left}px`);
      card.style.setProperty("--my", `${e.clientY - r.top}px`);
    });
  });

  loadState();
})();
