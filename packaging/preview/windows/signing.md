# Configure local Windows preview signing

From a PowerShell session under the Windows account that will run Crossglide, create a code-signing certificate for this preview. The private key stays in the current user's personal store. Windows uses the public certificate to validate the locally produced executable and MSI. The independently pinned SSH owner key authorizes the source before either signing operation.

```powershell
$cert = New-SelfSignedCertificate -Type CodeSigningCert -Subject 'CN=Crossglide Personal Preview' -CertStoreLocation Cert:\CurrentUser\My -KeyExportPolicy NonExportable -NotAfter (Get-Date).AddYears(2)
$public = Export-Certificate -Cert $cert -FilePath "$env:TEMP\crossglide-personal-$($cert.Thumbprint).cer"
Import-Certificate -FilePath $public.FullName -CertStoreLocation Cert:\CurrentUser\Root
Remove-Item -LiteralPath $public.FullName
$env:DOTNET_ROLL_FORWARD = 'Major'
$env:CROSSGLIDE_PREVIEW_SIGN_THUMBPRINT = $cert.Thumbprint
$cert.Thumbprint
```

Confirm the Windows root trust prompt for the certificate you just created. This trusts code signed by that private key for your account. Keep the displayed thumbprint. In each later PowerShell session that prepares an update, select the same certificate and configure WiX:

```powershell
$env:CROSSGLIDE_PREVIEW_SIGN_THUMBPRINT = '<local personal preview certificate thumbprint>'
$env:DOTNET_ROLL_FORWARD = 'Major'
```

The preview helper supplies that thumbprint and omits timestamping when invoking the approved checkout's locked release packager. The packager signs the executable and MSI. Before staging, the helper checks that Windows validates the MSI and identifies the selected certificate as its signer. Keep the certificate trusted while its MSIs are in use for installation or recovery. Set up a new local certificate before the old one expires.
