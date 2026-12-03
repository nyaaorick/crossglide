#!/usr/bin/env bash
# Import the caller's release identity and notarization profile on the disposable Mac runner.
set -euo pipefail
umask 077
[[ "$FIXTURE" != true ]]
: "${DEVELOPER_ID_P12:?Developer ID PKCS#12 required}" "${DEVELOPER_ID_PASSWORD:?PKCS#12 password required}"
: "${NOTARY_KEY_P8:?Notary API key required}" "${NOTARY_KEY_ID:?Notary key ID required}" "${NOTARY_ISSUER:?Notary issuer required}"
[[ "$DEVELOPER_ID_IDENTITY" =~ ^[a-fA-F0-9]{40}$ ]]
identity=$(printf '%s' "$DEVELOPER_ID_IDENTITY" | tr '[:lower:]' '[:upper:]')
keychain="$RUNNER_TEMP/crossglide-signing.keychain-db"
work=$(mktemp -d "$RUNNER_TEMP/crossglide-credentials.XXXXXXXX")
trap 'rm -rf "$work"' EXIT
password=$(openssl rand -hex 32)
printf '%s' "$DEVELOPER_ID_P12" | base64 -D > "$work/identity.p12"
printf '%s' "$NOTARY_KEY_P8" | base64 -D > "$work/notary.p8"

security create-keychain -p "$password" "$keychain"
security set-keychain-settings -lut 21600 "$keychain"
security unlock-keychain -p "$password" "$keychain"
security import "$work/identity.p12" -k "$keychain" -P "$DEVELOPER_ID_PASSWORD" -T /usr/bin/codesign
security set-key-partition-list -S apple-tool:,apple:,codesign: -s -k "$password" "$keychain" >/dev/null
security list-keychains -d user -s "$keychain" "$HOME/Library/Keychains/login.keychain-db"
security find-identity -p codesigning -v "$keychain" | grep -Fq "$identity"
xcrun notarytool store-credentials crossglide-release --keychain "$keychain" \
  --key "$work/notary.p8" --key-id "$NOTARY_KEY_ID" --issuer "$NOTARY_ISSUER"

{
  echo "CROSSGLIDE_SIGN_IDENTITY=$identity"
  echo "CROSSGLIDE_NOTARY_PROFILE=crossglide-release"
  echo "CROSSGLIDE_NOTARY_KEYCHAIN=$keychain"
} >> "$GITHUB_ENV"
