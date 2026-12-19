[Setup]
AppId=mahmetzyanov.vk-downloader
AppName=VK Downloader
AppVersion=1.1.0-rc1
AppPublisher=VK Downloader
AppPublisherURL=https://github.com/mahmetzyanov/vk-downloader
DefaultDirName={localappdata}\Programs\VK Downloader
DefaultGroupName=VK Downloader
PrivilegesRequired=lowest
MinVersion=10.0
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=..\dist
OutputBaseFilename=VK-Downloader-1.1.0-rc1-win-x64
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
DisableProgramGroupPage=yes
UninstallDisplayIcon={app}\runtime\pythonw.exe

[Languages]
Name: "ru"; MessagesFile: "compiler:Languages\Russian.isl"

[Tasks]
Name: "desktopicon"; Description: "Создать ярлык на рабочем столе"; Flags: unchecked

[Files]
Source: "..\build\windows\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\Видео VK"; Filename: "{app}\runtime\pythonw.exe"; Parameters: "-B ""{app}\vk_video.py"""; WorkingDir: "{app}"
Name: "{group}\Видео VK — компактное окно"; Filename: "{app}\runtime\pythonw.exe"; Parameters: "-B ""{app}\vk_video.py"" --minimal"; WorkingDir: "{app}"
Name: "{userdesktop}\Видео VK"; Filename: "{app}\runtime\pythonw.exe"; Parameters: "-B ""{app}\vk_video.py"""; WorkingDir: "{app}"; Tasks: desktopicon

[Run]
Filename: "{localappdata}\Microsoft\WindowsApps\winget.exe"; Parameters: "install --id Gyan.FFmpeg --exact --source winget --scope user"; Description: "Установить FFmpeg через WinGet (потребуется интернет)"; Flags: postinstall unchecked skipifsilent; Check: OfferFFmpeg
Filename: "{app}\runtime\pythonw.exe"; Parameters: "-B ""{app}\vk_video.py"""; WorkingDir: "{app}"; Description: "Запустить Видео VK"; Flags: postinstall nowait skipifsilent

[Code]
function OfferFFmpeg: Boolean;
begin
  Result := (FileSearch('ffmpeg.exe', GetEnv('PATH')) = '') and
    FileExists(ExpandConstant('{localappdata}\Microsoft\WindowsApps\winget.exe'));
end;
