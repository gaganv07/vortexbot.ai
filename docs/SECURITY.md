# Security & Execution Firewall

## Five Permanent Execution Locks
1. `HARD_DISARMED = True`
2. `SHADOW_ONLY = True`
3. `ORDER_EXECUTION_ENABLED = False`
4. `LIVE_TRADING_ENABLED = False`
5. `STAGE2_PERMANENTLY_DISARMED = True`

## Credential & GitHub Hygiene
- `.gitignore` excludes `.env`, `*.env`, `.env.*` (except `.env.example`), `accounts.json`, `*.db`, `logs/`, `data/lake/`, and generated artifacts.
- `MultiAccountRegistry.from_json_file()` rejects any `accounts.json` containing plaintext `password` values; passwords must be supplied via `password_env_var`.
- `AccountProfile.to_safe_dict()` masks all passwords via `mask_credential()`.
