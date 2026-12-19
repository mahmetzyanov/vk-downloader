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
$shortcuts = Get-ChildItem ([Environment]::GetFolderPath('Programs') + '\VK Downloader\*.lnk')
if ($shortcuts.Count -ne 2) { throw 'Missing shortcuts' }
$shell = New-Object -ComObject WScript.Shell
foreach ($link in $shortcuts) {
    $shortcut = $shell.CreateShortcut($link.FullName)
    $p = Start-Process $shortcut.TargetPath -ArgumentList $shortcut.Arguments -PassThru
    try {
        for ($i=0; $i -lt 60; $i++) {
            Start-Sleep -Milliseconds 250
            $p.Refresh()
            if ($p.HasExited) { throw "Window closed: $link" }
            if ($p.MainWindowTitle -eq 'Видео VK') { break }
        }
        if ($p.MainWindowTitle -ne 'Видео VK') { throw "No Tk window: $link" }
        if (!$p.CloseMainWindow() -or !$p.WaitForExit(10000)) { throw 'Window did not close' }
        if ($p.ExitCode) { throw 'Application failed' }
    } finally {
        if (!$p.HasExited) { $p.Kill() }
    }
}
$remove = Start-Process "$target/unins000.exe" -ArgumentList '/VERYSILENT /NORESTART' -Wait -PassThru
if ($remove.ExitCode -or (Test-Path "$target/vk_video.py")) { throw 'Uninstall failed' }
if (!(Test-Path "$env:XDG_CONFIG_HOME/vk-downloader/config.json")) { throw 'Missing user settings' }
