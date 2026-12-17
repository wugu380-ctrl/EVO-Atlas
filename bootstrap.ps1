[CmdletBinding()]
param(
    [switch]$Installer,
    [string]$Model,
    [string]$Python
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

function Invoke-AtlasPython {
    & $script:venvPython -B -X utf8 @args
    if ($LASTEXITCODE -ne 0) { throw "Python step failed ($LASTEXITCODE)" }
}

Push-Location -LiteralPath $PSScriptRoot
try {
    $venvPython = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
    if (-not (Test-Path -LiteralPath $venvPython -PathType Leaf)) {
        if ($Python) {
            & $Python -m venv .venv
        } else {
            & py -3.12 -m venv .venv
        }
        if ($LASTEXITCODE -ne 0) { throw 'Expected CPython 3.12 x64 with Tcl/Tk.' }
    }
    Invoke-AtlasPython -c "import sys,tkinter; assert sys.version_info[:2]==(3,12) and sys.maxsize>2**32"
    Invoke-AtlasPython -m pip install --only-binary=:all: -r requirements.txt
    Invoke-AtlasPython -m pip install --only-binary=:all: --no-deps -r requirements-capture.txt
    Invoke-AtlasPython -c "import numpy,scipy,cv2,windows_capture; print('Runtime imports OK')"
    Invoke-AtlasPython -m unittest discover -s tests
    if ($Installer) {
        Invoke-AtlasPython -m pip install --only-binary=:all: -r requirements-build.txt
        if ($Model) {
            Invoke-AtlasPython build.py --installer --model $Model
        } else {
            Invoke-AtlasPython build.py --installer
        }
    } elseif ($Model) {
        throw 'Use -Model with -Installer. For a source launch put yolox_tiny.onnx in client.'
    }
    Write-Output 'Offline demo: .\.venv\Scripts\python.exe -B -X utf8 client\copilot.py --demo'
} finally {
    Pop-Location
}
