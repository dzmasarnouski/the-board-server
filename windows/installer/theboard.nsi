; The Board Server — Windows setup (NSIS 3). Built by windows/installer/build.sh from one commit.
; The setup copies the source and nssm.exe to a temporary folder, asks for the public address and
; a backup folder (default C:\BoardBackup for a new board), then runs run-setup.ps1 -> install.ps1 in a visible PowerShell window.
; Unsigned: Windows SmartScreen asks once ("More info" -> "Run anyway").
Unicode true
!include "MUI2.nsh"
!include "nsDialogs.nsh"
!include "LogicLib.nsh"
!include "x64.nsh"

!ifndef VERSION
  !define VERSION "0.1.0"
!endif
!ifndef COMMIT
  !error "build with -DCOMMIT=<short commit>"
!endif
!ifndef PAYLOAD
  !error "build with -DPAYLOAD=<folder with src\ and tools\>"
!endif
!ifndef OUTFILE
  !define OUTFILE "TheBoardSetup-${VERSION}-${COMMIT}.exe"
!endif
!define UNKEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\TheBoardServer"
; The board lives here (default -Root of install.ps1), closed to ordinary users. The uninstaller must
; not be inside: Settings > Apps opens it without elevation, before the UAC question (journal 2466).
!define BOARDROOT "C:\TheBoard"
!define PS "$WINDIR\System32\WindowsPowerShell\v1.0\powershell.exe"
; A new board gets nightly backups unless the user empties the field (journal 2523).
!define DEFBACKUP "C:\BoardBackup"

Name "The Board Server ${VERSION}"
OutFile "${OUTFILE}"
InstallDir "$PROGRAMFILES64\The Board Server"   ; only the uninstaller
RequestExecutionLevel admin
ShowInstDetails show
ShowUninstDetails show
SetCompressor /SOLID lzma
VIProductVersion "${VERSION}.0"
VIAddVersionKey "ProductName" "The Board Server"
VIAddVersionKey "ProductVersion" "${VERSION} (${COMMIT})"
VIAddVersionKey "FileVersion" "${VERSION}"
VIAddVersionKey "FileDescription" "The Board Server setup"
VIAddVersionKey "LegalCopyright" "Apache License 2.0"

Var UrlField
Var BackupField
Var PublicUrl
Var TsRadio
Var OwnRadio
Var AddrArgs
Var BkArgs
Var BackupTo
Var SetupExit
Var HasTask

!define MUI_ABORTWARNING
!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_LICENSE "${PAYLOAD}/src/LICENSE"
Page custom SettingsPage SettingsLeave
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "English"

Function .onInit
  ${IfNot} ${RunningX64}
    MessageBox MB_ICONSTOP "The Board Server needs 64-bit Windows 10 or 11."
    Abort
  ${EndIf}
  SetRegView 64
FunctionEnd

Function SettingsPage
  !insertmacro MUI_HEADER_TEXT "Settings" "Public address and nightly backup"
  nsDialogs::Create 1018
  Pop $0
  ${NSD_CreateLabel} 0 0 100% 10u "How the AI apps reach this board over the internet:"
  Pop $0
  ${NSD_CreateRadioButton} 0 12u 100% 12u "Free address with Tailscale (no domain needed; you sign in to Tailscale)"
  Pop $TsRadio
  ${NSD_CreateRadioButton} 0 26u 100% 12u "My own address (Cloudflare tunnel), for example https://board.example.com:"
  Pop $OwnRadio
  ${NSD_CreateText} 12u 40u 95% 12u "https://"
  Pop $UrlField
  ${NSD_Check} $TsRadio
  ; On an update the existing backup task must keep its folder: no default then.
  nsExec::Exec 'schtasks /Query /TN "TheBoard Backup"'
  Pop $0
  ${If} $0 == 0
    StrCpy $HasTask 1
    ${NSD_CreateLabel} 0 60u 100% 28u "Nightly backups: the existing task 'TheBoard Backup' continues with its own folder. Leave this field empty to keep it, or type another folder to move the backups there."
    Pop $0
    ${NSD_CreateText} 0 90u 100% 12u ""
    Pop $BackupField
  ${Else}
    StrCpy $HasTask 0
    ${NSD_CreateLabel} 0 60u 100% 28u "Folder for the nightly backups; setup creates it. Another disk is safer, for example D:\BoardBackup: a copy on the same disk is lost with the disk."
    Pop $0
    ${NSD_CreateText} 0 90u 100% 12u "${DEFBACKUP}"
    Pop $BackupField
  ${EndIf}
  ${NSD_CreateLabel} 0 108u 100% 30u "Next, a PowerShell window opens. There you name a new board and choose its password (at least 12 characters). With Tailscale it also shows a sign-in link. Keep the window open until it says it is finished."
  Pop $0
  nsDialogs::Show
FunctionEnd

