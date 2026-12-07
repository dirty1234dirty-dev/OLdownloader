# OLdownloader 遠端載荷（Cloudflare R2 + Worker）

launcher（`dist-launcher/OLdownloader.exe`）本身**不含應用程式碼**。它先驗卡號，
再向這個 Worker 取得「短效下載連結 + AES 金鑰」，把加密的應用封包下載、解密後執行。
檔案放在 **Cloudflare R2**（不是你的 VPS），且**只有有效卡號才拿得到金鑰**。

## 一次性部署

```bash
# 1. Cloudflare 登入（需要 Node）
npm i -g wrangler
wrangler login

# 2. 建 R2 bucket
wrangler r2 bucket create oldl-bundles

# 3. 產生 AES 金鑰與下載簽章密鑰（各自 64 hex / 隨機長字串）
python -c "import secrets;print(secrets.token_hex(32))"        # -> BUNDLE_KEY
python -c "import secrets;print(secrets.token_urlsafe(48))"    # -> DOWNLOAD_SECRET

# 4. 打包應用封包（用同一把 BUNDLE_KEY），記下輸出的 plain sha256
cd 單獨下載器/OLdownloader
python build/build_bundle.py --key <BUNDLE_KEY> --extra extension
#   -> build/bundle/olapp.bin ; 印出 plain sha256 / blob sha256

# 5. 上傳封包到 R2
wrangler r2 object put oldl-bundles/olapp.bin --file build/bundle/olapp.bin

# 6. 設定 Worker secrets
cd deploy/cloudflare
wrangler secret put LICENSE_SERVER      # https://olithm.eu.cc
wrangler secret put LICENSE_SIGN_KEY    # 後台 configs.license_sign_key（64 hex）
wrangler secret put BUNDLE_KEY          # 步驟 3 的 BUNDLE_KEY
wrangler secret put DOWNLOAD_SECRET     # 步驟 3 的 DOWNLOAD_SECRET
wrangler secret put BUNDLE_SHA256       # 步驟 4 印出的 plain sha256

# 7. 部署 Worker
wrangler deploy
#   -> https://oldl-bundle.<你的帳號>.workers.dev
```

## 收尾

把 Worker 網址填進來源後重建 launcher：

- `oldl_boot/config.py` → `BUNDLE_WORKER = "https://oldl-bundle.<account>.workers.dev"`
- `python build/build_launcher.py`

之後散佈 `dist-launcher/OLdownloader.exe` 即可。更新應用時只要重跑
`build_bundle.py`（可用新金鑰）→ 上傳 R2 → 更新 Worker 的 `BUNDLE_KEY`/`BUNDLE_SHA256`
與 `config.BUNDLE_VERSION`，使用者下次啟動即抓到新版。

## 安全性說明（務實）
- 沒有有效卡號 → Worker 不給金鑰 → 就算 R2 檔名外流也解不開。
- 但金鑰對所有使用者相同：**任一付費用戶洩漏金鑰＋封包即等於洩漏**。要提高門檻可改為
  「每張卡一把金鑰 / 每卡重新加密」，但那需要為每個版本產生多份封包，成本較高。
- 封包解密後仍是 Python `.pyc`（記憶體中），仍可被逆向；本機制主要阻擋「沒有卡號就取得完整程式」。
- Worker 會驗證授權伺服器回應的 HMAC 簽章（用 `LICENSE_SIGN_KEY`），避免假伺服器。
