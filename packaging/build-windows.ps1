# Run with PowerShell 7, Python 3.12 x64, uv and Inno Setup 6.
$ErrorActionPreference = 'Stop'
Set-Location "$PSScriptRoot/.."
$base = python -I -c "import sys, struct, tkinter; assert sys.version_info[:2] == (3,12) and struct.calcsize('P') == 8; print(sys.base_prefix)"
if ($LASTEXITCODE) { throw 'Python 3.12 x64 with Tk is required' }
$app = Join-Path $PWD 'build/windows'
$runtime = Join-Path $app 'runtime'
if (Test-Path $app) { throw 'Use a clean build/windows directory' }
New-Item -ItemType Directory -Path $runtime -Force | Out-Null
Copy-Item vk_video.py, LICENSE, packaging/vk-downloader.cmd -Destination $app
Copy-Item "$base/python.exe", "$base/pythonw.exe", "$base/*.dll", "$base/LICENSE.txt" -Destination $runtime
foreach ($name in 'Lib', 'DLLs', 'tcl') {
    robocopy "$base/$name" "$runtime/$name" /E /XD __pycache__ site-packages test tests ensurepip idlelib /XF *.pyc *.pdb /NFL /NDL /NJH /NJS /NP
    if ($LASTEXITCODE -ge 8) { throw "Unable to copy $name" }
}
# Isolate imports from other Python installations and the working directory.
@('Lib','DLLs','packages','..') | Set-Content "$runtime/python312._pth" -Encoding ascii
uv pip install --python "$base/python.exe" --target "$runtime/packages" --link-mode copy --only-binary :all: yt-dlp==2026.12.12 truststore==0.10.5
if ($LASTEXITCODE) { throw 'Cannot install dependencies' }
Remove-Item "$runtime/packages/.lock" -Force -ErrorAction SilentlyContinue
$compiler = "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe"
if (!(Test-Path $compiler)) { $compiler = (Get-Command ISCC.exe).Source }
& $compiler /Qp packaging/windows.iss
if ($LASTEXITCODE) { throw 'Inno Setup failed' }
