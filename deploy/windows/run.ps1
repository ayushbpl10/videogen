param([Parameter(ValueFromRemainingArguments = $true)] $Args)
$root = "__INSTALL_DIR__"
$env:ENV_FILE = "$root\.env"
$env:DATA_DIR = "$root\data"
$env:TOPICS_FILE = "$root\topics.yaml"
$env:CARTOON_TOPICS_FILE = "$root\cartoons.yaml"
$env:OPENREELS_DIR = "$root\openreels"
$env:NODE_BIN = (Get-Command node).Source
$env:Path = "$root\bin;$root\venv\Scripts;$env:Path"
$env:PYTHONPATH = "$root\app"
$env:PYTHONUNBUFFERED = "1"
if (-not $Args) { $Args = @("serve") }
$py = "$root\venv\Scripts\python.exe"
if ($Args[0] -eq "serve") {
  & $py -m videogen @Args 2>&1 | Tee-Object -FilePath "$root\logs\videogen.log" -Append
} else {
  & $py -m videogen @Args
}
exit $LASTEXITCODE
