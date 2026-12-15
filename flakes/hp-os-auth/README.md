# HP-OS Passkeys & Vault (`hp-os-auth`)

`hp-os-auth` adds unattended FIDO2/WebAuthn passkey allowlisting for `passless`, a zero-plaintext Chrome/`ksecretd` -> `pass` credential vault chain, TPM 2.0 Owner-hierarchy auto-unlock for KWallet/`ksecretd` (never bound to PCR 7), and a three-tier Escape Valve.

## Safety Invariants

1. **Zero PAM Lockout:** `hp-os-auth` never modifies `security.pam.services.*`. Login, `sudo`, and SSH remain unchanged.
2. **Zero PCR 7 Binding:** TPM 2.0 sealing uses `ESYS_TR_RH_OWNER` (`bindPcr7 = false`). Kernel, BIOS, and NixOS updates never invalidate sealed wallet keys.
3. **Zero Secret Exposure:** Vault lookups return opaque `cred://...` handles. Plaintext passwords are never written to audit logs, API responses, or agent output.
4. **Live Reload (`0 ms`):** `passless` watches `~/.config/hpos-auth/allowlist.json` (mode `0600`). Rule changes take effect immediately without restarting `passless.service`.

## 1. Using the GUI (`hp-os-auth-center`)

Launch **HP-OS Passkeys & Vault** from the desktop app launcher or terminal:

```bash
hp-os-auth-center
```

The Control Center provides five panels:

1. **Unattended Passkey Allowlist Manager:**
   - Toggle **Unattended Passkey Sign-In** globally or per domain.
   - Pre-seeded with 13 default relying-party domains across **HP** (`hp.com`, `hpe.com`, `hpconsumertests.com`, `pingone.com`), **Microsoft** (`microsoft.com`, `microsoftonline.com`, `live.com`, `office.com`, `microsoft365.com`, `sharepoint.com`), and **Google** (`google.com`, `gmail.com`, `youtube.com`).
   - Add custom domains (for example `workday.com`) with optional `*.subdomains` matching.
   - Use **Dry-Run RP Policy Tester** to verify whether a relying party (such as `login.ext.hp.com`) auto-approves or prompts. Passkey registration (`MakeCredential`) always prompts unless explicitly enabled per rule.
2. **TPM 2.0 Auto-Open (`ksecretd` / KWallet):**
   - Enter your KDE Wallet password once and click **SEAL TO TPM** to bind the 56-byte PBKDF2-SHA512 hash to `/dev/tpmrm0` under `ESYS_TR_RH_OWNER`.
   - Click **TEST AUTO-OPEN** to verify silent D-Bus `pamOpen` unlock.
   - Click **CLEAR SEAL** to remove the sealed TPM blobs at any time.
3. **Password Vault Chain (`1. Chrome/ksecretd -> 2. pass`):**
   - Shows live counts of Chrome saved logins and `pass` entries.
   - Test opaque `cred://` lookups for any domain without exposing secret bytes.
4. **Emergency Escape Valve & Reboot Recovery:**
   - One-click **ACTIVATE ESCAPE VALVE (DISABLE AUTO-AUTH)** immediately stops unattended passkey auto-approval, TPM auto-unlock, and vault auto-fill.
5. **Recent Non-Secret Activity Log:**
   - Displays scrubbed JSONL audit events (`~/.local/state/hpos-auth/audit.jsonl`).

## 2. Using the CLI (`hp-os-auth` and `hp-os-auth-escape`)

### Check Overall Status
```bash
hp-os-auth status
hp-os-auth status --json
```

### Manage Passkey Allowlist Rules
```bash
# List all rules
hp-os-auth allowlist list --json

# Add a domain (matches *.workday.com by default; assertion-only)
hp-os-auth allowlist add workday.com --group HP

# Add an exact-match domain without subdomains
hp-os-auth allowlist add auth.example.com --no-subdomains

# Remove a domain
hp-os-auth allowlist remove workday.com

# Dry-run test a relying party ID
hp-os-auth allowlist check login.microsoftonline.com
hp-os-auth allowlist check login.microsoftonline.com --registration
```

### Seal or Unlock KWallet via TPM 2.0 (One-Time Setup)
```bash
# Interactive password prompt -> seals 56-byte KDE Wallet hash to TPM 2.0 Owner hierarchy
hp-os-auth seal-wallet

# Test silent unlock (always exits 0 unless --strict is passed)
hp-os-auth unlock-wallet
hp-os-auth unlock-wallet --strict

# Remove TPM sealed blobs
hp-os-auth clear-wallet-seal
```

### Vault Lookup & Audit Log
```bash
hp-os-auth lookup --domain login.microsoftonline.com
hp-os-auth audit --limit 25
```

## 3. Emergency Escape Valve (Three Independent Tiers)

If unattended passkey approval or TPM auto-unlock ever needs to be bypassed immediately:

1. **GUI / CLI / SSH (Instant, No Reboot):**
   ```bash
   hp-os-auth-escape disable
   # Re-enable later:
   hp-os-auth-escape enable
   ```
   Creates `~/.config/hpos-auth/DISABLED` (or `/var/lib/hpos-auth/DISABLED` when run as root). Both `passless` and `hpos-tpm-wallet-unlock.service` stop auto-auth immediately.
2. **Boot Menu (`systemd-boot`, Zero Overhead):**
   Select **`NixOS (SAFE AUTH ESCAPE - hpos.auth=off)`** at boot. Appends `hpos.auth=off` to the kernel command line, disabling auto-auth for that boot.
3. **NixOS Generation Rollback:**
   ```bash
   sudo nixos-rebuild switch --rollback
   ```

## 4. Declarative NixOS + Home Manager Wiring

```nix
# NixOS host module
services.hpOsAuth = {
  enable = true;
  user = "jonathan";
  # Optional defaults:
  # enableTpmWalletAutoUnlock = true;
  # enableBootEscapeEntry = true;
  # bindPcr7 = false; # Hard compile-time assertion forbids true
};

# Home Manager user module
programs.hpOsAuth = {
  enable = true;
  enableTpmWalletAutoUnlock = true;
  integratePassless = true;
};
```
