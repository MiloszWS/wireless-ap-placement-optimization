$python = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python)) {
    Write-Error 'The repository .venv is missing. Install the project as described in README.md.'
    exit 1
}

& $python -c 'from wapopt_gui.app import main; main()' @args
exit $LASTEXITCODE