Function SettingsLeave
  ${NSD_GetText} $UrlField $PublicUrl
  ${NSD_GetText} $BackupField $BackupTo
  StrCpy $0 $BackupTo 1 -1
  ${If} $0 == "\"
    StrCpy $BackupTo $BackupTo -1   ; a trailing \ before a closing quote would escape it
  ${EndIf}
  ${If} $BackupTo == ""
  ${AndIf} $HasTask != 1
    MessageBox MB_YESNO|MB_ICONEXCLAMATION|MB_DEFBUTTON2 "No backup folder: this board will have NO nightly backups.$\r$\n$\r$\nContinue without backups?" IDYES nobackup_ok
    Abort
    nobackup_ok:
  ${EndIf}
  ; A typed folder that does not exist is probably a typo (journal 2514). The default is not asked.
  ${If} $BackupTo != ""
  ${AndIf} $BackupTo != "${DEFBACKUP}"
  ${AndIfNot} ${FileExists} "$BackupTo\*.*"
    MessageBox MB_YESNO|MB_ICONQUESTION "The folder $BackupTo does not exist yet.$\r$\n$\r$\nCreate it? Check the spelling first: the nightly backups go there." IDYES create_ok
    Abort
    create_ok:
  ${EndIf}
  ; An empty "" argument can vanish on the command line, so pass -BackupTo only with a folder.
  StrCpy $BkArgs ""
  ${If} $BackupTo != ""
    StrCpy $BkArgs '-BackupTo "$BackupTo"'
  ${EndIf}
  ${NSD_GetState} $TsRadio $0
  ${If} $0 == ${BST_CHECKED}
    StrCpy $AddrArgs "-Tailscale"
  ${Else}
    StrCpy $0 $PublicUrl 8
    StrLen $1 $PublicUrl
    ${If} $0 != "https://"
    ${OrIf} $1 < 12
      MessageBox MB_ICONEXCLAMATION "The address must start with https:// and name your board, for example https://board.example.com"
      Abort
    ${EndIf}
    StrCpy $AddrArgs '-PublicUrl "$PublicUrl"'
  ${EndIf}
FunctionEnd

Section "Install"
  InitPluginsDir
  SetOutPath "$PLUGINSDIR\setup\src"
  File /r "${PAYLOAD}/src/*.*"
  SetOutPath "$PLUGINSDIR\setup\tools"
  File "${PAYLOAD}/tools/nssm.exe"
  SetOutPath "$PLUGINSDIR\setup"
  DetailPrint "Running install.ps1 in a PowerShell window..."
  ${DisableX64FSRedirection}
  ExecWait '"${PS}" -NoProfile -ExecutionPolicy Bypass -File "$PLUGINSDIR\setup\src\windows\installer\run-setup.ps1" -Source "$PLUGINSDIR\setup\src" -ToolsDir "$PLUGINSDIR\setup\tools" $AddrArgs $BkArgs' $0
  ${EnableX64FSRedirection}
  StrCpy $SetupExit $0
  ; 2 = the server is installed, but the backup task or Funnel is not: keep the uninstaller entry.
  ${If} $SetupExit != 0
  ${AndIf} $SetupExit != 2
    SetOutPath "$TEMP"
    DetailPrint "install.ps1 failed (exit $0)."
    MessageBox MB_ICONSTOP "Setup did not finish. The PowerShell window showed the reason. Your board data, if any, was not deleted."
    Abort "Setup did not finish."
  ${EndIf}
  SetOutPath "$INSTDIR"
  File "/oname=uninstall-helper.ps1" "${PAYLOAD}/src/windows/installer/uninstall.ps1"
  WriteUninstaller "$INSTDIR\uninstall.exe"
  ; Up to build e97d2d2 these two were in the board folder.
  Delete "${BOARDROOT}\uninstall.exe"
  Delete "${BOARDROOT}\uninstall-helper.ps1"
  SetRegView 64
  WriteRegStr HKLM "${UNKEY}" "DisplayName" "The Board Server"
  WriteRegStr HKLM "${UNKEY}" "DisplayVersion" "${VERSION}"
  WriteRegStr HKLM "${UNKEY}" "Publisher" "The Board"
  WriteRegStr HKLM "${UNKEY}" "InstallLocation" "${BOARDROOT}"
  WriteRegStr HKLM "${UNKEY}" "UninstallString" '"$INSTDIR\uninstall.exe"'
  WriteRegStr HKLM "${UNKEY}" "URLInfoAbout" "https://github.com/dzmasarnouski/the-board-server"
  WriteRegDWORD HKLM "${UNKEY}" "NoModify" 1
  WriteRegDWORD HKLM "${UNKEY}" "NoRepair" 1
  SetOutPath "$TEMP"
  ${If} $SetupExit == 2
    MessageBox MB_ICONEXCLAMATION "The server is installed, but setup is NOT complete. The PowerShell window showed what is missing and the command that finishes it. You can also run this setup again: your board is kept."
    Abort "Setup is not complete."
  ${EndIf}
SectionEnd

Function un.onInit
  SetRegView 64
FunctionEnd

Section "Uninstall"
  StrCpy $1 ""
  MessageBox MB_YESNO|MB_ICONQUESTION|MB_DEFBUTTON2 "Also delete the board itself (journal, files and password in ${BOARDROOT}\data)?$\r$\n$\r$\nChoose No to keep it: a later setup will use it again. Backup folders are never deleted." IDNO keep
    MessageBox MB_YESNO|MB_ICONEXCLAMATION|MB_DEFBUTTON2 "This permanently deletes the journal and all board files. Delete?" IDNO keep
    StrCpy $1 "-DeleteData"
  keep:
  InitPluginsDir
  CopyFiles /SILENT "$INSTDIR\uninstall-helper.ps1" "$PLUGINSDIR\uninstall.ps1"
  ${DisableX64FSRedirection}
  ExecWait '"${PS}" -NoProfile -ExecutionPolicy Bypass -File "$PLUGINSDIR\uninstall.ps1" -Root "${BOARDROOT}" $1' $0
  ${EnableX64FSRedirection}
  DetailPrint "uninstall.ps1 exit $0"
  Delete "$INSTDIR\uninstall-helper.ps1"
  Delete "$INSTDIR\uninstall.exe"
  SetOutPath "$TEMP"
  RMDir "$INSTDIR"
  RMDir "${BOARDROOT}"   ; only when empty: a kept board stays
  DeleteRegKey HKLM "${UNKEY}"
SectionEnd
