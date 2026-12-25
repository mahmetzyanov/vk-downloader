# Exercise the installed application outside the repository and without uv or system Python.
$ErrorActionPreference = 'Stop'
$setup = (Get-Item "$PSScriptRoot/../dist/VK-Downloader-*-win-x64.exe").FullName
$target = Join-Path $env:RUNNER_TEMP 'VK Downloader Test'
$install = Start-Process $setup -ArgumentList "/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /DIR=`"$target`"" -Wait -PassThru
if ($install.ExitCode) { throw "Setup failed: $($install.ExitCode)" }
Set-Location $env:RUNNER_TEMP
$env:PATH = "$env:SystemRoot\System32;$env:SystemRoot"
$env:XDG_CONFIG_HOME = Join-Path $env:RUNNER_TEMP 'config'
& "$target/vk-downloader.cmd" --help
if ($LASTEXITCODE) { throw 'CLI failed' }
# Reuse the local HTTP fixture to check downloads with the installed runtime.
& "$target/runtime/python.exe" -B -m unittest discover -s "$PSScriptRoot/../tests" -p test_control.py -v
if ($LASTEXITCODE) { throw "Installed download tests failed" }
$shortcuts = Get-ChildItem ([Environment]::GetFolderPath('Programs') + '\VK Downloader\*.lnk')
if ($shortcuts.Count -ne 2) { throw 'Missing shortcuts' }
# Ask Windows to resolve the actual Unicode Start menu links.
$seen = @()
foreach ($link in $shortcuts) {
    Write-Host "Launching $($link.FullName)"
    Start-Process -FilePath $link.FullName
    $p = $null
    for ($i=0; $i -lt 40; $i++) {
        Start-Sleep -Milliseconds 250
        $p = Get-Process pythonw -ErrorAction SilentlyContinue | Where-Object Path -eq "$target\runtime\pythonw.exe"
        if ($p) { break }
    }
    if (!$p) {
        & "$target/runtime/python.exe" -B -c "import tkinter, vk_video; root=tkinter.Tk(); vk_video.Window(root); root.update(); root.destroy()"
        throw "No installed pythonw process for $link"
    }
    try {
        for ($i=0; $i -lt 60; $i++) {
            Start-Sleep -Milliseconds 250
            $p.Refresh()
            if ($p.HasExited) { throw "Window closed: $link" }
            if ($p.MainWindowTitle -eq 'Видео VK и RUTUBE') { break }
        }
        if ($p.MainWindowTitle -ne 'Видео VK и RUTUBE') { throw "No Tk window: $link" }
        $seen += ($p.CommandLine -match '--minimal')
        if (!$p.CloseMainWindow() -or !$p.WaitForExit(10000)) { throw 'Window did not close' }
        if ($p.ExitCode) { throw 'Application failed' }
    } finally {
        if (!$p.HasExited) { $p.Kill() }
    }
}
if (($seen | Select-Object -Unique).Count -ne 2) { throw 'Shortcut modes are identical' }
$remove = Start-Process "$target/unins000.exe" -ArgumentList '/VERYSILENT /NORESTART' -Wait -PassThru
if ($remove.ExitCode -or (Test-Path "$target/vk_video.py")) { throw 'Uninstall failed' }
if (!(Test-Path "$env:XDG_CONFIG_HOME/vk-downloader/config.json")) { throw 'Missing user settings' }
