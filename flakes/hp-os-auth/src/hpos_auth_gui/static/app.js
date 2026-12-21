(() => {
  "use strict";

  const csrfMeta = document.querySelector('meta[name="hpos-csrf"]');
  const csrfToken = csrfMeta ? csrfMeta.getAttribute("content") || "" : "";
  const THEME_STORAGE_KEY = "hpos-auth-theme";

  const els = {
    hostBadge: document.getElementById("host-badge"),
    themeToggleBtn: document.getElementById("theme-toggle-btn"),
    themeToggleText: document.getElementById("theme-toggle-text"),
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
    // HarmonyOS Vault Sync surface
    harmonyPhoneBadge: document.getElementById("harmony-phone-badge"),
    harmonyGitPill: document.getElementById("harmony-git-pill"),
    harmonyVaultCountPill: document.getElementById("harmony-vault-count-pill"),
    harmonyRecipientsPill: document.getElementById("harmony-recipients-pill"),
    vaultSyncLocalBtn: document.getElementById("vault-sync-local-btn"),
    vaultSyncPushBtn: document.getElementById("vault-sync-push-btn"),
    harmonySyncResult: document.getElementById("harmony-sync-result"),
    harmonyEnrollForm: document.getElementById("harmony-enroll-form"),
    harmonyRecipientName: document.getElementById("harmony-recipient-name"),
    harmonyRecipientPubkey: document.getElementById("harmony-recipient-pubkey"),
    harmonyEnrollPushCheck: document.getElementById("harmony-enroll-push-check"),
    // TOTP Authenticator surface
    totpCountBadge: document.getElementById("totp-count-badge"),
    totpAddForm: document.getElementById("totp-add-form"),
    totpDomainInput: document.getElementById("totp-domain-input"),
    totpAccountInput: document.getElementById("totp-account-input"),
    totpSecretInput: document.getElementById("totp-secret-input"),
    totpEntriesList: document.getElementById("totp-entries-list"),
    // Password Sync Rotation surface
    pwOssStackTag: document.getElementById("pw-oss-stack-tag"),
    pwOsHashPill: document.getElementById("pw-os-hash-pill"),
    pwWalletAgePill: document.getElementById("pw-wallet-age-pill"),
    pwTpmGuardPill: document.getElementById("pw-tpm-guard-pill"),
    pwRotateForm: document.getElementById("pw-rotate-form"),
    pwCurrentInput: document.getElementById("pw-current-input"),
    pwNewInput: document.getElementById("pw-new-input"),
    pwConfirmInput: document.getElementById("pw-confirm-input"),
    pwUpdateAgenixCheck: document.getElementById("pw-update-agenix-check"),
    pwVerifyTpmCheck: document.getElementById("pw-verify-tpm-check"),
    pwStepsBadges: document.getElementById("pw-steps-badges"),
    pwActivationCmd: document.getElementById("pw-activation-cmd"),
    pwCopyCmdBtn: document.getElementById("pw-copy-cmd-btn"),
    // Escape & Audit
    escapeCardTag: document.getElementById("escape-card-tag"),
    escapeToggleBtn: document.getElementById("escape-toggle-btn"),
    auditCountBadge: document.getElementById("audit-count-badge"),
    auditTbody: document.getElementById("audit-tbody"),
    statusToast: document.getElementById("status-toast"),
    refreshStateBtn: document.getElementById("refresh-state-btn"),
  };

  let currentState = null;
  // Active ephemeral TOTP code state keyed by "domain|account"
  const activeTotpCodes = new Map();
  let totpTickTimer = null;

  // --- HarmonyOS 7 Light / Dark Theme Management (?theme=light|dark + localStorage + prefers-color-scheme) ---
  function resolveInitialTheme() {
    try {
      const params = new URLSearchParams(window.location.search || "");
      const qTheme = (params.get("theme") || "").trim().toLowerCase();
      if (qTheme === "light" || qTheme === "dark") {
        try {
          window.localStorage.setItem(THEME_STORAGE_KEY, qTheme);
        } catch (_) {}
        return qTheme;
      }
    } catch (_) {}

    try {
      const saved = (window.localStorage.getItem(THEME_STORAGE_KEY) || "").trim().toLowerCase();
      if (saved === "light" || saved === "dark") {
        return saved;
      }
    } catch (_) {}

    if (window.matchMedia && window.matchMedia("(prefers-color-scheme: light)").matches) {
      return "light";
    }
    return "dark";
  }

  function applyTheme(theme) {
    const normalized = theme === "light" ? "light" : "dark";
    document.documentElement.setAttribute("data-theme", normalized);
    if (els.themeToggleText) {
      els.themeToggleText.textContent = normalized === "light" ? "LIGHT · 浅色" : "DARK · 深色";
    }
    if (els.themeToggleBtn) {
      els.themeToggleBtn.setAttribute("aria-pressed", normalized === "light" ? "true" : "false");
    }
  }

  applyTheme(resolveInitialTheme());

  if (els.themeToggleBtn) {
    els.themeToggleBtn.addEventListener("click", () => {
      const cur = document.documentElement.getAttribute("data-theme") === "light" ? "light" : "dark";
      const next = cur === "light" ? "dark" : "light";
      applyTheme(next);
      try {
        window.localStorage.setItem(THEME_STORAGE_KEY, next);
      } catch (_) {}
    });
  }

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

  function formatTotpDigits(codeStr) {
    const clean = String(codeStr || "").replace(/\s+/g, "");
    if (clean.length === 6) {
      return `${clean.slice(0, 3)} ${clean.slice(3)}`;
    }
    if (clean.length === 8) {
      return `${clean.slice(0, 4)} ${clean.slice(4)}`;
    }
    return clean;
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
        rmBtn.textContent = "DEL";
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
    const ksecOpen = Boolean((vault && vault.ksecretdUnlocked) || tpm.ksecretdOpen);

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

  function renderHarmonyVault(hv) {
    if (!hv || typeof hv !== "object") return;
    const gitRepo = Boolean(hv.gitRepo);
    const gitDirty = Boolean(hv.gitDirty);
    const vaultCnt = Number(hv.vaultEntryCount || 0);
    const totpCnt = Number(hv.totpEntryCount || 0);
    const fido2Cnt = Number(hv.fido2EntryCount || 0);
    const rawRecipients = Array.isArray(hv.recipients) && hv.recipients.length > 0
      ? hv.recipients
      : ["armstrong", "slazenger", "goran", "krickstein"];
    const recipientNames = rawRecipients
      .map((r) => (r && typeof r === "object" ? String(r.name || "") : String(r || "")))
      .filter(Boolean);
    const displayRecipients = recipientNames.length > 0
      ? recipientNames
      : ["armstrong", "slazenger", "goran", "krickstein"];
    const fpCount = Number(hv.fingerprintCount || displayRecipients.length);
    const phoneEnrolled = Boolean(hv.harmonyPhoneEnrolled);

    if (els.harmonyGitPill) {
      const gitState = !gitRepo ? "NO GIT REPO" : gitDirty ? "DIRTY · UNCOMMITTED" : "CLEAN · GIT READY";
      els.harmonyGitPill.textContent = `passless-store: ${gitState}`;
    }
    if (els.harmonyVaultCountPill) {
      els.harmonyVaultCountPill.textContent = `vault/: ${vaultCnt} · totp/: ${totpCnt} · fido2/: ${fido2Cnt}`;
    }
    if (els.harmonyRecipientsPill) {
      els.harmonyRecipientsPill.textContent = `recipients (${fpCount}): ${displayRecipients.join(" · ")}`;
    }
    if (els.harmonyPhoneBadge) {
      setTone(els.harmonyPhoneBadge, phoneEnrolled ? "green" : "gold");
      els.harmonyPhoneBadge.textContent = phoneEnrolled ? "HARMONY PHONE: ENROLLED" : "HARMONY PHONE: NOT ENROLLED";
    }
    if (els.harmonySyncResult && hv.lastSyncAt) {
      els.harmonySyncResult.textContent = `Last sync: ${hv.lastSyncAt} · wrote ${Number(hv.lastWrittenCount || 0)} encrypted .gpg entries (0 secret bytes exposed)`;
    }
  }

  function ensureTotpTicker() {
    if (totpTickTimer) return;
    totpTickTimer = window.setInterval(() => {
      if (activeTotpCodes.size === 0) {
        window.clearInterval(totpTickTimer);
        totpTickTimer = null;
        return;
      }
      const nowMs = Date.now();
      let needsRerender = false;
      for (const [key, info] of activeTotpCodes.entries()) {
        const remSec = Math.max(0, Math.ceil((info.expiresAtMs - nowMs) / 1000));
        if (remSec <= 0) {
          activeTotpCodes.delete(key);
          needsRerender = true;
        } else {
          const box = document.querySelector(`[data-totp-box="${CSS.escape(key)}"]`);
          if (box) {
            const lbl = box.querySelector(".totp-remaining-label");
            const fill = box.querySelector(".totp-countdown-fill");
            if (lbl) lbl.textContent = `EXPIRES IN ${remSec}s · AUTO-CLEAR`;
            if (fill) {
              const pct = Math.max(0, Math.min(100, (remSec / (info.period || 30)) * 100));
              fill.style.width = `${pct}%`;
            }
          }
        }
      }
      if (needsRerender && currentState && currentState.totp) {
        renderTotp(currentState.totp);
      }
    }, 1000);
  }

  function renderTotp(totp) {
    if (!totp || typeof totp !== "object") return;
    if (currentState) currentState.totp = totp;
    const entries = Array.isArray(totp.entries) ? totp.entries : [];
    const st = totp.status || totp;
    const count = Number(st.entryCount ?? entries.length);

    if (els.totpCountBadge) {
      setTone(els.totpCountBadge, count > 0 ? "green" : "ice");
      els.totpCountBadge.textContent = `${count} ENROLLED · 0 SEED BYTES EXPOSED`;
    }
    if (!els.totpEntriesList) return;
    els.totpEntriesList.innerHTML = "";

    if (entries.length === 0) {
      const empty = document.createElement("div");
      empty.className = "recessed-well muted-text font-mono";
      empty.textContent = "No TOTP authenticators enrolled yet. Add an otpauth://totp/... URI or Base32 secret above.";
      els.totpEntriesList.appendChild(empty);
      return;
    }

    const nowMs = Date.now();
    for (const entry of entries) {
      const domain = String(entry.domain || "");
      const account = String(entry.account || "");
      const handle = String(entry.handle || `otp://hpos/pass-otp/${domain}`);
      const entryKey = `${domain}|${account}`;

      const row = document.createElement("div");
      row.className = "totp-entry-row";

      const main = document.createElement("div");
      main.className = "totp-entry-main";

      const meta = document.createElement("div");
      meta.className = "totp-entry-meta";
      const domSpan = document.createElement("span");
      domSpan.className = "totp-domain-label font-mono";
      domSpan.textContent = domain;
      meta.appendChild(domSpan);

      if (account) {
        const acctSpan = document.createElement("span");
        acctSpan.className = "totp-account-label font-mono";
        acctSpan.textContent = `(${account})`;
        meta.appendChild(acctSpan);
      }

      const handleChip = document.createElement("span");
      handleChip.className = "rp-chip font-mono";
      handleChip.textContent = handle;
      meta.appendChild(handleChip);

      const controls = document.createElement("div");
      controls.className = "totp-entry-controls";

      const codeBtn = document.createElement("button");
      codeBtn.type = "button";
      codeBtn.className = "btn btn-ice btn-xs font-mono";
      codeBtn.textContent = "GET 6-DIGIT CODE";
      codeBtn.addEventListener("click", async () => {
        try {
          const resp = await apiPost("/api/totp/code", {
            domain,
            account: account || undefined,
          });
          const cr = resp.codeResult || {};
          const rawCode = String(cr.totpCode || "");
          const period = Number(cr.period || 30);
          const rem = Math.max(1, Number(cr.remainingSeconds || period));
          activeTotpCodes.set(entryKey, {
            code: rawCode,
            period,
            expiresAtMs: Date.now() + rem * 1000,
          });
          try {
            if (navigator.clipboard && rawCode) {
              await navigator.clipboard.writeText(rawCode);
              showToast(`Copied 6-digit TOTP code for ${domain} (expires in ${rem}s)`);
            } else {
              showToast(`Generated 6-digit TOTP code for ${domain}`);
            }
          } catch (_) {
            showToast(`Generated 6-digit TOTP code for ${domain}`);
          }
          renderTotp(totp);
          renderAudit(resp.audit);
          ensureTotpTicker();
        } catch (err) {
          showToast(err.message, true);
        }
      });

      const rmBtn = document.createElement("button");
      rmBtn.type = "button";
      rmBtn.className = "btn-remove-rule font-mono";
      rmBtn.textContent = "REMOVE";
      rmBtn.title = `Remove TOTP for ${domain}`;
      rmBtn.addEventListener("click", async () => {
        try {
          const resp = await apiPost("/api/totp/remove", {
            domain,
            account: account || undefined,
          });
          activeTotpCodes.delete(entryKey);
          renderTotp(resp.totp);
          renderAudit(resp.audit);
          showToast(`Removed TOTP entry for ${domain}`);
        } catch (err) {
          showToast(err.message, true);
        }
      });

      controls.appendChild(codeBtn);
      controls.appendChild(rmBtn);
      main.appendChild(meta);
      main.appendChild(controls);
      row.appendChild(main);

      const active = activeTotpCodes.get(entryKey);
      if (active && active.expiresAtMs > nowMs) {
        const remSec = Math.max(1, Math.ceil((active.expiresAtMs - nowMs) / 1000));
        const pct = Math.max(0, Math.min(100, (remSec / (active.period || 30)) * 100));
        const box = document.createElement("div");
        box.className = "totp-code-box font-mono";
        box.setAttribute("data-totp-box", entryKey);

        const top = document.createElement("div");
        top.className = "totp-code-top";
        const digitsEl = document.createElement("span");
        digitsEl.className = "totp-code-digits";
        digitsEl.textContent = formatTotpDigits(active.code);
        const remEl = document.createElement("span");
        remEl.className = "totp-remaining-label";
        remEl.textContent = `EXPIRES IN ${remSec}s · AUTO-CLEAR`;
        top.appendChild(digitsEl);
        top.appendChild(remEl);

        const track = document.createElement("div");
        track.className = "totp-countdown-track";
        const fill = document.createElement("div");
        fill.className = "totp-countdown-fill";
        fill.style.width = `${pct}%`;
        track.appendChild(fill);

        box.appendChild(top);
        box.appendChild(track);
        row.appendChild(box);
      }

      els.totpEntriesList.appendChild(row);
    }
  }

  function renderPasswordRotate(pr) {
    if (!pr || typeof pr !== "object") return;
    const osPath = (pr.osHashSecretPath || "jonathan-password-hash.age").split("/").pop();
    const walPath = (pr.walletSecretPath || `${pr.host || "armstrong"}-kwallet-password.age`).split("/").pop();
    const osOk = Boolean(pr.osHashSecretExists);
    const walOk = Boolean(pr.walletSecretExists);
    const tpmOk = Boolean(pr.tpmEnrolled);

    if (els.pwOssStackTag && Array.isArray(pr.ossStack) && pr.ossStack.length > 0) {
      els.pwOssStackTag.textContent = pr.ossStack.join(" · ");
    }
    if (els.pwOsHashPill) {
      els.pwOsHashPill.textContent = `${osPath}: ${osOk ? "READY" : "MISSING"}`;
    }
    if (els.pwWalletAgePill) {
      els.pwWalletAgePill.textContent = `${walPath}: ${walOk ? "READY" : "MISSING"}`;
    }
    if (els.pwTpmGuardPill) {
      els.pwTpmGuardPill.textContent = `TPM 2.0 Rollback Guard: ${tpmOk ? "ARMED" : "UNSEALED"}`;
    }
    if (els.pwActivationCmd && pr.activationCommand) {
      els.pwActivationCmd.textContent = String(pr.activationCommand);
    }
  }

  function renderRotationSteps(rotation) {
    if (!rotation || !els.pwStepsBadges) return;
    const steps = Array.isArray(rotation.steps) ? rotation.steps : [];
    if (steps.length > 0) {
      els.pwStepsBadges.innerHTML = "";
      for (const s of steps) {
        const chip = document.createElement("span");
        const state = s.skipped ? "SKIPPED" : s.ok !== false ? "OK" : "FAIL";
        chip.className = "rp-chip font-mono";
        chip.textContent = `${s.step || s.label || "step"}: ${state}`;
        els.pwStepsBadges.appendChild(chip);
      }
    }
    if (rotation.activationCommand && els.pwActivationCmd) {
      els.pwActivationCmd.textContent = String(rotation.activationCommand);
    }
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
      renderHarmonyVault(data.harmonyVault);
      renderTotp(data.totp);
      renderPasswordRotate(data.passwordRotate);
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
        ? `ALLOW · ${v.matchedRule || v.matchedDomain || v.reason || "MATCH"}`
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

  // HarmonyOS Vault Sync handlers
  async function triggerVaultSync(gitPush) {
    if (els.harmonySyncResult) {
      els.harmonySyncResult.textContent = gitPush
        ? "Syncing Chrome logins to passless-store and pushing encrypted .gpg entries..."
        : "Syncing Chrome logins to local fleet pass fallback...";
    }
    try {
      const resp = await apiPost("/api/vault/sync", { gitPush: Boolean(gitPush) });
      const sr = resp.syncResult || {};
      if (resp.vault) renderVault(resp.vault);
      if (resp.harmonyVault) renderHarmonyVault(resp.harmonyVault);
      renderAudit(resp.audit);
      const summary = `SYNC OK: wrote=${sr.writtenCount ?? 0}, unchanged=${sr.unchangedCount ?? 0}, recipients=${sr.recipientCount ?? 0}, pushed=${Boolean(sr.gitPushed)}`;
      if (els.harmonySyncResult) els.harmonySyncResult.textContent = summary;
      showToast(gitPush ? "Synced and pushed encrypted vault to HarmonyOS store" : "Synced Chrome logins to pass fallback");
    } catch (err) {
      if (els.harmonySyncResult) els.harmonySyncResult.textContent = `SYNC ERROR: ${err.message}`;
      showToast(err.message, true);
    }
  }

  if (els.vaultSyncLocalBtn) {
    els.vaultSyncLocalBtn.addEventListener("click", () => triggerVaultSync(false));
  }
  if (els.vaultSyncPushBtn) {
    els.vaultSyncPushBtn.addEventListener("click", () => triggerVaultSync(true));
  }

  if (els.harmonyEnrollForm) {
    els.harmonyEnrollForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      const name = (els.harmonyRecipientName.value || "").trim();
      const publicKeyArmor = (els.harmonyRecipientPubkey.value || "").trim();
      const gitPush = Boolean(els.harmonyEnrollPushCheck && els.harmonyEnrollPushCheck.checked);
      if (!name || !publicKeyArmor) return;
      try {
        const resp = await apiPost("/api/harmony-vault/enroll-recipient", {
          name,
          publicKeyArmor,
          gitPush,
        });
        els.harmonyRecipientName.value = "";
        els.harmonyRecipientPubkey.value = "";
        renderHarmonyVault(resp.harmonyVault);
        renderAudit(resp.audit);
        showToast(`Enrolled HarmonyOS recipient ${name}`);
      } catch (err) {
        showToast(err.message, true);
      }
    });
  }

  // TOTP Enrollment handler
  if (els.totpAddForm) {
    els.totpAddForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      const domain = (els.totpDomainInput.value || "").trim();
      const account = (els.totpAccountInput.value || "").trim();
      const secretOrUri = els.totpSecretInput.value || "";
      els.totpSecretInput.value = "";
      if (!domain || !secretOrUri.trim()) return;
      try {
        const resp = await apiPost("/api/totp/add", {
          domain,
          account,
          secretOrUri,
        });
        els.totpDomainInput.value = "";
        els.totpAccountInput.value = "";
        renderTotp(resp.totp);
        renderAudit(resp.audit);
        showToast(`Enrolled TOTP authenticator for ${domain}`);
      } catch (err) {
        showToast(err.message, true);
      }
    });
  }

  // Idiomatic Nix Password Sync Rotation handler
  if (els.pwRotateForm) {
    els.pwRotateForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      const currentPassword = els.pwCurrentInput.value || "";
      const newPassword = els.pwNewInput.value || "";
      const confirmPassword = els.pwConfirmInput.value || "";
      const updateAgenix = Boolean(els.pwUpdateAgenixCheck && els.pwUpdateAgenixCheck.checked);
      const verifyCurrent = Boolean(els.pwVerifyTpmCheck && els.pwVerifyTpmCheck.checked);

      els.pwCurrentInput.value = "";
      els.pwNewInput.value = "";
      els.pwConfirmInput.value = "";

      try {
        const resp = await apiPost("/api/password-rotate", {
          currentPassword,
          newPassword,
          confirmPassword,
          updateAgenix,
          updateTpm: true,
          verifyCurrent,
        });
        if (resp.tpmWallet) renderTpm(resp.tpmWallet, currentState && currentState.vault);
        if (resp.passwordRotate) renderPasswordRotate(resp.passwordRotate);
        if (resp.rotation) renderRotationSteps(resp.rotation);
        renderAudit(resp.audit);
        showToast("Rotated and synced OS yescrypt + KDE Wallet + TPM 2.0 seal");
      } catch (err) {
        showToast(err.message, true);
      }
    });
  }

  if (els.pwCopyCmdBtn && els.pwActivationCmd) {
    els.pwCopyCmdBtn.addEventListener("click", async () => {
      const cmd = els.pwActivationCmd.textContent || "";
      try {
        await navigator.clipboard.writeText(cmd);
        showToast(`Copied: ${cmd}`);
      } catch (_) {
        showToast(cmd);
      }
    });
  }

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
