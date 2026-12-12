# Request text arrives as JSON on stdin, never as PowerShell source.
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
Add-Type -AssemblyName System.Windows.Forms
$data = [Console]::In.ReadToEnd() | ConvertFrom-Json
if (-not $data.canApprove) {
    [void][System.Windows.Forms.MessageBox]::Show($data.text, 'Agentbox | HOST approval', 'OK', 'Information')
    'Later'
    exit 0
}
$text = $data.text + "`n`nYes = approve once; No = deny; Cancel = review later."
$result = [System.Windows.Forms.MessageBox]::Show($text, 'Agentbox | HOST approval', 'YesNoCancel', 'Warning', 'Button2')
switch ($result.ToString()) {
    'Yes' { 'Approve' }
    'No' { 'Deny' }
    default { 'Later' }
}
